# store-bench method

How store-bench measures Hirsel Store against peer databases, and the rules a row must
meet before anyone may quote it. The rules are FR1–FR14 from the verified store-trust report
(Part II), which adopts BENCHMARKS-PLAN §3.2 (F1–F12) and adds FR13 and FR14. This file states
each rule as store-bench implements it today, and says plainly where an implementation differs
from the plan.

The implemented suites are Tier 1a redb parity (§1–§11), YCSB A–F (§12), and Tier 3a BM25 (§13).

## 1. What Tier 1a measures

Tier 1a runs redb's own benchmark, `benchmark()` in `crates/redb-bench/src/lib.rs`, at the
commit `datasets/MANIFEST.json` pins. Its op list and constants are unchanged:

- 24 B keys and 150 B values from fastrand's WyRand, seed 3;
- a 5M-pair bulk load in one transaction;
- 1,000 individual durable writes, then 100 batches of 1,000 durable writes;
- 50,000 non-durable single writes;
- `len()`, 1M random reads (3 passes, median), and 500k 10-row range scans (3 passes, median);
- random reads at 4, 8, 16 and 32 threads;
- removal of half the keys;
- `retain`, `extract_if` over `[0x55;24, 0xAA;24)`, and 500k alternating `pop_first`/`pop_last`, each repopulated afterwards;
- uncompacted size, compaction, compacted size;
- 1M sorted inserts past every existing key.

Every row is a closed-loop **service time** for a fixed count of operations. The caption says
so (FR6, §7).

The peers are the five engines redb's own harness compares: redb, LMDB (heed), RocksDB, fjall
and SQLite (rollback journal). One extra column adds SQLite in WAL mode. The peer driver
(`engines/redb-compare`) is redb's `benchmark()` plus redb's adapters
(`redb-bench-compare/benches/common/mod.rs`), copied byte for byte. The Store Makefile refuses a
clone whose HEAD, cleanliness or file sha256 differs from the manifest. The driver adds only
three things:

- a JSON row per phase, built from the results redb's `benchmark()` returns;
- the final count and FP1 digest (§4);
- each engine's settings read back after the run.

The reference model (`engines/model`) is a Rust `BTreeMap` that the same WyRand stream drives.
It produces the expected state after every phase.

The Hirsel driver (`engines/hirsel/redb_parity`) runs the same op list through
`store.run`/`range`/`fetch` on a Directory store (§6).

## 2. Durability (FR1) and isolation (FR2)

Every durable row names its engine's exact setting. The settings read back after the run are
recorded in `raw.jsonl` under `settings_readback`:

| engine | durable phases | non-durable phase (`nosync writes`) |
|---|---|---|
| Hirsel | `durable(ticket)` returns for each commit. The journal writes each group with one O_DIRECT\|O_DSYNC `pwrite` (STORE-SPEC §3.3b), so write completion is durability. | commits without awaiting `durable`; the last ticket is settled after the window |
| redb | `Durability::Immediate` | `Durability::None` |
| LMDB | default flags (no `MDB_NOSYNC`, no `MDB_NOMETASYNC`) | `MDB_NOSYNC` |
| RocksDB | `OptimisticTransactionDB`, `WriteOptions::sync = true`, WAL on | `sync = false` |
| fjall | `PersistMode::SyncAll` on each commit | `PersistMode::Buffer` |
| SQLite | `journal_mode=DELETE`, `synchronous=FULL` | `synchronous=OFF` |
| SQLite WAL | `journal_mode=WAL`, `synchronous=FULL` | `synchronous=OFF` |

- **Which SQLite setting applies when.** redb's harness first sets `synchronous` when the
  `nosync` phase starts: `set_sync(false)`, then `set_sync(true)` after the phase. So bulk
  load, individual writes and batch writes run at the build's compile default. The bundled
  libsqlite3-sys does not define `SQLITE_DEFAULT_SYNCHRONOUS` or
  `SQLITE_DEFAULT_WAL_SYNCHRONOUS`, so both defaults are SQLite's own: 2 (FULL). Every
  durable SQLite phase therefore runs at FULL. The readback from a fresh connection confirms
  it: `synchronous=2`.
- **Pop excludes its commit.** redb's pop timer stops before the commit. The commit itself is
  durable for every engine. Hirsel's pop row is labelled `durable-after-window`: the window
  includes its chunk commits, but not the wait for `durable`.
- **Hirsel's non-durable writes still reach disk soon.** They are not awaited, but the
  journal still writes their groups in the background: 16 file syncs for 500 commits in the
  scale-100 diagnostic run. The other engines' non-durable modes issue none.
- **Non-durable rows never share a table or chart with durable rows.** `target/judge redb`
  prints them in their own "Not durable" section at the end. This rule is irreversible.
- **Isolation (FR2).** Every engine in Tier 1a is serializable with one writer: Hirsel by
  construction (one writer per `Db`), redb and LMDB by construction, RocksDB through one
  writer thread, SQLite by its database lock. No row has aborts or retries.

## 3. Counting I/O (FR3)

Syncs and device writes are counted in a **separate diagnostic run** (`run.py --diag`), never
in a timed run. In a diagnostic run, `tools/iostat.py` starts one bpftrace (through `sudo -n`)
on the engine's cgroup before the engine runs its first instruction. `run.py` holds the engine
at a stdin gate inside its own systemd scope until the tracer prints READY. bpftrace prints
one line per event:

| event | probe | counts |
|---|---|---|
| file sync | `ext4_sync_file` under an explicit call, `ext4_file_write_iter`, `io_uring_complete` | durable operations that completed: an fsync, fdatasync or msync that returned 0, and a write to an O_DSYNC/O_SYNC file that succeeded |
| sync call | `tracepoint:syscalls:sys_enter_{fdatasync,fsync,sync_file_range,msync,syncfs,sync}` | sync-family syscalls |
| io_uring | `tracepoint:io_uring:io_uring_submit_req` | submitted SQEs; opcode 3 is `IORING_OP_FSYNC` |
| block | `tracepoint:block:block_rq_issue` | requests issued, their `rwbs` and bytes |

Each phase's window runs from the previous phase's stdout line to its own. A line's time is the
engine's own `write` of it, from the same trace, so a busy host that delays `run.py` cannot move
a sync into another phase. The run fails if the traced writes do not add up to the output.
The tracer is stopped only after it has read back an end marker, because bpftrace drops what it
has not yet read when it is told to stop. A window also holds the untimed work between two timed phases, such as repopulation.

**File syncs per commit is the primary column.** It differs from the plan in one way.
BENCHMARKS-PLAN F3 makes block-layer flush/FUA requests the primary count. On this host that
count is 0 for every engine. The data drive (Samsung PM9A3, power-loss protected) reports
`write_cache = write through`, so the kernel issues no flush and strips FUA. A count that is
always 0 cannot compare anything.

Hirsel makes a commit durable with synchronous direct writes. They are not sync syscalls, and
they finish without entering `ext4_sync_file`, so the tracer counts their completions, by
syscall or io_uring. A synchronous buffered write counts once, not again for the sync it does
inside itself. `target/judge redb` fails a diagnostic row whose individual or small-batch phase
completed fewer file syncs than the commits the workload makes there.
The block flush/FUA column is still printed. On a drive with a volatile cache it becomes the
primary count, as the plan intends.

Limits:

- **ext4 only.** `kprobe:vfs_fsync_range` would be file-system neutral, but it never fires on
  this host's 7.0 kernel (checked with bpftrace).
- **Kernel-worker writeback is not attributed.** The cgroup filter sees what the engine's own
  threads issue, including io-wq workers. Writeback that a kernel worker issues on the
  engine's behalf is not counted, and neither is an asynchronous direct-I/O completion run on
  ext4's dio workqueue. Hirsel's Directory store writes with blocking `pwrite64` today (strace,
  scale 1000), so its syncs run in its own threads.

Scale-100 diagnostic run (smoke; §9), durable individual writes, file syncs per commit:

| engine | Hirsel | redb | LMDB | RocksDB | fjall | SQLite | SQLite WAL |
|---|---|---|---|---|---|---|---|
| file syncs/commit | 1.0 | 1.0 | 2.0 | 1.0 | 1.0 | 4.0 | 1.1 |

These are the expected shapes:

- LMDB syncs the data, then writes the meta page through its O_DSYNC descriptor.
- SQLite's rollback journal syncs the journal and the database file.
- SQLite in WAL mode syncs the WAL once per commit; its window holds one extra sync (11 for 10 commits).

Write amplification (device bytes / logical payload bytes) is computed from the block column
in later slices. Tier 1a prints the bytes per window.

## 4. The oracle (FR4, FR13)

Every engine runs the same op stream: the same WyRand seed and the same calls in the same
order. Each engine must also end in the same state.

- **FP1** = sha256 over `u32le(len k) ‖ k ‖ u32le(len v) ‖ v`, for every entry in ascending
  key order, plus the entry count. Every engine computes it after the run: the peer driver in
  Rust, the Hirsel driver in Hirsel (`std.sha256`).
- **The expected value is the reference model's FP1** at the same scale. The model is a
  `BTreeMap` with none of any engine's code.
- **Non-vacuity.** The model's final count must equal the closed form from the workload
  constants: `elements − ⌊elements/2⌋ + sorted`, where `elements` is
  bulk + individual + batch × size + nosync. That is 3,575,500 at full scale and 35,755 at
  scale 100. An empty or truncated run cannot pass by agreeing with itself.
- **Read digests.** Every reader's rows must also match the model's: the number of rows, and an
  order-sensitive fold of the first value word of each (`fold × golden + word`, as in §12).
  There is one fold per point-read pass, per range-read pass and per reader thread. redb's own
  `benchmark()` checks a wrapping byte sum per point read pass and only that a scan's sum is
  above 0, so it accepts swapped answers and a reordered scan. The peer driver wraps redb's
  adapters (`src/witness.rs`) to take the folds; the Hirsel driver takes them in its read
  loops. They stay on in timed runs, at one multiply and one add per row for every engine. A
  read phase the engine reports as `refused` has no digest.
- **Hirsel's checks.** With `--digests`, every Hirsel phase that changes state prints its FP1,
  and each one must equal the model's for that phase (12 of 12 at scale 100). After the run,
  `run.py` closes the store and runs three commands:
  - `hirsel store verify DIR` must exit 0 and report `0 faults`. It runs the `store_tool`
    pinned in the toolchain, which a release kit has and a `tools/compiler-cycle kit` kit has
    only when `store_tool` is added to its `HOST_IMAGES`;
  - `hirsel store verify DIR --release VERIFY_EXE` must exit 0 and report `0 problems`. The
    place is `engines/hirsel/verify_place`, whose schema declares the driver's table;
    it walks Public indexes, and the driver's table has none, so it walks 0 rows at every
    scale;
  - `hirsel store stats DIR` must count the same rows as the final state. It reads the stored
    table, not the driver's output.
- **A row that fails any check is not published.** `target/judge fingerprint` prints PASS or FAIL for
  each row and exits 1 on any failure. `target/judge redb` tabulates only passing rows and lists
  the refused ones by name.

**What `store verify` covers today, stated so nobody over-reads it.**

- The scrub checks packs; it does not read the journal.
- `--release` walks the Public indexes, and the driver's table has none, so it walks 0 rows.
- At scale 100 the whole store is still in the journal, below `checkpoint_bytes` (64 MiB), so
  the scrub covers 445 bytes.

So at smoke scale the two verify commands are near-vacuous. The `stats` row count and the FP1
equality carry the check.

**What plain `verify` and `stats` do with a large store.** At the pinned commit the operator's
`store_tool` opens every store with the default 1 GiB `resident_limit`. What that means depends on
where the driver's table lives:

- **Tiered.** `stats` opens a store larger than 1 GiB and counts its rows: 1,300,067 rows and
  1,432,673,746 bytes, at once. An earlier version of this section said it fails with
  `refused: Full`; that no longer holds for a Tiered table.
- **Memory.** Not known. A store past 1 GiB can't be built under this suite's 2 GiB cap, so the
  old refusal could not be tried again.

**`verify` is too slow to check a full-scale store.** It reads far more than the store holds, and the
time grows faster than the size. On a loaded host, one run each:

| Table | Store | Time | Read from files |
|---|---|---|---|
| Tiered | 11 MB | 19 s | 4.8 GB |
| Tiered | 31 MB | 42 s | 10.7 GB |
| Tiered | 76 MB | 110 s | 33 GB |
| Tiered | 154 MB | 362 s | 91 GB |
| Memory | 11 MB | 0.4 s | 1.1 GB |
| Memory | 47 MB | 5.6 s | 18.4 GB |

Every run exited 0 with 0 faults. On the 1.3-million-row Tiered store it was stopped unfinished
after about 18 minutes and 214 GB read. A row needs a finished `verify`, so a row whose store is
too large for one is refused. The rule is not weakened to let the row through.

## 5. Cache states (FR5)

Tier 1a keeps redb's shape: one process, warm after its own load. It reports no cold-open row.

Cache-cold rows in later slices evict only the engine's own files with `tools/evict.py`. That
tool runs `fdatasync`, then `posix_fadvise(POSIX_FADV_DONTNEED)`, per file, and reports the
resident bytes before and after (mincore). Nothing in store-bench writes
`/proc/sys/vm/drop_caches`, because the host is shared (MEASURE.md). Turso's method uses a
host-wide drop, so captions say store-bench's differs.

## 6. The Hirsel driver and where it differs from redb's

Each item names where its row shows the difference:

- **Chunked transactions.** A Store write transaction's frame is at most 16 MiB, so phases
  that redb runs as one transaction commit in chunks of 50,000 puts or 100,000 key deletes.
  This covers bulk load, removals, retain, extract_if, pop, the repopulations and sorted
  inserts. Each throughput row carries its `commits` count. Only the last ticket of a phase
  is awaited `durable`, and each earlier commit is durable by the time the last one is (one
  journal, in order).
- **Emulated `retain` and `extract_if`.** Store has no call for these, so the driver
  walks a range inside the transaction and deletes:
  - `retain` keeps the even positions;
  - `extract_if` removes the odd positions inside `[0x55;24, 0xAA;24)`.
- **Pops.** Each pop is one `store.pop_first` or `store.pop_last`. redb's
  sample rule is applied exactly: if the first 1% of pops (`POP_SAMPLE_REMOVALS`) takes more
  than 1 s, the row is the sample's time × 100, marked `estimated_from`. The remaining edge
  removals are then applied untimed.
- **Sorted inserts are generated inside the window.** redb precomputes its sorted pairs
  before starting the clock. The Hirsel driver generates them inside the timed transaction,
  which costs Hirsel time.
- **No sorted-insert fast path.** Sorted pairs are put like any others.
- **Multi-thread reads are units.** For N threads the driver spawns N Hirsel units
  (`task.spawn_unit`, each with `--reader-pool / N` bytes) on a pool of `HIRSEL_UNTIED`
  untied workers (`--untied`, by default as many as `--cpus` names). A `Snapshot` and a `Reader` are
  not `cross`, so they cannot be sent to another unit. The writer's unit therefore captures the
  store once (`store.open_shared`), sends every unit a share of that capture, and each unit
  attaches its own handle (`store.shared_read_only`) and reports `Ready` over a `conn` inbox.
  The writer then sends every unit its go at once, and each unit reads `elements/N` keys
  (`checksum` and per-unit times come back on join).

  The headline row times what redb's times: from before the first spawn to after the last
  join, so it includes the capture and the teardown, as redb's window includes
  `db.connect()`, `read_transaction()` and `thread::scope`'s spawns and joins. The row also
  carries:
  - `read_window_ns`, from go to the last unit's end;
  - `capture_ns`, the one shared capture, and `open_ns_max`, the slowest unit's attach;
  - `unit_read_ns_max`;
  - `join_ns`, from the last unit's end to the last join.

  `target/judge redb` prints these in their own table.

  When Store refuses the capture, a unit's attach or a unit's read because the unit's budget is
  too small, the row says `refused` and has no rate. `hirsel-tiered` with 32 units, 16 MiB each,
  is refused at scale 10.

  Without `HIRSEL_UNTIED` each unit's helper thread starts serially (about 15 ms per
  unit), and the rows anti-scale. That is why `--untied` defaults to the cpuset width and
  `host.json` records it.
- **No compaction.** Store has no compaction call, so the compacted size is `n/a`. The
  uncompacted size is the store directory's byte total (`du`). `run.py` measures it while the
  driver waits at its gate, at the same point in the op list as redb's
  `database_size(path)`.
- **`resident_limit` = `--cache-bytes`.** The table is in Memory residency, the Store default,
  so a dataset over the limit is refused with `capacity`. redb's full scale (about 1.2 GB) does
  not fit 1 GiB; `hirsel-tiered` runs the same driver with the table set to Tiered, which pages
  the rest from disk.

  The driver takes its share from `store.directory_writer_need`, the least share the planner
  accepts at that `resident_limit`. The config row records it as `share`.
- **The Tiered step limit is a setting no other engine has.** A commit over a Tiered table must
  name the most steps its body may take, because Store reruns the body after a page miss. The
  drivers pass 2^40, which no commit here reaches, so it bounds nothing in these runs. A
  production caller would choose a real limit. `hirsel-tiered`'s config row records it as
  `commit_step_limit`; Memory tables take none.
- **Tiered page budgets.** Store refuses a commit that touches more bytes of pages than
  `writer_pin_bytes`. The default stops at 64 MiB, which a 10,000-row commit in random key order passes
  once the table holds about 200 MB. The redb and YCSB drivers set it to 3/8 of `resident_limit`, and
  `cache_bytes`, which contains it and the readers' cache, to 3/4. At 1 GiB that is 384 MiB and
  768 MiB, inside the same total, and the config rows record both. Neither driver makes its commits
  smaller for Tiered: a phase whose commit still passes the budget is reported as unsupported.
  At scale 10 the bulk load fits, and every later phase up to `extract_if` ran except the 32-unit
  read. No pop row came in the next half hour, so the redb workload on `hirsel-tiered` is
  unsupported at scale 10 and above.
- **One Tiered commit over many cold pages.** Store reruns the commit body at each page miss, so
  a large commit's cost grows with pages times rows. Before its random deletes the Tiered driver
  calls `store.prefetch_many` with the commit's keys, inside the timed window. In a noisy scale-100
  smoke that took 1.8 s against 113 s. Pops cannot name their keys, so `hirsel-tiered`'s pop row pays for
  every rerun. The Memory driver does neither.
- **`code_revision`.** The driver prints `code.revision(code.describe(main))`, the sha256
  revision of the code it runs, in its config row. Every row joins the receipts log by it.

## 7. Latency (FR6)

Tier 1a reports throughput for fixed counts (closed loop, service time) and `len()`'s single
call time. It has no per-operation latency rows.

Every tier with latency rows (YCSB, §12; and later the search, vector and app tiers) uses
`target/latency`, which is open loop and free of coordinated omission.
Build it at the repository root with `make -f tools/Makefile latency`. Run
`target/latency schedule OPS RATE SEED poisson > open.sched` (or use `constant`)
and `target/latency report RATE < open.lat` for JSON or `table RATE` for Markdown.
The schedule is little-endian u64 nanoseconds. Each sample has four little-endian
u64 fields for intended send, actual start, completion and operation code.

- `target/latency schedule` writes the intended send times once per run (Poisson arrivals at the target
  rate from a numpy PCG64 seed, or constant). Every engine replays the same file.
- A driver sleeps until each operation's intended time, or sends at once if it is late, and
  records `(intended, start, end, op)`. It never decides when to send from when the last
  operation finished.
- `target/latency report` times each operation from its **intended** send time. It reads
  p50/p95/p99/p99.9/max the way HdrHistogram does at 3 significant digits (the value at rank
  ceil(p·n), reported as its highest equivalent value), plus the exact p100 when there are
  ≤ 1e6 operations. It reports per op type and for all ops together, with the service time
  (end − start) and the start lag beside each.
- A pass whose achieved rate falls below 95% of its offered rate is marked `saturated`. Its
  latency is the engine's queue, and tables mark it SAT.

Closed-loop rows say "service time" in their caption. Throughput rows come with CPU time
(user and system, from `wait4` rusage), the peak RSS GNU time reports for the engine, and the cgroup's
`memory.peak`.

## 8. Envelope, order and identity (FR7–FR10)

- **FR7 (same client stack).** In Tier 1a every engine runs in-process in its own driver
  binary. There is no client, so there is nothing to pipeline.
- **FR8 (cpuset and memory cap).** `run.py` starts every engine run in its own transient
  systemd scope (`systemd-run --user --scope`) with `MemoryMax=2G` and `MemorySwapMax=0`,
  pinned to `--cpus` by affinity mask. A user manager without the cgroup cpuset controller
  ignores `AllowedCPUs` without an error, so the scope does not rely on it. Before the first
  engine, `run.py` starts one scope and refuses to run if its effective CPUs or limits differ
  from the request. The page cache an engine fills counts against its cap. PostgreSQL's
  server runs in its own scope with the same limits, so its client's scope is extra.
  `perf stat` counts each run's cycles and instructions, because the clock of a host whose
  frequency moves is no guide to a short run. PostgreSQL's count covers only its client; the
  server's CPU time comes from its cgroup.
  Every engine gets the same cache, `--cache-bytes` (1 GiB by default): redb's cache, the
  RocksDB and fjall block caches, PostgreSQL's `shared_buffers`, SQLite's page cache split
  over the connections a workload opens, and Hirsel's `resident_limit`. LMDB has no cache of
  its own and reads through the page cache, up to the cap. redb's own benchmark leaves SQLite
  at its 2 MB default; `engines/redb-compare` raises it to its share.
- **FR9 (order and sampling).**
  - Engines run one at a time. Round r starts at engine r mod n.
  - There are `--idle` seconds between runs (30 by default).
  - There are 3 passes per engine by default. Fixed-count rows report the median and the
    [min–max] of the passes.
  - There is no best-of selection and no rerun of a green run.
  - A full-scale timed run refuses to start while the 1-minute load average is above 8.
  - Every row records the load before and after it. A row whose load exceeded 2 is marked
    `noisy` and is not publishable.
- **FR10 (identity).** `host.json` records:
  - host: hostname, kernel, CPU, memory, governor;
  - the data file system, its drive model, `write_cache` and `fua`, and the I/O scheduler;
  - cpuset and memory cap, rustc, and the resolved peer crate versions from the build's
    `Cargo.lock`;
  - commits: the pinned and actual redb commit, the pinned Hirsel commit, the toolchain
    source's HEAD, and the store-bench commit (with a dirty flag);
  - `hirsel --version`: the compiler sha256 and the x86_64 runtime archive sha256.

  The Hirsel toolchain is built from the pinned commit outside the repo. The recipe is in
  `datasets/MANIFEST.json` → `hirsel.build`.

## 9. Losses (FR11) and best peer configuration (FR12)

`target/judge redb` lists every durable or read phase where Hirsel is not the fastest, with its
ratio to the best peer. A row is never dropped after it ran, and failed or refused rows are
listed with their reason.

Three scale-100 smokes of the redb workload on 2026-12-24 show where to look first. They are not
a result: each was one round, on a host at load 40 to 80. Hirsel's Memory table was behind the
best peer in each of these phases:

| Phase | Behind the best peer by |
|---|---|
| bulk load, small batches, removals, retain, extract_if | 3 to 7 times |
| sorted inserts | 14 to 18 times |
| individual writes | 5 to 29 times |
| random and range reads, one thread | 4 to 6 times |
| random reads, 4 to 32 threads | 8 to 17 times |

LMDB was the best peer in most of these. In two YCSB smokes the same day Hirsel's throughput was
behind in the load, A, B, C and F both times and in D and E once, by 2 to 12 times.

An earlier version of this section gave two losses that no longer hold. Pops are now
`store.pop_first` and `store.pop_last`, not a fresh range each. The threaded rows no longer slow
down with every added unit.

The peers run redb's own adapters unchanged. These are the configurations redb's maintainers
chose for their own comparison, so no peer is a straw man.

**What a read hands back.** An engine must make each key and value readable to the caller. It
need not hand over bytes the caller owns. Every driver uses its engine's ordinary public read
that copies least, and any copy left is that engine's own cost. An owned rule is not possible
here: redb's adapters lend from redb, LMDB and fjall and copy from RocksDB `get` and SQLite, and
they must stay unchanged. The same rule holds in §12, where RocksDB reads pinned slices and
Hirsel scans with `store.visit_scan`. In §15 every transaction body edits the rows it reads, so
every engine there, Hirsel included, gives it an owned row.

## 10. Host baseline

Every result set includes a host row from `tools/fdatasync_probe.c`, built by
`make probe`. It is the stand-in for `fio --ioengine=sync --bs=4k --fdatasync=1`: fio is not
installed, and the probe needs no root. It writes 4 KiB blocks into the data directory, in
the engines' cpuset, in three modes:

- `append`: pwrite, then fdatasync;
- `overwrite`: pwrite into a preallocated file, then fdatasync;
- `dsync`: pwrite on an O_DSYNC handle.

It reports IOPS and exact percentiles.

On turbo, the 4 KiB `dsync` write takes about 20 µs at p50, and `append` + fdatasync
107–125 µs (two runs). A sync is cheap on this drive, which favours sync-per-commit engines relative to
consumer drives.

## 11. What a publishable Tier 1a result needs

All of the following must hold:

- `--scale 1`;
- load ≤ 2 throughout;
- 3 passes per engine;
- every row PASS in `target/judge fingerprint`;
- a diagnostic run at the same commit for the sync columns;
- `SUMMARY.md` with no SMOKE or NOISY banner.

Results live in `results/linux-x86_64/redb-1a/<stamp>-s<scale>-{timed,diag}/`:

- `host.json`, `raw.jsonl` and `SUMMARY.md` are tracked;
- `logs/` (stamped stdout, stderr, bpftrace events) stays local.

## 12. YCSB A–F (slice S2)

`run.py --suite ycsb` (tools/ycsb_run.py) runs YCSB's six core workloads against Hirsel Store
and five peers. Each engine uses one client thread. Every operation is timed both closed loop
(throughput, service time) and open loop (latency from intended send time, §7).

**Workloads.** `engines/ycsb/src/workload.rs` ports YCSB's `CoreWorkload` and its generators
from the pinned clone (`datasets/MANIFEST.json` → `peers.ycsb`; `make ycsb` refuses a
clone whose HEAD or file sha256s differ):

- `ZipfianGenerator` with the incremental zeta, and `ScrambledZipfianGenerator` over YCSB's
  10^10-item space with its precomputed zeta;
- `SkewedLatestGenerator` for D, over an `AcknowledgedCounterGenerator`;
- `DiscreteGenerator`'s operation choice;
- `fnvhash64` hashed keys (`user<hash>`);
- uniform scan lengths 1–100 for E.

These are taken unchanged from `workloads/workload{a..f}`:

| workload | mix | request distribution |
|---|---|---|
| A | 50% read, 50% update | Zipfian 0.99 |
| B | 95% read, 5% update | Zipfian 0.99 |
| C | 100% read | Zipfian 0.99 |
| D | 95% read, 5% insert | latest |
| E | 95% scan, 5% insert | Zipfian 0.99 |
| F | 50% read, 50% read-modify-write | Zipfian 0.99 |

The full run uses 1,000,000 records. Each workload replays 1,000,000 closed-loop operations,
then 100,000 open-loop operations. `--scale N` divides all three.

The port deviates from YCSB in three ways:

1. **One seeded splitmix64 stream per stage** replaces Java's `ThreadLocalRandom`. The load
   uses `seed`, and workload i of a..f uses `seed + 1 + i`. This makes the trace a pure
   function of the seed.
2. **Each record has one 1000-byte value** instead of 10 fields of 100 bytes. A read makes the
   whole record readable (§9) and folds its first word; an update writes the whole record. YCSB's defaults (`readallfields=true`,
   `writeallfields=false`) would update one field. Here every update rewrites the whole
   record, which costs the engines more write bytes than stock YCSB.
3. **A value is 125 splitmix64 words drawn from a per-operation value seed** carried in the
   trace, so the model and every driver produce the same bytes.

**One trace, one schedule (FR3).**
- `ycsb gen` writes `load.trace` and `{a..f}.trace`: 40-byte records of op, key, scan
  length and value seed.
- `target/latency schedule` writes `{a..f}.sched`, the open pass's Poisson send times.
- `host.json` records the sha256 of every file.
- Every engine replays those exact files.

The stage order is YCSB's documented one: load, A, B, C, F, D, a fresh store and reload, E.
E runs on a fresh store because D's inserts would otherwise change E's key space. Each
workload stage is a closed pass over its first ops, then an open pass over the rest.

**Open-loop target rates** are shared by every engine:

| workload | A | B | C | D | E | F |
|---|---|---|---|---|---|---|
| ops/s | 1,000 | 2,000 | 5,000 | 2,000 | 500 | 1,000 |

They sit below every durable engine's closed-loop rate on this host, so the latency rows
measure service, not queue. A pass that falls behind anyway is marked SAT (§7).

Every driver waits for a send time the same way: it sleeps to 100 µs before the time when the
time is more than 200 µs away, then spins on the monotonic clock. The Rust drivers use
`std::thread::sleep` and `Instant`; the Hirsel driver uses `host.sleep_until` and
`host.mono_ns`. An earlier Hirsel driver that only slept was charged about 60 µs of timer slack
per op: workload C's open-loop p50 read 60 µs against 1.2 µs with the spin.

**Engines and durability (FR1).** Each engine's setting is fixed for the whole process and
read back into its config row:

| engine | durability |
|---|---|
| `hirsel` | every update, insert and read-modify-write is one `store.run` transaction whose ticket is awaited `store.durable` before the next op; the journal is opened O_DSYNC |
| `sqlite-wal` | `journal_mode=WAL`, `synchronous=FULL`, a `WITHOUT ROWID` table of BLOB keys |
| `rocksdb` | `OptimisticTransactionDB`, `WriteOptions` `sync=true`, WAL on; read-modify-write uses `get_for_update` |
| `redb` | `Durability::Immediate` on every write transaction |
| `lmdb` | heed with default flags (no `NOSYNC` or `NOMETASYNC`) |
| `postgres` | PostgreSQL 18 (`postgres:18`, image id pinned) from the image's files (`make postgres`), without Docker or a network listener, in its own scope with the same CPUs and memory cap, on the host's C library with the `C.UTF-8` locale; `fsync=on`, `synchronous_commit=on`, `full_page_writes=on`, `shared_buffers` = the shared cache size; the client uses prepared statements over a Unix socket, and read-modify-write is `SELECT … FOR UPDATE` then `UPDATE` in one transaction |

`hirsel-nosync` is not durable: it awaits `store.durable` only at each pass's end. Its rows
appear only in SUMMARY's "Not durable" section.

The load commits 10,000 records per durable transaction in every engine. Every engine
gets the same `--cache-bytes` under the same cap (§8). `hirsel` keeps its table in Memory
residency, the Store default, so it refuses a dataset that does not fit `resident_limit`.
`hirsel-tiered` is the same driver with the table set to Tiered, which pages beyond it.
It must also give each commit a step limit, a setting no other engine has, and it raises two
Store page budgets inside the same `resident_limit` (§6). `hirsel-tiered-default` keeps Store's
default budgets. It runs only when named, to show the record at which its load is refused.
`--records` sets the dataset size apart from `--scale`, to run below, near and above the cap.

| 250,000 records, 1 GiB `resident_limit`, 2026-12-24 | `writer_pin_bytes` | `cache_bytes` | Load |
|---|---|---|---|
| `hirsel-tiered-default` | 64 MiB (Store's default) | Store's default | refused after 180,000 records: `Full(Cache(requested: 67110593, available: 67108864))` |
| `hirsel-tiered` | 384 MiB | 768 MiB | ran, and every stage passed the oracle |

**Load timing.** Both drivers decode the load trace first, then build each chunk of 10,000 keys
and values with the clock stopped, including the 125 SplitMix64 words in each value, and time
its durable commit. Holding the whole load in memory would spend the cap on the driver. The workload passes generate update values inside each
operation.

**Sync accounting (FR3, `--diag`).** A diagnostic run wraps each engine in `strace -f` and
counts:
- sync calls (fsync, fdatasync, sync_file_range, msync with MS_SYNC, syncfs);
- writes to files opened O_DSYNC or O_SYNC.

For PostgreSQL it reads the WAL fsyncs in `pg_stat_io` before and after the run. SUMMARY divides
each total by the durable commits the trace asks for. Every durable engine must show at least
1.0. At scale 100 (12,697 durable commits):

| engine | per durable commit | how |
|---|---|---|
| Hirsel | 2.00 | O_DSYNC journal writes |
| LMDB | 2.00 | fdatasync plus an O_DSYNC meta write |
| SQLite, RocksDB, redb, PostgreSQL | 1.00–1.01 | one sync each |
| hirsel-nosync | 0.20 | group commit |

**Oracle (FR13).** `ycsb model` replays the same traces into a `BTreeMap`. target/judge ycsb
requires every engine to match the model:
- the record count and FP1 (§4) after each of the 8 stages;
- the read digest of each of the 12 passes, that is the reads, keys found, scans, rows scanned,
  and an order-sensitive fold of the first value word of every row read, so a scan that returns
  the right rows in the wrong order fails.

It also checks for vacuity:
- the load holds `records` rows;
- every point read finds its key (YCSB reads only inserted keys);
- workload E's scans return rows.

For Hirsel, `hirsel store verify` (scrub) must report 0 faults on both stores the run leaves.
At smoke scale the scrub covers a few hundred bytes, so it is near-vacuous, as §4 says. The
`--release` schema walk needs a place that declares `usertable`, which S2 does not build, so it
is not run.

On a `--diag` run, the oracle also fails any durable engine that makes fewer syncs than the
trace has durable commits.

A failing engine is named, and its rows are left out of every table.

**Losses (FR11).** SUMMARY lists every row where durable Hirsel is not the best durable engine,
with its ratio to the best:
- each closed-loop pass's throughput;
- each open pass's p99.

**Scope cuts.**
- There is one client thread per engine, and no multi-client YCSB runs yet.
- Three rounds run by default. Each round starts with the next engine in rotation and uses
  fresh stores. One model run supplies the oracle for all rounds. SUMMARY reports each
  round and the median, minimum and maximum for complete passing sets (FR9).
- Redis is not installed on this host. It is not run, and SUMMARY says so.
- PostgreSQL's throughput rows include a socket round trip per statement and sit in their
  own table.

**Publishable.** A YCSB result is publishable only when all of the following hold:
- at least 3 rotated passes per engine with the 30-second idle gaps;
- `--scale 1`;
- load ≤ 2 throughout;
- every engine PASSes the oracle;
- a `--diag` run at the same commit shows ≥ 1 sync per durable commit for every durable
  engine;
- SUMMARY.md has no SMOKE or NOISY banner.

Results live in `results/linux-x86_64/ycsb/<stamp>-s<scale>-{timed,diag}/`:
- `host.json`, `raw.jsonl` and `SUMMARY.md` are tracked;
- `logs/` stays local;
- the per-op latency files stay under the data directory.

## 13. Tier 3a BM25 (slice S7)

`make bm25` builds the pinned Hirsel Form B `search@1` driver and the peer Rust
workspace. `tools/run.py --suite bm25` runs both analyzer modes on a fresh index per
engine, mode and round. The host decodes Parquet batches with PyArrow 23.0.1 and extracts archive members with tar. The native judge handles document normalization, duplicate grades and the MS MARCO prefix check.
From `store-bench/`, a SciFact smoke is:

```sh
python3 -m venv --system-site-packages build/bm25-venv
build/bm25-venv/bin/pip install 'pyarrow==23.0.1'
make bm25
build/bm25-venv/bin/python tools/run.py --suite bm25 --corpus scifact --smoke --idle 0
```

**Inputs.** The judge checks SHA-256 on cache hits. The `fetch` target verifies downloads or local copies before replacing a cached file. Run `make -f tools/Makefile fetch DATASET=scifact CACHE=/path/to/downloads` from the repository root for a BEIR corpus. The manifest
pins the BEIR corpus and query Parquet shards and test qrels for `scifact`, `nfcorpus`,
`fiqa` and `trec-covid`. It also pins the MS MARCO passage collection and dev downloads.
`msmarco-1m` streams the first million lines of `collection.tsv` in archive order and
verifies the prefix hash. MS MARCO quality uses qrels restricted to those documents.
The run counts judgments' missing document IDs and queries with no positive judgment in
the prefix. BEIR runs use the full corpus and every test query with a positive judgment.
Each document uses title and body in one field. Source order gives consecutive `u64` keys
starting at 1. BEIR IDs and MS MARCO IDs still identify qrels during input preparation.

**Identical terms.** The reference tokenizer is Python's case-sensitive whitespace split.
Lowercase ASCII alphanumeric tokens pass through unless they start with the reserved
`zz` prefix. Each other token becomes `zz` followed by its UTF-8 hex bytes. This keeps
a one-to-one mapping and makes native token boundaries coincide with reference whitespace.
Hirsel `search.query` takes text and applies its built-in tokenizer. The driver uses this
encoding for indexing and querying. Tantivy uses its whitespace tokenizer. FTS5 uses
`unicode61` on the same encoded corpus. Queries OR distinct terms across the one field.

The Python oracle uses unquantized lengths, corpus statistics, BM25 with `k1=1.2` and
`b=0.75`, and numeric key order for ties, which is the byte order of Hirsel's big-endian
`key_u64` codec. Hirsel must match the exact ordered top 10 for every judged query.
Peers must return a valid, nonempty set of rankings and report exact-order count and
mean intersection size divided by the larger returned top-10 length, using 1 for two
empty rankings. The runner also checks each Hirsel replica's full rankings against the
primary. A refusal keeps its reason and any oracle mismatch in `raw.jsonl`. It removes
the affected timing and build values from the tables and exits nonzero.

**Native analyzers.** Hirsel uses UAX #29 segmentation, full case folding, an empty stop
list, and no stemming. Tantivy's default analyzer splits on non-alphanumerics, removes
tokens of 40 bytes and longer, then lowercases. SQLite FTS5 uses `unicode61` with its
default diacritic handling. Its driver reads distinct terms from a per-connection
temporary FTS5 table and `fts5vocab` to form an OR of single terms. This query analysis
is inside the timer, as it is for both other engines. Native mode reports macro-average
nDCG@10 with gains `2^grade − 1` and MRR@10 with positive judgments as relevant.
Only identical mode has an exact reference, so a lost document or a wrong order fails there; in
native mode it shows only as a different nDCG and MRR.

**Peer scoring.** Tantivy 0.27.0 uses BM25 TopDocs with term frequencies and no positions.
The downloaded crate's `src/fieldnorm/writer.rs` stores a `Vec<u8>` per field.
`src/fieldnorm/code.rs` maps lengths down to entries in a 256-entry table and
`src/query/bm25.rs` uses the decoded lengths in its f32 BM25 normalization. SQLite
FTS5 uses `bm25()` through `ORDER BY rank LIMIT 10`. Its bundled `fts5Bm25GetData`
uses `log((N − df + 0.5)/(df + 0.5))` and floors nonpositive values at `1e-6`.
These differences can change ranking with identical terms. Postgres `ts_rank` is
excluded because it uses a different ranking function. The Turso FTS cross-check is
outside this slice.

**Build and timing.** Hirsel durably commits each document shard and steps the Form B
projector until idle. A checkpoint and its durability barrier end the build. SQLite
uses WAL, synchronous FULL, a bulk transaction, FTS5 optimize and a truncated WAL
checkpoint. Tantivy uses one indexing worker with 256 MiB of writer memory, commits and
waits for merges. Index bytes sum the lengths of files left by each build. Hirsel and
FTS5 retain document text. Tantivy retains postings and numeric document keys.

Each query pass warms its workers and takes a fixed number of queries from the shared
query order, cycling at the end. One and eight readers run closed-loop QPS and replay
the same open-loop Poisson schedule from `target/latency`. Worker `i` runs offsets
`i, i + readers, …` on a common clock. The runner checks sample counts and intended
send times. Raw records report p50/p95/p99/p99.9/max, service time, and start lag.
SUMMARY shows p50/p95/p99 measured from intended sends and flags saturation.
Eight-reader Tantivy and FTS5 runs share one index. Hirsel's Store snapshots and readers
stay in their owning unit, and the read-only declaration mode refuses projector
registration. Its eight units independently open private copies of the same checkpoint.
Copy, open and warm-up time are outside the query window. The distinct topology and
extra working sets make the eight-reader rows diagnostic for shared-index scaling.

**Projector tail and ingest.** The Hirsel driver verifies the actual tail row count
with `store.read_tail` before timing. It measures a published corpus and separate
unprojected backlogs of 100, 1,000 and 10,000 rows. Smoke defaults to 100. Each tail
takes an increasing prefix of deterministic copies of corpus documents with fresh
keys. The driver drains the largest backlog, then measures the same documents with
zero unprojected rows. The identical-terms oracle checks the tail query subset on each
snapshot. Native mode checks the published and unprojected rankings of the same
documents against each other. Each window has its own HDR distribution.

Two additional windows hold those last two snapshots while a writer advances the
live head. The writer schedules ten documents per 10 ms, durably commits each batch,
and reports achieved documents/s and how many are durable by the final query. The
reader and writer interleave at waits on one
Hirsel unit. The reader's retained snapshot fixes its visible document count and
backlog while the writer runs. These windows quantify query cost at a controlled
backlog under writer activity. They do not model fresh queries chasing a moving
projection frontier or parallel reader and writer CPU execution.

**Envelope and release criteria.** Each engine run uses the configured CPUs and a
24 GiB systemd memory cap by default. The host card records input and artifact hashes,
the dataset and toolchain pins, the rates and the query counts. Raw rows record the
effective cgroup settings, sampled peak memory and load, and process CPU and RSS.
Rounds rotate engine order and idle for 30 seconds between runs by default. SUMMARY
lists passing matched losses per round and keeps every refusal visible.

Publish shared-index comparisons only for passing configurations with the same
analyzer mode, workload, durability and effective envelope, three rotated full
rounds, default idle gaps, a complete host card, load at most 2 throughout, and no
saturated latency windows. Smoke, reduced tails and the Hirsel replica measurements
are diagnostic. The full run's fixed-count query passes report every round. This
slice covers warm queries and records file bytes. Cold starts and separate sync and
block-I/O diagnostics are outside its measurements.

Results are under `results/linux-x86_64/bm25/<stamp>-<corpus>[-smoke]/`. Track only
`host.json`, `raw.jsonl` and `SUMMARY.md`. Per-query rankings, schedules, latency
samples, datasets and index files live in the data directory. Use `--keep` to retain
a passing engine's working directory. Per-run logs are ignored.

## 14. Tier 3b vector search (slice S8)

From `store-bench/`, build the pinned Hirsel driver and install the peer wheels in an
ignored virtual environment. The toolchain recipe is in `datasets/MANIFEST.json`.

```sh
make vector
python3 -m venv build/vector-venv
build/vector-venv/bin/pip install numpy==2.5.5 faiss-cpu==1.14.3 usearch==2.26.6 \
  numkong==7.8.7 pylance==14.0.3 pyarrow==26.0.1 h5py==3.16.0
make -C .. -f tools/Makefile fetch SECTION=vector_datasets DATASET=siftsmall CACHE="$PWD/data/vector/downloads"
OPENBLAS_NUM_THREADS=2 build/vector-venv/bin/python tools/run.py --suite vector \
  --dataset siftsmall --smoke --rounds 3 --idle 0 --vector-rate 60
```

### Inputs and ground truth

The runner supports `siftsmall` (10,000 × 128, 100 test queries), `sift1m` (1,000,000 × 128)
and `glove-100-i8` (1,183,514 × 100). It verifies the manifest's archive hash on each
fetch, including cache hits. The local TexMex siftsmall archive and the pinned mirror
have different archive hashes. All four member files have identical SHA-256 hashes.
SIFT1M and GloVe use the pinned ANN-Benchmarks HDF5 files.

For SIFT, the loader checks that every coordinate is an integer in [0, 255]. The code
is `int8(x - 128)`, with the subtraction in a wider type. Each signed difference
`(q - 128) - (x - 128)` equals `q - x`, so squared L2 and distance ties are invariant.
The runner verifies the source top 10 against the exact i8 distance boundary.

For GloVe, the loader normalizes each original row and query to unit L2 norm. The
scale of dimension j is the maximum absolute normalized training coordinate in that
dimension divided by 127, or 1 if the dimension is zero. The loader divides by the
scale, rounds to nearest with ties to even, and clips to [-127, 127]. Every engine
optimizes raw integer dot product on those codes. The per-dimension scale and changed
norms can shift rankings. The runner reports exact i8 recall against original float
cosine separately, and reports each index's recall against both ground truths.
`host.json` records the scale array and original-neighbor agreement.

NumPy PCG64 with the manifest seed shuffles the source rows once. The insertion
position is the zero-based key, with the original source IDs recorded outside git.
Seeds +1 and +2 select the query order and mutation keys. The runner cyclically
permutes the vectors of the 10% selected keys and recomputes exact ground truth for
that state. Every IVF trainer gets the first `32 * clusters` shuffled codes, 512 on
siftsmall. The host card records the prefix hash. Centroid algorithms and codebooks
can differ across engines. Hirsel uses the pinned `4546352` toolchain and `vector@1`
sources at the same commit. The pinned version trains on the key-order prefix.
Commit `0034351e` changed training to sample the whole source and is outside this run.

VectorDBBench's `IntFilter` and `NewIntFilter` use `id >= int_value`, and
`backend/cases.py` calculates the threshold as a fraction of dataset size. The
benchmark labels rows by the fraction **admitted**. For p% admitted, the threshold
is `N - floor(p*N/100)`. The 1%, 50%, 90% and 99% rows each have their own exact
allowed-set ground truth. The source and commit are pinned in the manifest.

The oracle uses float64 matrix multiplication for dot products and reconstructs
squared L2 from exact integer sums. The maximum possible sums for these dimensions
are far below the integer precision limit of float64. It independently checks returned
i8 scores by widening before subtraction and multiplication. Flat search must
return the canonical ten IDs in score order and ascending numeric key order at ties,
with recall exactly 1.0 in every window. Approximate recall credits distinct hits at
or above the exact kth score, including tied boundary hits. Missing slots reduce recall.
A sweep that reads every partition must reach recall 0.99 for Hirsel Form B and FAISS IVF Flat,
which rank by exact scores; below that the row fails. The other approximate rows have no floor,
so their recall is a reported result. After its last window every engine counts the rows it holds,
and a count other than the dataset's fails the row; Hirsel counts by reading its table back.
A duplicate, out-of-range or disallowed hit fails the engine row. Hirsel hits must
also have exact i8 scores and use score order with key ties. The verifier reads the
rankings from both timed passes.

### Drivers and measurements

| Driver | Index and filters | Mutation visibility |
|---|---|---|
| Hirsel Form A | `vector.query` on a Store covering index, exact. Runs on siftsmall. | Form A is the base exactness check. |
| Hirsel Form B | `vector.query_ivf` with an allowed-key bitset and its built-in exact rerank. | Commit overwrites, measure before and after driving the projector to idle. Check observed tail rows on every reader. |
| NumPy 2.5.5 | Brute-force i8 vectors with widened integer operations. Slice the allowed suffix before scoring. | Synchronous overwrite. |
| FAISS 1.14.3 IVF Flat | The CPU wheel exports `IndexIVFFlat`. It consumes the signed codes exactly represented as float32. `IDSelectorRange` restricts the scan. | Synchronous remove and add under the same key and centroids. |
| FAISS 1.14.3 IVF RaBitQ | The same wheel exports `IndexIVFRaBitQ`. Four-bit row and query codes. Retrieve up to 100 native candidates and rerank in exact i8. Filter with `IDSelectorRange`. | Synchronous remove and add. Update the rerank codes in the same driver operation. |
| USearch 2.26.6 | Native `ScalarKind.I8` HNSW. The signed extremes round-trip through the index. `l2sq` and `ip` accept signed-byte inputs. The Python wheel has no predicate search argument. The driver overfetches up to `ceil(20/selectivity)` hits, capped by dataset size, then applies the ID threshold. | Synchronous remove and add. |
| Lance 14.0.3 | The `pylance` wheel builds and reads native five-bit `IVF_RQ`. FAISS k-means trains Lance's supplied centroids on the same prefix. The dataset uses losslessly widened float32 codes and pads GloVe with four zero dimensions for the native multiple-of-eight requirement. Use native prefilter and a 10× refine factor. | Merge-insert, measure the native unindexed scan, then add an index delta with the existing model. Check row and partition counts. |

Base IVF widths span 1 through the partition count in powers of two. HNSW sweeps
`ef` from 16 to 512. Filters and mutations use 8 probes or `ef=128`. The
manifest pins these choices. The synchronous peers report one updated state.
Lance and Hirsel expose both states. No writer runs during a query window.

Hirsel build timings include row commits, projection where applicable, and the
durable checkpoint. Lance includes dataset write, centroid training and index build.
FAISS and USearch report in-process index build time. NumPy operates on an already
loaded array. Index bytes are Store or Lance file lengths after build, FAISS or
USearch serialized sizes, or the NumPy code array size. FAISS RaBitQ includes its
original i8 rerank array. The disk engines also retain original rows and metadata.
RSS is the peak process RSS across the entire run, and raw rows include sampled
cgroup memory peak. The storage sizes and durability costs differ by driver.

Each engine enters its own transient systemd scope. The default is CPUs
`0-7,16-23` with a 24 GiB cap. The runner checks the effective CPU mask and cap.
Closed-loop QPS uses fixed-count windows. Open-loop workers replay the same
seeded Poisson schedule through `target/latency`; worker i takes every Nth send,
starting at i. Latency starts at the intended send, and the raw rows include
service time, start lag and saturation. Each configuration uses one and eight
readers. Hirsel's snapshots and Store readers stay in their owning units, so
the eight readers open independent copies of the checkpoint outside the timed
window. Peer readers share the same index. FAISS uses one OpenMP thread per
caller. Lance uses process-wide pools configured at eight CPU and eight I/O
threads. The eight-reader comparisons describe those topologies.

Rounds rotate engine order with 30 seconds idle by default. The report includes
the fixed-count median and range, Pareto points, per-round QPS at 0.90, 0.95
and 0.99 recall, filtered and mutable results, and losses at comparable quality
and offered rate. It retains refusals and failed oracle checks. Smoke rows,
noisy rows, and shared-index comparisons against the private Hirsel copies
are diagnostic. Full runs have the host load gate. The checked-in smoke uses
the short windows and zero idle in the command above.

This slice uses Lance as the database peer. Postgres 17 with pgvector HNSW and
IVFFlat, and the Cohere corpus, are deferred. The tracked smoke covers siftsmall.
SIFT1M and GloVe are available for extended runs.

Results are under `results/linux-x86_64/vector/<stamp>-<dataset>[-smoke]/`. Track
`host.json`, `raw.jsonl` and `SUMMARY.md`. Downloads, prepared inputs, executable
builds and detailed per-query evidence stay under ignored directories. Run with
`--keep` to retain passing engines' working directories.

## 15. Tier 1c OLTP (slice S3)

From `store-bench/`, build the peers and Hirsel with the pinned toolchain, then fetch the
optional TigerBeetle release. The Turso source pin is in `datasets/MANIFEST.json`.

```sh
make oltp
make tigerbeetle
python3 tools/run.py --suite oltp --scale 100 --rounds 3 --idle 0
python3 tools/run.py --suite oltp --scale 100 --rounds 3 --idle 0 --diag
```

`--workload` selects `transfer`, `smallbank` or `tatp`. The full financial matrix uses one,
eight and 64 clients, and the full TATP matrix uses one, four and 16 clients at 10K, 100K
and 1M subscribers. A scaled TATP run divides the 1M case by the scale. The runner rotates
the selected engines per configuration from round to round. Engines share each immutable
load, transaction trace and Poisson schedule. The host card records hashes, sizes, client
counts and offered rates. Every row starts with a fresh database and uses an independently
verified CPU set and memory cap. PostgreSQL 18 runs in its own scope, in the same CPU set with
its own memory cap, with Rust clients over a Unix socket. Its panel includes client CPU
and RSS and reports server cgroup CPU and peak memory separately in raw.jsonl.

### Workloads

**Contended transfer.** Keynote-2 initializes 100,000 accounts with a balance of
1,000,000,000 and transfers one unit per transaction. Draw the source and a distinct
destination from the same uniform or truncated Zipf 1.5 distribution. The runner uses
PCG64 and resamples equal destinations. Keynote-2 uses Mulberry32 and caps its resampling
loop. A transaction reads the source and destination, rejects insufficient funds, or
debits and credits atomically. Both the ending total and every account balance must match
the replay. The final balance scan also checks the non-negative invariant.
[Keynote-2 runner and sampler](https://github.com/clockworklabs/SpacetimeDB/tree/38af221c2c71be40a1987c73d0f91a9524ccede0/templates/keynote-2/src/core)

**SmallBank.** BenchBase's PostgreSQL sample lists Amalgamate 15%, Balance 15%,
DepositChecking 15%, SendPayment 25%, TransactSavings 15%, and WriteCheck 15% in that
order. `SmallBankConstants.java` defines an optional fixed hot set of 100 accounts and
a default percentage of 25%. `SmallBankWorker.java` selects both account IDs with
`Flat` and redraws duplicates. It does not use either hotspot constant. The trace
uses that uniform distribution and the source's 1M accounts and $10,000–$50,000
opening balances. [BenchBase sample config](https://github.com/cmu-db/benchbase/blob/33c00473807ebd49304d114a6d769d2d2b2bbb34/config/postgres/sample_smallbank_config.xml)
[BenchBase SmallBank source](https://github.com/cmu-db/benchbase/tree/33c00473807ebd49304d114a6d769d2d2b2bbb34/src/main/java/com/oltpbenchmark/benchmarks/smallbank)

SmallBank uses exact integer cents and packs the two balances beside one numeric
account key. It preserves the transaction mix and the BenchBase dollar amounts.
Amalgamate zeros both source balances and credits their sum to the destination's
checking. SendPayment transfers $5 with a checking-balance guard. TransactSavings
withdraws $20.20 with a savings-balance guard, DepositChecking adds $1.30 and WriteCheck
subtracts $5 plus a $1 penalty when total funds are insufficient. These rules differ
from the pinned Java body's Amalgamate and the signs of TransactSavings and WriteCheck.
The independent oracle checks total initial funds plus deposits minus withdrawals,
checks and fees, and the final value of each account. Balance returns the sum of both
balances. [BenchBase procedures](https://github.com/cmu-db/benchbase/tree/33c00473807ebd49304d114a6d769d2d2b2bbb34/src/main/java/com/oltpbenchmark/benchmarks/smallbank/procedures)

**TATP.** The adapter builds Turso's pinned `perf/tatp` and imports its unchanged
`Population` and `Generator`. The standard mix is GetSubscriberData 35%,
GetNewDestination 10%, GetAccessData 35%, UpdateSubscriberData 2%, UpdateLocation 14%,
InsertCallForwarding 2% and DeleteCallForwarding 2%. The generator uses
`((random(0, A) | random(1, P)) % P) + 1`, with `A = 65535` through 1M subscribers.
Each subscriber gets one to four types of access and facilities and zero to three
forwarding slots per facility. The shared-trace panel encodes every field in those
four logical tables as fixed-width rows using composite keys, plus the unique
subscriber-number lookup. It preserves the original point and join predicates,
checks forwarding parent and uniqueness constraints, and digests full read results.
InsertCallForwarding may reject on duplicate or missing facility. Reads and deletes
that find no row count as qualified transactions. A missing facility in
UpdateSubscriberData still permits its subscriber update, as the pinned harness does.
[Schema, transaction specification and generators](https://github.com/tursodatabase/turso/tree/84382d49e63d437c73272800544824aba28140fe/perf/tatp)

The separate duration panel invokes the pinned SQLite WAL and Turso MVCC drivers
with their SQL schema and upstream MQTh windows. Group commit is disabled on Turso.
`engines/turso-tatp/` adds a Hirsel arm that passes upstream per-connection requests
to in-process Hirsel Store clients and reports the results through Turso's per-kind
summary code. Hirsel executes its own warmup and clock window. The native harness
defaults to a 1 GiB SQLite or Turso cache per connection and passive checkpoints
every second. Hirsel uses its Store sizing and checkpoint policy. The panel uses
60 seconds measured after 10 seconds warmup at full scale and one second with no
warmup for smoke. It uses fresh load-warm stores without host-wide cache drops or
trim. Its MQTh and response-time rows describe that duration run. The strict replay
and sync gates apply to the fixed-trace rows.

### Serialization, timing and acceptance

| Engine | Transaction and durability settings |
|---|---|
| Hirsel | One Store owner processes a bounded in-process connection from client units and awaits `store.durable` for every mutation's ticket before replying. |
| SQLite | WAL with synchronous FULL read back at runtime. Every client has its own connection and uses BEGIN IMMEDIATE. Lock waits are part of latency and returned busy errors count as retries. |
| redb / LMDB | Native single-writer transactions. redb uses Immediate. LMDB uses its default sync and meta-sync flags. The benchmark acquires writer transactions for reads as well. |
| RocksDB | TransactionDB under one driver-side writer mutex, with WAL and synchronous WriteOptions. |
| PostgreSQL 18 | SERIALIZABLE. Financial clients lock existing accounts in key order. Deadlocks and serialization failures count as retries with the same requests. Write COMMIT calls serialize to preserve the individual sync floor. The packed TATP comparison serializes the whole operation. Durability and server version are read back. |

Population writes commit in chunks of 2,000 rows before the two windows. The closed-loop
pass reports committed TPS and the open pass reports HDR p50/p95/p99 from scheduled send
time, including wait and retry time. Client i issues every Nth request starting at i.
Each row records business rejections and retried database attempts separately.
The open HDR includes rejected requests and records saturation. The timing window
ends with the final response. The closed loop uses the warm pages left by population.
Open requests follow the closed window on the same database. CPU and peak RSS cover
the process run. Use rates below saturation for latency comparisons.

The writer assigns each operation a sequence after entry into the single-writer
transaction, or after acquiring all account row locks for PostgreSQL financial
transactions. Disjoint transactions may finish in a different order. The driver
returns a receipt only after the result is decided. The independent Python oracle
checks every request ID, read result, outcome, changed-row count, and final ordered
FP1 against a replay in that sequence. It checks funds or TATP's final schema
constraints separately. Hirsel also runs `store verify` on the resulting directory.
A failure stays visible in the run log and raw row, removes the row from the benchmark
tables and returns nonzero.

Diagnostics run separately. They record block writes and flush/FUA at the block
tracepoint, sync syscalls, io_uring sync submissions and completed file syncs (§3),
filtered to the process cgroup or PostgreSQL's server scope. Hirsel phase
markers use the raw write syscall tracepoint for absolute time because its app
monotonic clock starts at process launch. No initialization or final scrub events
count toward the transaction floors. The data drive reports write-through, so
the observable floor is at least one completed file sync per durable commit in each
nonempty window. Completed file syncs include O_DSYNC writes. The independent PostgreSQL
WAL counters also appear in raw.jsonl. The diagnostic result measures sync submission
on this filesystem. It does not establish power-cut recovery.

The Hirsel driver uses the same `store.run` API for every operation. In the pinned
Directory Store, `frame_draft` in `core/programs/store/store-commit.hirsel` encodes a
journal frame for a successful transaction with an empty write set. The driver awaits
durability for every effective mutation. Read-only successes can still generate file
syncs, with the journal grouping frames that arrive together. Consequently, the
file-syncs-per-mutation denominator makes this extra work visible in SmallBank and
especially TATP. These mixed rows measure the single-owner transactional API.

Only full-scale, load-matched runs qualify for a release comparison. Use the default
idle gap, at least three rotated rounds, load at most 2 throughout, passing exact
oracles, unsaturated matched latency windows and a passing diagnostic at the same
code revision. The losses table compares complete passing embedded round sets.
Publish PostgreSQL and the upstream TATP time-window results as separate panels.
Reduced configurations, zero idle and noisy windows are smoke evidence.

TigerBeetle's release tool reports a special-purpose ledger client/server panel
with its own batching and validation. The runner pins 0.16.33 to exercise batch
sizes 1 and 8190 with the native benchmark. The 0.17.9 pilot refused 8190 because
its multi-batch trailer consumes part of the message. The native shuffled Zipf
setting uses 0.99 and the CLI has no alpha override. Uniform and native Zipfian
numbers are labeled separately. Its fixed memory passes the 2 GiB cap every other engine
keeps, even with `--cache-grid=128MiB`, so under that cap the panel says it did not run.
[TigerBeetle 0.16.33 benchmark source](https://github.com/tigerbeetle/tigerbeetle/tree/972367f51e187d5bce7e04d868b787332c2701a5/src)

Results are written under `results/linux-x86_64/oltp/`. Track `host.json`,
`raw.jsonl` and `SUMMARY.md`. Source copies, databases, detailed receipts, latency
files, logs and builds stay outside git.

## 16. Tier 2a keynote-2: reactive app backend, end-to-end durable ack (slice S4)

```
make keynote2                               # place, SDK, peers' work tree
python3 tools/run.py --suite keynote2 --scale 10 --rounds 3   # smoke: 15 s windows
python3 tools/run.py --suite keynote2 --scale 1 --rounds 3    # publishable: 300 s after 30 s
```

Every engine serves the same workload to the same Node bench client: upstream's keynote-2
transfer benchmark (`templates/keynote-2` of the SpacetimeDB repository at the commit
`datasets/MANIFEST.json` `peers.keynote2` pins). `make stage-keynote2` checks the
reference clone and archives the template outside git. It then applies
`engines/keynote2/patches` and installs the locked dependencies. It then builds the
SpacetimeDB peer's upstream Rust module as optimized Wasm and generates the client
bindings from that artifact (§16.11). The patches add the Hirsel connector,
the strict oracle read and the driver `src/storebench.ts`, which wraps upstream's `runOne`.
They also fix the Convex seed, which upstream only logs on failure, and add the server
retry and settings read-backs.

### 16.1 Engines and procedure

| Engine | Server side |
|---|---|
| hirsel | The place `engines/hirsel/keynote2`, built at `hirsel_s4.commit`, with the `@hirsel/client` that the same toolchain's `hirsel sdk ts` emits beside the bindings, and its shipped NodeStorage. |
| hirsel-memclient | The same place, with the client `Storage` in memory. A labelled diagnostic, never a comparison row. |
| node-pg, bun-pg | Upstream's Node RPC server or Bun server over PostgreSQL 17.12 (image digest in MANIFEST): `fsync=on`, `synchronous_commit=on`, `full_page_writes=on`, SERIALIZABLE, unix socket. |
| node-sqlite-full | Upstream's SQLite RPC server with `SQLITE_MODE=realistic`: WAL with `synchronous=FULL`. |
| node-sqlite-default | The same server with `SQLITE_MODE` unset (upstream's default, `realistic_cached`). Not durable on power loss and never a best peer. |
| spacetimedb | `clockworklabs/spacetime` 2.16.3 by digest. The module is upstream's Rust module, built to optimized Wasm at the pinned release (§16.11). The client uses `withConfirmedReads(true)`. |
| convex | Self-hosted `convex-backend` by digest (revision 3d585751) with SQLite persistence and upstream's `convex-app`. |

Per round and engine, the runner:

1. starts a fresh server in the server cpuset. Host processes run in their own systemd
   scope with `MemoryMax`, and `taskset` applies their CPU affinity even when the user
   manager lacks the cgroup cpuset controller. Containers use `--cpuset-cpus` and `--memory`.
2. seeds 100,000 accounts at 1e9. The totals, read on a fresh connection, must be exact
   with no account changed.
3. runs the durability probe (below).
4. runs the cells α ∈ {0, 1.5} × pipelining {off, 40 in flight per worker} × 32 clients
   (64 with `--k2-clients 32,64`), each as one bench-client process in the client cpuset
   (`--k2-client-cpus`). `--k2-rate ladder` adds the fixed-arrival cells below.

Each cell is a warmup, then the measured window, then the strict `verify()` oracle on a
fresh connection: count = 100,000, sum = 100,000 × 1e9, min ≥ 0, and changed > 0. A cell
that fails the oracle or its durability read-back is dropped from every table, listed under
Failures, and the run exits non-zero. Transfers that fail, such as upstream's per-op
timeout (15 s) or an engine's conflict error, are counted and listed with their message.
They do not drop the row, because the money still balances.

The oracle must read one consistent state. PostgreSQL, SQLite and Hirsel compute the totals
in one statement or call. SpacetimeDB reads the subscribed client cache, which applies whole
transactions. Convex cannot read 100,000 documents in one query, so its oracle walks the table
by cursor, one query per page. A timed-out call is only abandoned by upstream's per-op
timeout, not cancelled, so its mutation can still commit while the oracle reads. In the first
smoke, four pipelined Convex cells failed the sum by 1 to 4 for this reason. The Convex oracle
now reads passes until two consecutive passes return identical balances in the same order, and
records the number of passes. Any commit during the first pass changes an account that pass
already read, so the second pass differs.

Rounds rotate the engine order. The memory cap applies per server process or container,
so the PostgreSQL rows get one cap for the database container and one for the RPC server.
Every server runs with the host's open-file limit (1,048,576): host processes inherit it, and
containers get it through `--ulimit nofile`. Upstream sets no limit for Convex, and Docker's
default soft limit is 1,024. At that limit, the pipelined cell (32 × 40 = 1,280 connections)
made the Convex backend fail `accept` with EMFILE. A commit then failed with "Write failed.
Unsure if transaction committed to disk.", and the backend shut itself down as a fatal error.

### 16.2 Durable-ack contracts (FR1)

An ack is the bench client receiving the transfer call's answer. Each contract below is the
system's own text at the pinned version.

| Engine | Contract, verbatim | Where |
|---|---|---|
| Hirsel | "no client byte for commit n is sent before `durable(n)` returns; a round staged at n's snapshot whose `durable` fails sends nothing of n, and a round staged and then released sends the same bytes as the same round run after `durable`" (L61 `release_after_durable`) | `core/programs/runner/RUNNER-SPEC.md:2005`. `runner.hirsel:2406` `release_held` calls `store.durable` (2414) or `store.durable_now` (2415) before publishing the release. |
| PostgreSQL | "Specifies how much WAL processing must complete before the database server returns a “success” indication to the client. … The local behavior of all non-off modes is to wait for local flush of WAL to disk." | PostgreSQL 17 documentation, §19.5.1, `synchronous_commit` |
| SQLite FULL | "FULL is atomic, consistent, isolated, and durable (ACID) in WAL mode" | sqlite.org `pragma.html#pragma_synchronous` |
| SQLite NORMAL | "A transaction committed in WAL mode with synchronous=NORMAL might roll back following a power loss or system crash." | sqlite.org `pragma.html#pragma_synchronous` |
| SpacetimeDB | "If `true`, send the subscription updates only after the transaction offset they're computed from is confirmed to be durable. If `false`, send them immediately." | `crates/client-api/src/routes/subscribe.rs:109-113` at 38af221 |
| Convex | No documented contract. In code, the committer answers the mutation (`result.send(Ok(commit_ts))`) only after its persistence write completes. A failed write raises "Write failed. Unsure if transaction committed to disk." | `crates/database/src/committer.rs:452-474` at 3d585751 |

Notes:

- **Hirsel's L61 was verified at the pinned commit.** The law was built in ad20e710 and flipped
  to RUN with its three mutants (`flush_on_staged`, `fence_on_staged`, `keep_after_poison`)
  recorded as caught in 18b5fc5a. `hirsel test . --filter test_release_after_durable --rerun`
  in `core/programs/runner` with the `hirsel_s4` toolchain passes:
  `pass executed runner@1/runner/test_release_after_durable`.
  STORE-SPEC has an unrelated L61. The one meant here is the Runner's.
- **SpacetimeDB reducer answers wait for durability.** The quoted text is about subscription
  updates, but it covers the caller's answer too. Both paths that answer a committed reducer
  send its `ReducerResult` with `Some(tx_offset)`: callers that also hold a subscription,
  and callers that hold none (`crates/core/src/subscription/module_subscription_manager.rs:2116-2121`
  and `2136-2147`). Under confirmed reads, the connection holds every message with an offset
  until the database's durable offset reaches it (`crates/core/src/client/client_connection.rs:107-110`,
  wait at 228-250). Durability comes from a group `flush_and_sync` of the commitlog per batch
  (`crates/durability/src/imp/local.rs`). A failed reducer's answer carries no offset
  (`module_subscription_actor.rs:464-472`), but such a reducer writes nothing.
- **Convex persists to a rollback journal at synchronous=FULL.** `SqlitePersistence::new`
  (`crates/sqlite/src/lib.rs:95`) opens the file with no pragma, and the write transaction
  commits at line 356. rusqlite 0.39 bundles libsqlite3-sys 0.37.0 with no
  `SQLITE_DEFAULT_SYNCHRONOUS` override, so SQLite's defaults apply. The live database
  header (bytes 18 and 19 = 1, 1) confirms the rollback journal, which SQLite documents as
  "FULL is not necessarily durable across a power loss in rollback mode, so if durability
  is desired, it is best to set the synchronous mode to EXTRA". The Convex row is labelled
  with that.

### 16.3 Read-backs and the upstream SQLite mode (FR1)

Every cell reads the durability settings back from the running server, and a mismatch
drops the cell:

- **PostgreSQL:** `fsync`, `synchronous_commit`, `full_page_writes`, `wal_sync_method` and
  the isolation level, read through the RPC server.
- **SQLite:** `PRAGMA journal_mode` and `PRAGMA synchronous` on the server's own connection.
  The full row must read `wal`/2 (FULL) and the default row `wal`/1, labelled
  "NORMAL (upstream default)".
- **Convex:** the journal mode from the database header, read inside the running container.

Upstream's SQLite modes are set in `src/connectors/sqlite_common.ts`:

- **Default when unset:** `realistic_cached` (line 14), which sets `journal_mode=WAL;
  synchronous=MEMORY` (44-48). MEMORY is not a `synchronous` keyword, and SQLite stores it
  as NORMAL: on a fresh rollback-journal file, `synchronous` reads 2 before the pragma and 1
  after it. A fresh file in this mode reads back `wal`/1.
- **`default`:** sets no pragma. `.env.example:22` sets `SQLITE_MODE=default`, and the
  source's comment under that case records the state it ran in as
  `journal_mode: 'wal', synchronous: 1`. better-sqlite3 12.11.1 compiles SQLite with
  `SQLITE_DEFAULT_WAL_SYNCHRONOUS=1` (`deps/defines.gypi:16`). So `default` reads
  WAL/NORMAL only on a file already in WAL mode; a fresh file reads back `delete`/2.

The upstream README does not say which mode its published SQLite row used. Its recorded
pragmas match WAL/NORMAL, so either `realistic_cached` or `default` on a WAL file. Both are
NORMAL and neither is durable on power loss, but which one ran is undetermined. This suite
runs the unset default (`realistic_cached`) as the upstream row and `realistic` (FULL) as
the durable SQLite row.

### 16.4 Durability probe (FR3)

Before the cells, one unrecorded window (α 0, pipelining off, 32 clients) runs with bpftrace
on the cgroup that writes the database. That cgroup is the Hirsel place, the PostgreSQL
container, the SQLite RPC server, or the SpacetimeDB or Convex container. It counts
successful synchronous writes and explicit fsync/fdatasync completions on journal
files, including io_uring writes. The write probe uses the effective O_DSYNC/O_SYNC or
RWF_DSYNC/RWF_SYNC flags and runs at write completion on ext4. A sync performed inside a
synchronous write counts only once. Journal files are Hirsel segments, PostgreSQL WAL
segments, SQLite WAL or rollback journal files, and SpacetimeDB commitlog segments.
The raw probe retains other file completions, including Hirsel END markers, separately.

The summary records acknowledged transfers and completion counts for segment, END and
other files. Synchronous write completions and explicit sync completions have separate
rows. A durable-labelled engine with acks must show journal completions. Segment
creation and extension can add operations. Power-cut recovery is checked separately.
Receipts with only aggregate counters retain the original names under Legacy.
Historical ext4 sync-path entry counts missed synchronous Direct writes.

### 16.5 Metrics

**Fixed arrivals (D10a).** Every engine replays the same seeded Poisson schedule
from `target/latency` at each rate. The ladder doubles from 250 to 16,000 arrivals/s and
stops after the first saturated rung in each engine, round and α. Each rung has
30 s of warmup and a 300 s measured window, with 32 workers and α ∈ {0, 1.5}.
Each worker admits at most 40 outstanding calls. Late arrivals keep their
intended timestamps. `--k2-rate` also accepts a single ladder rate.

The cohort includes every arrival whose intended time falls in the measured
window. Offered is the cohort size. Admitted counts arrivals handed to the
client before the window ends. Unsent is offered minus admitted. An arrival
counts as acked if it returns Ok within 15 s of its intended time, including
during drain. Unsent, failed and timed-out arrivals count as misses.

Before the reducer discards the binary records, it buckets launch lag
(`start - intended`) and acknowledgement latency (`end - intended`) for every
timely Ok on the same fixed upper-inclusive edges: 1 ms, 10 ms, 100 ms, 1 s,
5 s and 15 s. `latency_joint.launch_by_completion` is the count matrix whose
rows are launch-lag buckets and whose columns are acknowledgement-latency
buckets; bucket zero is the first edge. Its finite cells sum to timely acks.
Together with the separate terminal counts, finite cells + unsent +
`admitted_without_timely_ok` equal offered, drain acknowledgements included.

Fixed-arrival p50, p99 and p99.9 measure intended time to acknowledgement over
the whole cohort, with each miss ranked at infinity. A dash denotes an infinite
percentile for a recorded round. The comparison shows the median of three
qualified rounds and the individual rounds. Each rung prints offered, admitted,
acked and unsent, and is marked SAT when fewer than 95% of offered arrivals are
acked. The fixed-arrival table appears alongside the closed-loop results.

**Closed-loop cells.**

- **TPS:** divide in-window completions by the measured window. The table shows the mean
  over rounds ± the population standard deviation of interval TPS, with the round range.
  Each tick uses its elapsed duration, including the last partial interval up to the end
  of the window. Earlier receipts retain their nominal one-second samples.
- **Latency:** p50, p99 and p99.9 are medians of the round HDR percentiles. A round with
  no in-window completions leaves latency blank, as does its aggregate row. Each cell shows the individual rounds'
  p99, max, in-window and tail completions, failed calls, and the subset that timed out.
- **Retries:** the server's own retry counters, measured from the end of the probe.
- **CPU and RSS:** server CPU % covers all server cgroups over the cell's wall time. RSS is
  the peak sampled `memory.current` of those cgroups.
- **Client-bound rows:** client CPU % is upstream's. A row with client CPU at or above 90% of
  one core is marked client-bound (†). Such a row measures the bench client, not the server.
- **Losses (FR11):** cases where the qualified Hirsel arm is behind the best durable peer
  on median round TPS or median round p99. All configured rounds must qualify for both arms.
  The peers exclude node-sqlite-default and the diagnostic arm. An earlier peer session
  is identified in the row as `historical baseline: <session id>`.

For separate CPU profiles of verified matched Hirsel cells, use
`python3 tools/profile-matched.py RUN OUT --target place` or `--target node` with a
dedicated keynote2 build and an unused Store. The Place capture uses PMU cycles inside
the measured interval. V8 captures the complete client process, including setup and
drain. Each archive carries the window markers, profiler options, executable and
detached debug identities, process maps, raw samples, full weighted self and inclusive
tables, and caller coverage. Loss and unwind fields are null when the profiler does
not report them.

### 16.6 The shipped Hirsel client

`hirsel sdk ts` at the place pin writes the bindings to `keynote2-sdk/main` and the
shipped `@hirsel/client` to `keynote2-sdk/client`; the connector loads both from there.
Each worker opens a client, one WebSocket and a private NodeStorage directory. The SDK
keeps calls in flight up to the Place's call credit, across up to 32 ordered Wire lanes.
The Place also registers `null_transfer`, a compute entry with transfer's arguments
that touches no Store; `tools/keynote2_diag.py null` sends every transfer there for the
null-Place SDK ceiling, and `tools/keynote2_diag.py perf` records a system-wide `perf`
profile of one seeded cell. NodeStorage syncs the temporary file before rename and
the directory after rename. The memory-client diagnostic exercises the same SDK and place
with in-memory client storage.

Every cell runs its workers as async functions in one Node process, as
[upstream runOne](https://github.com/clockworklabs/SpacetimeDB/blob/38af221c2c71be40a1987c73d0f91a9524ccede0/templates/keynote-2/src/core/runner.ts#L349-L364)
does. The common 15 s per-operation timeout and shorter tail deadline cap how long
the benchmark waits. The underlying operation can continue after the timeout because
the benchmark passes no AbortSignal.

### 16.7 Deviations from the plan

- **SpacetimeDB runs from the official image,** pinned by digest, rather than a build of the
  pinned clone. The split launcher runs the 2.16.3 release binaries natively. Both run the
  same Rust module artifact (§16.11).
- **Two plan items are not run:** SpacetimeDB's conceded variants, batched SQLite and a
  PostgreSQL stored procedure.
- **PostgreSQL is 17, not upstream's 16,** to match Tier 1c.
- On the Linux S4 host, Docker's AppArmor profile denied the PostgreSQL entrypoint's
  signal to its temporary initialization server. The PostgreSQL containers use
  `--security-opt apparmor=unconfined` so the official entrypoint can finish startup.
- **Convex app dependencies use an npm lock** (`engines/keynote2/convex-app-package-lock.json`,
  convex 1.51.0), because upstream's `pnpm-lock.yaml` does not match its own `package.json`.
- **The host runs Node v25.2.1,** outside upstream's `engines` range
  (`^22.23.4 || ^24.22.1 || >=26.12.1`). npm warns EBADENGINE. The same Node runs every
  client and every Node server.

### 16.8 What a publishable Tier 2a result needs

A publishable result needs all of the following:

- `--scale 1`: 300 s windows after a 30 s warmup;
- at least three rotated rounds with the default idle gap;
- one-minute load average at most 2 before each cell starts, with the shared executor inactive;
- during each cell, each 10 s sample allows at most 0.50 cores for outside userspace in
  aggregate and at most 0.25 cores for any single PID. Outside CPU time on the pinned server
  and client threads averages at most 0.05 cores per cell, measured by scheduler trace;
- every cell passing the oracle and read-back, and every durable engine's probe showing syncs.
  PostgreSQL must report `full_page_writes=on` alongside the existing settings. Convex must
  have a readable SQLite rollback-journal header. The SpacetimeDB driver must report
  `stdb_confirmed_reads=true`.

Record the admission load, raw peak load, outside CPU deltas in 10 s intervals, and outside
CPU time on the pinned threads for each cell. Exclude the benchmark server, client, harness
and kernel I/O serving the benchmark when attributing outside work. Total load includes the
benchmark itself, so admission load and outside CPU measure interference from other work.
The summary joins interference verdicts by engine, round and cell. A missing verdict
prints as unknown and excludes the cell from the aggregates and best-peer comparisons.
The summary labels rotation from the recorded engine positions. Older summaries'
`noisy` field reports their historical total-load threshold.

After the interference logs cover the full run, regenerate the summary from the receipt
directory. From `store-bench/` run `../target/judge keynote2 RUN < datasets/MANIFEST.json > DIR/SUMMARY.md` with a fresh output directory. The writer accepts captured
logs, a keyed `interference.json`, or verdicts embedded in the raw rows. Add
`EARLIER_RUN` after `RUN` to compare with qualified peers from an earlier receipt.
Both paths are relative to the working directory. Rejected measurements still produce a report and return a nonzero exit status.

Results are written under `results/linux-x86_64/keynote2/<stamp>-s<scale>/`, where
`host.json`, `raw.jsonl` and `SUMMARY.md` are tracked. Logs, traces, databases and the work
tree stay outside git.

### 16.9 S4 interference audit

The dedicated host was bazelbox-02, with an EPYC 7401P, 24 cores and 48 threads, 125 GiB RAM and Samsung PM9A3 NVMe. The server used CPUs 0–7 and 24–31. The client used CPUs 12–19 and 36–43. Seven consecutive 10 s idle samples below load 1 preceded the run. The 300 s windows used the default 30 s warmup. [Recorded results](results/linux-x86_64/keynote2/20261127T005216Z-s1/SUMMARY.md)

Pinned outside CPU includes both boundary samples in full. The value is an upper bound on average interference on the dedicated threads.

| Engine | Round | Cell | Admission load | Raw peak load | Outside mean / peak cores | Peak single PID cores | Outside pinned cores | Gate |
|---|---:|---|---:|---:|---:|---:|---:|---|
| hirsel | 0 | a0-off-c32 | 1.25 | 3.70 | 0.0055 / 0.0119 | 0.0059 | 0.0030 | PASS |
| hirsel | 0 | a0-40-c32 | 1.87 | 3.18 | 0.0053 / 0.0109 | 0.0059 | 0.0045 | PASS |
| hirsel | 0 | a1.5-off-c32 | 1.94 | 4.18 | 0.0163 / 0.1656 | 0.1338 | 0.0127 | PASS |
| hirsel | 0 | a1.5-40-c32 | 1.96 | 2.90 | 0.0230 / 0.1904 | 0.1418 | 0.0064 | PASS |
| node-pg | 0 | a0-off-c32 | 1.95 | 4.14 | 0.0100 / 0.0436 | 0.0228 | 0.0049 | PASS |
| node-pg | 0 | a0-40-c32 | 1.95 | 3.84 | 0.0109 / 0.0614 | 0.0307 | 0.0063 | PASS |
| node-pg | 0 | a1.5-off-c32 | 1.96 | 2.85 | 0.0104 / 0.0188 | 0.0069 | 0.0070 | PASS |
| node-pg | 0 | a1.5-40-c32 | 2.00 | 4.35 | 0.0095 / 0.0158 | 0.0069 | 0.0076 | PASS |
| bun-pg | 0 | a0-off-c32 | 1.91 | 5.05 | 0.0088 / 0.0267 | 0.0109 | 0.0055 | PASS |
| bun-pg | 0 | a0-40-c32 | 1.92 | 4.95 | 0.0088 / 0.0208 | 0.0099 | 0.0054 | PASS |
| bun-pg | 0 | a1.5-off-c32 | 1.93 | 3.80 | 0.0175 / 0.1931 | 0.1455 | 0.0081 | PASS |
| bun-pg | 0 | a1.5-40-c32 | 1.89 | 5.65 | 0.0163 / 0.1712 | 0.1405 | 0.0074 | PASS |
| node-sqlite-full | 0 | a0-off-c32 | 2.00 | 2.68 | 0.0122 / 0.0386 | 0.0149 | 0.0084 | PASS |
| node-sqlite-full | 0 | a0-40-c32 | 1.93 | 2.69 | 0.0084 / 0.0178 | 0.0069 | 0.0083 | PASS |
| node-sqlite-full | 0 | a1.5-off-c32 | 1.93 | 2.41 | 0.0109 / 0.0277 | 0.0089 | 0.0106 | PASS |
| node-sqlite-full | 0 | a1.5-40-c32 | 1.90 | 3.13 | 0.0164 / 0.0278 | 0.0059 | 0.0201 | PASS |
| node-sqlite-default | 0 | a0-off-c32 | 1.65 | 2.79 | 0.0391 / 0.1939 | 0.1514 | 0.0161 | PASS |
| node-sqlite-default | 0 | a0-40-c32 | 1.94 | 2.70 | 0.0239 / 0.1652 | 0.1157 | 0.0147 | PASS |
| node-sqlite-default | 0 | a1.5-off-c32 | 1.89 | 2.74 | 0.0149 / 0.0208 | 0.0069 | 0.0137 | PASS |
| node-sqlite-default | 0 | a1.5-40-c32 | 1.87 | 2.71 | 0.0156 / 0.0257 | 0.0079 | 0.0133 | PASS |
| spacetimedb | 0 | a0-off-c32 | 1.96 | 6.23 | 0.0186 / 0.0316 | 0.0099 | 0.0183 | PASS |
| spacetimedb | 0 | a0-40-c32 | 1.96 | 4.32 | 0.0196 / 0.0317 | 0.0089 | 0.0200 | PASS |
| spacetimedb | 0 | a1.5-off-c32 | 1.87 | 6.65 | 0.0183 / 0.0267 | 0.0069 | 0.0203 | PASS |
| spacetimedb | 0 | a1.5-40-c32 | 1.97 | 5.37 | 0.0182 / 0.0257 | 0.0069 | 0.0221 | PASS |
| convex | 0 | a0-off-c32 | 2.00 | 10.14 | 0.0115 / 0.0218 | 0.0069 | 0.0143 | PASS |
| convex | 0 | a0-40-c32 | 1.96 | 8.77 | 0.0127 / 0.0247 | 0.0069 | 0.0142 | PASS |
| convex | 0 | a1.5-off-c32 | 1.86 | 5.09 | 0.0123 / 0.0306 | 0.0079 | 0.0156 | PASS |
| convex | 0 | a1.5-40-c32 | 1.94 | 7.88 | 0.0177 / 0.1600 | 0.1333 | 0.0148 | PASS |
| hirsel-memclient | 0 | a0-off-c32 | 1.60 | 2.24 | 0.0113 / 0.0217 | 0.0069 | 0.0152 | PASS |
| hirsel-memclient | 0 | a0-40-c32 | 1.87 | 2.89 | 0.0123 / 0.0178 | 0.0079 | 0.0163 | PASS |
| hirsel-memclient | 0 | a1.5-off-c32 | 1.90 | 2.35 | 0.0117 / 0.0257 | 0.0059 | 0.0139 | PASS |
| hirsel-memclient | 0 | a1.5-40-c32 | 1.90 | 2.20 | 0.0182 / 0.1648 | 0.1283 | 0.0138 | PASS |
| node-pg | 1 | a0-off-c32 | 1.99 | 4.46 | 0.0178 / 0.1303 | 0.1125 | 0.0089 | PASS |
| node-pg | 1 | a0-40-c32 | 1.95 | 4.04 | 0.0204 / 0.2013 | 0.1569 | 0.0161 | PASS |
| node-pg | 1 | a1.5-off-c32 | 1.92 | 2.98 | 0.0116 / 0.0217 | 0.0069 | 0.0118 | PASS |
| node-pg | 1 | a1.5-40-c32 | 1.85 | 4.36 | 0.0091 / 0.0148 | 0.0079 | 0.0086 | PASS |
| bun-pg | 1 | a0-off-c32 | 1.95 | 4.80 | 0.0077 / 0.0177 | 0.0069 | 0.0051 | PASS |
| bun-pg | 1 | a0-40-c32 | 1.95 | 5.27 | 0.0159 / 0.1350 | 0.1202 | 0.0046 | PASS |
| bun-pg | 1 | a1.5-off-c32 | 1.94 | 3.21 | 0.0114 / 0.0463 | 0.0207 | 0.0061 | PASS |
| bun-pg | 1 | a1.5-40-c32 | 1.96 | 5.04 | 0.0094 / 0.0177 | 0.0069 | 0.0060 | PASS |
| node-sqlite-full | 1 | a0-off-c32 | 1.98 | 2.03 | 0.0080 / 0.0138 | 0.0069 | 0.0068 | PASS |
| node-sqlite-full | 1 | a0-40-c32 | 1.75 | 2.54 | 0.0115 / 0.0375 | 0.0168 | 0.0086 | PASS |
| node-sqlite-full | 1 | a1.5-off-c32 | 1.97 | 2.37 | 0.0107 / 0.0671 | 0.0493 | 0.0082 | PASS |
| node-sqlite-full | 1 | a1.5-40-c32 | 1.87 | 2.36 | 0.0094 / 0.0178 | 0.0079 | 0.0062 | PASS |
| node-sqlite-default | 1 | a0-off-c32 | 1.85 | 2.60 | 0.0247 / 0.1627 | 0.1066 | 0.0090 | PASS |
| node-sqlite-default | 1 | a0-40-c32 | 1.99 | 2.45 | 0.0241 / 0.4791 | 0.4003 | 0.0347 | FAIL (original) |
| node-sqlite-default | 1 | a0-40-c32 | 1.15 | 2.45 | 0.0161 / 0.1953 | 0.1398 | 0.0059 | PASS (replacement) |
| node-sqlite-default | 1 | a1.5-off-c32 | 1.93 | 2.88 | 0.0109 / 0.0434 | 0.0197 | 0.0068 | PASS |
| node-sqlite-default | 1 | a1.5-40-c32 | 1.91 | 3.03 | 0.0184 / 0.1420 | 0.1124 | 0.0108 | PASS |
| spacetimedb | 1 | a0-off-c32 | 1.88 | 5.22 | 0.0089 / 0.0227 | 0.0138 | 0.0060 | PASS |
| spacetimedb | 1 | a0-40-c32 | 1.87 | 4.95 | 0.0130 / 0.1457 | 0.1250 | 0.0075 | PASS |
| spacetimedb | 1 | a1.5-off-c32 | 1.95 | 5.16 | 0.0074 / 0.0158 | 0.0069 | 0.0060 | PASS |
| spacetimedb | 1 | a1.5-40-c32 | 1.97 | 4.92 | 0.0081 / 0.0197 | 0.0059 | 0.0081 | PASS |
| convex | 1 | a0-off-c32 | 1.88 | 10.69 | 0.0092 / 0.0246 | 0.0069 | 0.0095 | PASS |
| convex | 1 | a0-40-c32 | 1.96 | 8.91 | 0.0086 / 0.0197 | 0.0059 | 0.0086 | PASS |
| convex | 1 | a1.5-off-c32 | 1.94 | 6.23 | 0.0081 / 0.0167 | 0.0069 | 0.0089 | PASS |
| convex | 1 | a1.5-40-c32 | 1.85 | 7.12 | 0.0085 / 0.0197 | 0.0069 | 0.0083 | PASS |
| hirsel-memclient | 1 | a0-off-c32 | 1.28 | 2.37 | 0.0080 / 0.0158 | 0.0069 | 0.0086 | PASS |
| hirsel-memclient | 1 | a0-40-c32 | 1.90 | 2.27 | 0.0072 / 0.0138 | 0.0059 | 0.0051 | PASS |
| hirsel-memclient | 1 | a1.5-off-c32 | 1.99 | 2.15 | 0.0073 / 0.0138 | 0.0059 | 0.0057 | PASS |
| hirsel-memclient | 1 | a1.5-40-c32 | 1.91 | 2.28 | 0.0075 / 0.0158 | 0.0059 | 0.0059 | PASS |
| hirsel | 1 | a0-off-c32 | 1.98 | 4.10 | 0.0072 / 0.0138 | 0.0059 | 0.0047 | PASS |
| hirsel | 1 | a0-40-c32 | 1.86 | 3.38 | 0.0068 / 0.0128 | 0.0069 | 0.0043 | PASS |
| hirsel | 1 | a1.5-off-c32 | 1.98 | 4.11 | 0.0065 / 0.0148 | 0.0059 | 0.0041 | PASS |
| hirsel | 1 | a1.5-40-c32 | 1.85 | 3.51 | 0.0067 / 0.0157 | 0.0069 | 0.0042 | PASS |
| bun-pg | 2 | a0-off-c32 | 1.91 | 5.31 | 0.0159 / 0.1593 | 0.1278 | 0.0055 | PASS |
| bun-pg | 2 | a0-40-c32 | 1.96 | 4.80 | 0.0077 / 0.0157 | 0.0069 | 0.0041 | PASS |
| bun-pg | 2 | a1.5-off-c32 | 1.88 | 3.29 | 0.0080 / 0.0256 | 0.0079 | 0.0051 | PASS |
| bun-pg | 2 | a1.5-40-c32 | 1.97 | 4.87 | 0.0174 / 0.1709 | 0.1493 | 0.0136 | PASS |
| node-sqlite-full | 2 | a0-off-c32 | 1.95 | 2.49 | 0.0174 / 0.1621 | 0.1414 | 0.0135 | PASS |
| node-sqlite-full | 2 | a0-40-c32 | 1.99 | 2.33 | 0.0108 / 0.0196 | 0.0069 | 0.0090 | PASS |
| node-sqlite-full | 2 | a1.5-off-c32 | 1.85 | 2.42 | 0.0108 / 0.0196 | 0.0069 | 0.0109 | PASS |
| node-sqlite-full | 2 | a1.5-40-c32 | 1.91 | 2.81 | 0.0176 / 0.1621 | 0.1257 | 0.0105 | PASS |
| node-sqlite-default | 2 | a0-off-c32 | 1.66 | 3.07 | 0.0121 / 0.0501 | 0.0197 | 0.0145 | PASS |
| node-sqlite-default | 2 | a0-40-c32 | 2.00 | 2.88 | 0.0127 / 0.0472 | 0.0167 | 0.0141 | PASS |
| node-sqlite-default | 2 | a1.5-off-c32 | 1.91 | 2.71 | 0.0121 / 0.0364 | 0.0098 | 0.0131 | PASS |
| node-sqlite-default | 2 | a1.5-40-c32 | 1.92 | 2.56 | 0.0203 / 0.1573 | 0.1140 | 0.0192 | PASS |
| spacetimedb | 2 | a0-off-c32 | 1.86 | 5.41 | 0.0150 / 0.0326 | 0.0099 | 0.0152 | PASS |
| spacetimedb | 2 | a0-40-c32 | 1.94 | 4.66 | 0.0117 / 0.0167 | 0.0069 | 0.0114 | PASS |
| spacetimedb | 2 | a1.5-off-c32 | 1.97 | 5.53 | 0.0121 / 0.0235 | 0.0078 | 0.0115 | PASS |
| spacetimedb | 2 | a1.5-40-c32 | 1.92 | 5.06 | 0.0194 / 0.2629 | 0.1275 | 0.0146 | PASS |
| convex | 2 | a0-off-c32 | 1.85 | 9.20 | 0.0128 / 0.0246 | 0.0138 | 0.0128 | PASS |
| convex | 2 | a0-40-c32 | 1.91 | 8.45 | 0.0171 / 0.1558 | 0.1127 | 0.0162 | PASS |
| convex | 2 | a1.5-off-c32 | 1.88 | 3.86 | 0.0184 / 0.1568 | 0.1058 | 0.0184 | PASS |
| convex | 2 | a1.5-40-c32 | 1.85 | 7.23 | 0.0113 / 0.0235 | 0.0069 | 0.0141 | PASS |
| hirsel-memclient | 2 | a0-off-c32 | 1.85 | 2.42 | 0.0096 / 0.0157 | 0.0069 | 0.0130 | PASS |
| hirsel-memclient | 2 | a0-40-c32 | 1.99 | 2.52 | 0.0106 / 0.0157 | 0.0059 | 0.0126 | PASS |
| hirsel-memclient | 2 | a1.5-off-c32 | 1.86 | 2.34 | 0.0125 / 0.0226 | 0.0069 | 0.0153 | PASS |
| hirsel-memclient | 2 | a1.5-40-c32 | 1.90 | 2.72 | 0.0120 / 0.0285 | 0.0079 | 0.0139 | PASS |
| hirsel | 2 | a0-off-c32 | 1.96 | 3.86 | 0.0102 / 0.0177 | 0.0069 | 0.0128 | PASS |
| hirsel | 2 | a0-40-c32 | 1.97 | 3.00 | 0.0119 / 0.0196 | 0.0069 | 0.0125 | PASS |
| hirsel | 2 | a1.5-off-c32 | 1.89 | 4.52 | 0.0113 / 0.0206 | 0.0069 | 0.0157 | PASS |
| hirsel | 2 | a1.5-40-c32 | 1.90 | 2.83 | 0.0119 / 0.0235 | 0.0059 | 0.0136 | PASS |
| node-pg | 2 | a0-off-c32 | 1.89 | 4.73 | 0.0106 / 0.0206 | 0.0069 | 0.0079 | PASS |
| node-pg | 2 | a0-40-c32 | 1.94 | 4.32 | 0.0086 / 0.0176 | 0.0069 | 0.0056 | PASS |
| node-pg | 2 | a1.5-off-c32 | 1.87 | 3.26 | 0.0078 / 0.0195 | 0.0068 | 0.0058 | PASS |
| node-pg | 2 | a1.5-40-c32 | 1.96 | 4.16 | 0.0093 / 0.0186 | 0.0078 | 0.0065 | PASS |

96/96 slots qualified for the comparison.

### SQLite DEFAULT replacement

At 05:43:56–05:44:06Z, unattended-upgrades used 4.06 CPU seconds. This exceeded the 0.25-core single-PID limit for SQLite DEFAULT round 1, α 0, pipeline 40. The original sample recorded 2,934.63 TPS, p50 434.687 ms, p99 460.031 ms, and 1 operation timeout.

The one-cell replacement used a fresh 100,000-account seed, the same durability probe and 30 s warmup, and recorded 2,849.70 TPS, p50 446.719 ms, p99 486.655 ms, and 1 operation timeout. It passed verification and interference and fills round 1 in the results.

### 16.10 Layered keynote 2 diagnostics

Build once in dedicated directories. These commands are for Linux and use the
same manifest pins and Place source as the keynote 2 cell. The layered build
grants a separate loopback port, 44110, and skips all peer database builds.
It also builds the Rust driver using a pinned Hirsel runtime frame codec.

```sh
export STORE_BENCH_BUILD=/tmp/keynote2-layered-build
export STORE_BENCH_DATA=/tmp/keynote2-layered-data
make keynote2-layered
```

Choose disjoint CPU sets on the local host. Put the Place on the server set
and all benchmark workers in a single client process on the client set, as
in §16.1. Give the null peer a separate CPU set so its CPU can be measured
independently. The CPU numbers below are example pins for a local run.

```sh
python3 tools/keynote2_layered.py native --server-cpus 4-7,20-23 --client-cpus 8-11
python3 tools/keynote2_layered.py sdk --server-cpus 4-7,20-23 --client-cpus 8-11 --peer-cpus 12-15
python3 tools/keynote2_layered.py decompose --server-cpus 4-7,20-23 --client-cpus 8-11 --peer-cpus 12-15
```

All three accept `--accounts`, `--workers`, `--alpha`, `--depth`, `--warmup`,
`--seconds` and `--pairs`. The two bare clients and upstream use the same
upstream-generated account pair sequence, one-unit transfers and worker
offsets. The default is closed loop. A native run with `--rate N` schedules
N arrivals per second across workers independently of completions. If a worker
has no room, the next arrival keeps its original timestamp. The output counts
arrivals that had no room before the window ended and separately counts
replies drained after the window.

- **Native → Place.** A single Rust process opens one TCP WebSocket per
  worker. It exchanges Hello, Welcome and Placed, accepts the executable
  identity and lends each pending call its own stream, up to `min(depth, 1+q)`
  per connection. A stream starts at the Welcome time, and its recorded
  position advances after a matching returned outcome. The same Place sends
  that outcome under the durable-ack rule in §16.2. Local client state is in
  memory. A lost connection fails the run so an unanswered operation can
  never be replaced by a new identity. This measures healthy Place throughput
  and its process CPU with a native driver. The live run does not qualify
  client-process crash recovery or the maximum sustainable offered rate.
- **SDK → null peer.** A minimal Node loop uses the packed client and generated
  transfer bindings with the benchmark's in-memory Storage adapter. It sends
  calls to a peer in a microtask or to a separate process over loopback.
  Startup captures decoded and raw frame evidence from the real Place, then
  byte-compares Hello's replies and the response to two positions plus a
  repeated position. This detects reply shape, entry slot and call identity
  drift. The check uses the Place's observed fence numbers and separately
  checks that the repeat applied only once. Runtime uses synthetic monotone
  fences. The peer exercises successful keynote 2 transfers for a healthy
  session. The in-process client CPU includes its peer. The loopback client
  CPU includes its socket work. A matched loopback NodeStorage pass shows
  the file-backed adapter's cost. Separate instrumented passes report V8
  allocation estimates and heap deltas, structured clones, codec operations,
  WebSocket sends and calls to Node's socket write method. Those passes also
  retain CPU and heap profiles. Allocation sampling covers V8 heap objects.
- **Decompose.** One seeded Place and one set of artifacts serve native,
  upstream with the SDK, and the bare loop with the SDK. The null peer and
  upstream with an immediately returning connector complete the five rows.
  Repeat native and upstream for a within-session A/A comparison. The real
  SDK rows use NodeStorage. Subtracting real bare-loop client CPU from real
  upstream client CPU estimates driver contribution at their respective
  rates. The no-op row gives an independent upstream driver measurement at
  its own rate. Subtracting in-process CPU from the sum of loopback client
  and peer CPU estimates the transport effect. Batching, scheduler behavior,
  and storage costs depend on offered load and arrivals, so the differences
  need not add to a single transfer cost.

The table and trailing JSON line contain TPS and p50/p90/p99/p99.9/max reply
latency from a three-digit HDR-style histogram. Node occupancy counts launched
application calls and can include queued SDK calls. Native occupancy counts
wire calls. CPU uses native `getrusage`, Node process CPU usage and Linux
`/proc/<pid>/stat` for other processes. The CPU window includes draining calls
launched before the deadline and CPU per completion uses the drained
completions too. TPS and latency use only replies received within the
measurement window. Standalone SDK mode stops the Place after validation,
before timing the null peer. Logs, the raw exchange, and profiles go in a
new outside-git directory. The command prints its path and emits a JSON
result there. These diagnostics stay outside the publication cells.

### 16.11 The SpacetimeDB Rust peer

The SpacetimeDB peer runs upstream's keynote-2 Rust module
(`templates/keynote-2/rust_module`) as Wasm. Upstream's TypeScript module is not built or
run. `datasets/MANIFEST.json` `peers.keynote2.rust_module` pins the release clone and
commit (v2.16.3), the hashes of the module's `Cargo.toml`, `.cargo/config.toml` and
`src/lib.rs`, the lock file (`engines/keynote2/rust-module-Cargo.lock`), the toolchain,
the cargo arguments, the wasm-opt version and arguments, and the hashes of the raw and
optimized artifacts.

`tools/keynote2_stdb.py` builds it as `spacetime build` does for a release build
(`crates/cli/src/tasks/rust.rs:12-24`, `tasks/mod.rs:36-41`):

1. It archives the complete release tree, so the module's path dependency on
   `crates/bindings` resolves, at the fixed path `/tmp/store-bench-keynote2-rust`.
   Panic locations embed the path, so the artifact is only reproducible there.
2. It runs `cargo build --release --locked --target=wasm32-unknown-unknown` with the pinned
   toolchain (rustc 1.97.1). The module's own config sets `debuginfo=0` and `panic=abort`.
3. It runs the pinned image's `wasm-opt -all -g -O2` and checks both artifact hashes against
   the manifest.
4. It generates the TypeScript and Rust bindings with the image's `spacetime generate
   --bin-path` from the optimized bytes, and writes `build/keynote2-stdb/module.json`
   with the provenance and the binding digests.

Both launchers publish the artifact with `spacetime publish --bin-path` and admit a cell
only with all of the following evidence. A refusal stops the cell.

- **Inputs.** The provenance file matches the manifest pin, and the bindings in the client
  tree are byte-equal to the ones generated from the artifact.
- **Disk.** The server argv has no `--in-memory`, and the database has a commitlog under
  `replicas/*/clog`. The split launcher also requires the commitlog to grow during the
  measured window.
- **Identity.** `GET /v1/database/test-1` reports host type `Wasm` and the expected
  `initial_program`. `SELECT program_kind, program_hash FROM st_module` returns exactly one
  row `[0, H]`, where kind 0 is Wasm and H is the pinned Keccak-256 of the optimized bytes
  printed as the server prints it (little-endian, so the byte-reversed digest). The `schema`
  endpoint reports `accounts(id u32 primary key, balance i64)` and the reducers
  `seed(u32, i64)` and `transfer(u32, u32, i64)`.
- **Transport.** `tools/keynote2_ws_audit.mjs`, which every launcher loads into every Node
  client with `--import`, records each WebSocket open. Every subscribe connection must
  negotiate `v3.bsatn.spacetimedb` with `confirmed=true` in its query. The driver's
  receipts must say confirmed reads.
- **Recovery.** After the run, the launcher kills the server with SIGKILL and restarts it
  on the same data directory without reseeding. The account oracle read on a fresh
  connection must match the totals before the kill.

The readback rules apply the same evidence to recorded rows, so a row from the earlier
TypeScript module no longer qualifies on re-summary. `tools/keynote2_stdb_controls.py`
runs the admitted case and one refusal per rule through either launcher. Stale bindings,
missing provenance, a different program, `--in-memory` in the argv or in a running server
(split launcher only) and unconfirmed replies are refused live. A JavaScript module and
missing server evidence are judged on the admitted server's recorded facts, altered.

Build the Linux sampler with `make -f tools/Makefile counters` at the repository root before a counter run. Include `target/counters` at the same relative path in the host handoff. The sampler reads the selected block device, cgroup CPU usage and main thread ticks at both ends of the window.

**Native Rust SDK cells (`tools/keynote2_native_run.py`).** The native drivers in
`engines/keynote2/sdk-native` share one workload crate, so all arms draw the same pair
stream and run the same windows, depth and account oracle. The SpacetimeDB driver uses stock
`spacetimedb-sdk 2.16.3` on direct connections to port 3300. That SDK drops the HTTP 101
response (`src/websocket.rs:337`) and never reports the confirmed-read setting back, so the
runner observes both itself:

- Before the driver starts, a packet socket opens on loopback. Its kernel filter passes only
  packets to or from port 3300 whose payload starts an HTTP head. No proxy sits on the path
  and the SDK is not modified.
- When the driver has finished warmup, the runner drains and closes the socket. The start
  gate is written after that, so nothing is captured in the measured window.
- Each measured connection needs exactly one upgrade. It must ask for `confirmed=true`,
  `compression=None` and `v2.bsatn.spacetimedb`, and be answered by a 101 that selects that
  protocol and carries the `Sec-WebSocket-Accept` of the request's own key.
- The client ports must equal the established connections that the driver process holds and
  the ones that the attested server process holds, and number `--clients`.
- `measured-transport.json` records those facts per connection. Credentials, WebSocket keys
  and other headers are never recorded. A missing, extra, unconfirmed or dropped handshake
  refuses the cell before timing.

The server then sends a v2 reducer reply only once the transaction's offset is durable
(`crates/core/src/client/client_connection.rs`, `recv_many`), and that offset advances after
the commitlog's `fdatasync` (`crates/durability/src/imp/local.rs`, `flush_and_sync`). A
successful `transfer` replies `OkEmpty`; Hirsel's replies `Ok(())`. No arm subscribes to
anything before or during the window.

Host load must be below 1 before a cell starts. It is not checked again after warmup, since
that would idle the warmed sessions for a time that differs per arm.

`tools/keynote2_native_report.py CELL_DIR...` writes the comparison. Only send-once is scored
against SpacetimeDB. It refuses a score when an envelope, limit, driver or replicate count
differs, a transfer failed, an oracle or reopen check is missing, or a measured connection has
no confirmed-read evidence. `recovered` retains replies for retries on one FIFO per client,
which stock SpacetimeDB does not, so its cost is reported against send-once.

## 17. Paired keynote-2 sessions

Write down the engines, cells, artifact digests, workload inputs, success
oracle, primary metric and sample count before running. Keep the same host
reservation, CPU sets, durability contracts, client storage mode, seeds,
warmup, measurement and drain rules across each pair. Seed a fresh Store
image for each engine block. Retain run order and all refused cells.

For a two-engine session, run Hirsel then the pinned peer in the first block
and the peer then Hirsel in the next. Rotate the starting engine in larger
matrices until each engine occupies each position equally often. Rotate cell
order in the same way across blocks, using the same order for both engines in
a matched block. Reverse the cell order in the second block for a two-cell
session. Report fixed-arrival and closed-loop cells under their own §16 rules.

Interleave same-build A/A controls with the measurement blocks. Run at least
three A/A pairs per reported cell, alternating the order of the two identical
arms. Retain both values, the paired ratios and the range across the six
measurements as a percentage of their median. Instructions per verified
transfer are a trend until that range is below 0.5% for each cell.

For a causal claim, schedule a separate baseline/candidate comparison with
one change and all other inputs pinned. Alternate baseline/candidate order.
Use the per-cell ratios of paired observations and report their median,
range and a 95% interval over pairs. Use the larger
of the paired A/A ratio range and the before/after interval width as the
session's observed precision. If the candidate interval includes equality
or the effect is inside the A/A spread, mark the claim unresolved. Report
missing pairs along with the interval method.

### 17.1 Nightly fixed counts and per-ack receipts

`tools/keynote2_counts_run.py` reads one fresh Directory Place built from the
benchmark app, its generated bindings, and the installed packed SDK's
`dist` directory. The Place's baked directory grant must match `--store`.
It seeds 8,192 accounts, submits 4,096 transfers on disjoint account pairs,
then checks every resulting balance and the table totals. It records
counters between the first submission and the last settled call. Seed and
read-back stay outside the counter window.

- `S4/transfer/body` uses `--symbols` and checks exactly 8,192 fetches,
  8,192 puts, and 4,096 admissions. For each Place ELF, resolve the Store
  `fetch`, `put`, and folded `admit_while` entry symbols using its
  detached DWARF. Supply a JSON object of symbol lists keyed by `fetches`,
  `puts`, and `admissions`. Choose the entry used by transfer at each
  call site, including any checked entry that the compiler calls directly.
  Counting both a wrapper and its implementation would count one call twice.
  If a build inlines a counted entry, follow the emitted calls to the first
  distinct operation that both paths reach. In the format-18 release build,
  both typed fetches reach `fetch_bytes`. Format 18 reserves stream admission in memory and persists the terminal
  reply with the effect. The receipt has one admission row.
- `S4/sdk/steady/one` checks the JSON count emitted by
  `sdk.client:packed_consumer`. Require its packed test to pass and preserve
  the generated-fixture reply oracle. Pass
  `--sdk-contract HIRSEL/crates/hirsel-sdk/client/tests/packed-counts.json`
  using the producer's Hirsel revision. The contract specifies the exact
  counts, including the intent, bind, send mark, and settlement writes.
- `S4/durable/retry` consumes executed Cranelift test receipts for Runner
  `test_release_after_durable` and Store `journal_test_streams` and
  `stream_quota_reopen_lost_response`. These cover a withheld and failed
  durable ticket, duplicate reply recovery, changed-digest refusal, and
  exactly-once effects after reopen. Any failed case fails the row. A refused
  or unexecuted case makes the row incomplete.

Build with `make -f tools/Makefile counted` at the repository root and include `target/counted` in the host handoff.
From the suite directory, run `../target/counted ROW RECEIPT...` for the nightly verdict.
Use relative paths below the working directory. Supply `--sdk-contract PATH` for the SDK row.
Exit codes 0, 1 and 2 mean pass, failed assertions and refused evidence respectively.
With no `--symbols`, the fixed cohort records leader user instructions
using perf. Run three interleaved same-version pairs with identical
artifacts and inputs. Store their shared identity in `aa.json` beside each
receipt and pass the pairs in execution order to `../target/counted receipt
--aa FIRST SECOND`, repeating the flag three times for each cell.

`../target/counted receipt RUN...` also reads the `ledger.py` helper and
`ab.sh` outputs with their own verified in-window ack count. It labels the
post-run journal snapshot separately from the measured window. The 3515
uprobe pass starts before the warmup ends. Use the fixed-cohort collector
for per-ack probe counts. Each result carries its cohort, counter scope,
unit and source. Preserve raw evidence when the receipt refuses an oracle
or a counter.

## 18. Keynote2 SDK and backend measurements

The keynote2 split is a diagnostic on a drained bazelbox-02. It uses the R1 matched
configuration from §16, including one Node process with 32 independently connected
SDK clients, the emitted `@hirsel/client` with MemoryStorage, and one Directory
Store on ext4. Build the Place and prepare the pinned keynote2 sources with
`HIRSEL_S4=/path/to/hirsel make keynote2-hirsel` from `store-bench/`.
Mount the build-time grant path `STORE_BENCH_DATA` on the same NVMe-backed ext4
filesystem when running. The split uses separate stores per cell and checks the
seed, the final balance oracle and exact totals after a crash reopen.

Use `tools/keynote2_drain.sh` to take the box lease and pass one or more commands
separated by `--`. It starts the executor again and verifies its registration
before releasing the lock. The commands below show the arguments after the drain
script, with a unique output directory for each invocation.

```sh
python3 tools/keynote2_split.py fair --inflight off --out "$OUT/fair-off"
python3 tools/keynote2_split.py null --inflight off --out "$OUT/null-off" --sdk-fixture "$OUT/null-reply.json"
python3 tools/keynote2_split.py backend --inflight 40 --clients 32 --processes 4 --out "$OUT/backend-p40"
taskset -c 12-19,36-43 node tools/keynote2_sdk_ceiling.mjs "$STORE_BENCH_BUILD/keynote2-sdk" \
    "$OUT/null-reply.json" 40 60 10 "$STORE_BENCH_BUILD/keynote2"
```

- **Fair.** The pinned runner, transfer distribution and connector are unchanged
  in the timed path. The diagnostics synchronize the start and run the balance
  oracle after all clients drain. Use `--inflight 40` for the p40 cell.
- **Null Place.** The same runner calls `null_transfer` on the same Place and
  transport. It keeps SDK dispatch, codecs, the socket and the Place's reply path.
  The entry performs zero Store operations.
- **SDK microbenchmark.** A socket created inside Node scripts Wire replies.
  It uses the real Place's captured null reply bytes and asserts the exact entry
  slot and decoded result. One Node process owns 32 SDK clients with one or 40
  calls outstanding per client. CPU includes the scripted peer and histogram
  work. The Place and the kernel socket are outside the timed path. The null
  and micro arms give separate, transport-inclusive and in-process ceilings for
  a compute call. Recovered transfers incur further queue and storage work.
- **Backend.** Shard the same upstream runner across independent Node processes.
  Each worker retains its own Client and WebSocket. A patch applied only to the
  backend connector assigns an independent SDK queue to each outstanding call
  so p40 can reach the wire. Add Node processes at fixed worker count to test
  client CPU headroom. Then add workers at fixed process count to test offered
  concurrency. Treat the highest repeatable plateau as a ceiling only when the
  sweep shows headroom or reaches a Place CPU bottleneck. `--prof /path/to/hirsel prof
  --debug /path/to/place.debug` captures a separate sample on the peak setting.
- **Backend with default queues.** Use `backend-fifo` with the same process
  and worker-count sweep to preserve the fair arm's default ordered queue in
  each Client. Each worker still owns an independent Client. Changing queue
  topology can change how the Place groups durable work. Use the default-queue
  sweep when comparing the fair arm with the backend under the same queue policy.

Each closed-loop row uses successful in-window completions. It merges the
original HDR histograms before extracting p50 and p99. CPU percentages use one
core as 100% and include all threads in each scope. Driver main-thread CPU is
also recorded per process. Acks per write divides in-window completions by the
whole-device `nvme0n1` completed-write delta. Background writes can still enter
this counter. The scripted peer and null Place have no durable-write ratio.
Report cross-round spread and label custom diagnostic durations separately from
published §16 peer runs.
