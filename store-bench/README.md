# store-bench

Hirsel Store against peer embedded databases, under the rules in [METHOD.md](METHOD.md):
- the same durability, named per engine;
- counted syncs;
- one final-state oracle for every engine;
- disclosed configuration;
- published losses.

Two tiers are built:

- **Tier 1a (redb parity):** redb's own benchmark workload, run by Hirsel Store and by the peers
  in redb's harness (redb, LMDB, RocksDB, fjall, SQLite, and SQLite in WAL mode).
- **YCSB A–F (METHOD.md §12):** YCSB's core workloads with Zipfian 0.99 from one
  pre-generated trace. Every engine is checked against the model, with closed-loop throughput
  and open-loop latency. The engines are Hirsel Store, SQLite WAL, RocksDB, redb, LMDB and
  PostgreSQL 18.

## Layout

| path | what |
|---|---|
| `METHOD.md` | the measurement rules (FR1–FR14) and every way the Hirsel driver differs from redb's |
| `datasets/MANIFEST.json` | pinned commits for redb, the peer crates and the Hirsel toolchain, plus file sha256s |
| `engines/redb-compare/` | the peer driver: redb's `benchmark()` and adapters, plus JSON rows and the FP1 digest |
| `engines/model/` | the reference model, a `BTreeMap` driven by the same WyRand stream (the oracle) |
| `engines/hirsel/redb_parity/` | the Hirsel Store driver |
| `engines/hirsel/ycsb/` | the Hirsel Store YCSB driver (durable, or the disclosed nosync mode) |
| `engines/ycsb/` | the YCSB trace generator (a port of YCSB's CoreWorkload), the model, and the peer drivers |
| `engines/hirsel/verify_place/` | the place whose schema `hirsel store verify --release` checks the store against |
| `Makefile` | builds every binary into `$STORE_BENCH_BUILD` (default `/tmp/store-bench-build`) |
| `tools/run.py` | runs engines in pinned systemd scopes, in rotated order, and records host identity |
| `tools/iostat.py` | attaches bpftrace to one diagnostic cgroup and stops the tracer after the engine exits |
| `target/judge io-windows` | replays a saved sync and block trace against phase timestamps |
| `tools/evict.py` | per-file page-cache eviction (`fdatasync` + `POSIX_FADV_DONTNEED`), never `drop_caches` |
| `target/judge fingerprint` | the oracle: every row's count and FP1 against the model's, plus Hirsel's verify results |
| `target/judge redb` | writes `SUMMARY.md`: durable, read, size, loss, resource and sync tables, with non-durable rows kept apart |
| `target/latency` | open-loop schedules and HdrHistogram-style latency reports, shared by every latency tier (§7) |
| `tools/ycsb_run.py`, `target/judge ycsb` | `run.py --suite ycsb`, and its oracle check and SUMMARY.md |
| `tools/fdatasync_probe.c` | the host baseline (fio stand-in) |
| `results/linux-x86_64/{redb-1a,ycsb}/` | run outputs: `host.json`, `raw.jsonl`, `SUMMARY.md` (logs stay local) |

Build the judge once with `make -f tools/Makefile build latency financial` from the repository root before staging the host. Include `target/judge`, `target/latency` and the OLTP trace generator `target/financial` in the handoff. For BM25 and vector inputs, also stage `tools/Makefile` and `store-bench/datasets/MANIFEST.json`. The fetch target uses make, curl and GNU coreutils on the host. The `redb` command accepts relative directories below the working directory. With no arguments it reads the working directory. For YCSB, run `"$JUDGE" ycsb > SUMMARY.md` in the evidence directory with `JUDGE` set to the absolute path of the built binary.

Run `target/judge vector` from the vector run directory with the path to the built judge. It reads `host.json` and `raw.jsonl`, then writes the vector report to stdout.

Use `../target/judge store-edge SAMPLER_JSON FLIGHT_JSON` from the suite directory to check the cell and drain boundaries against independent diskstats. Paths must be relative to the working directory. A missing quiet interval, ambiguous write or background estimate of at least one percent refuses the result.

## Linux host boundaries

Stage the native tools at the same relative paths as the source tree. For Keynote2
also stage `store-bench/datasets/MANIFEST.json`. Build any required diagnostic
binaries with `make -f tools/Makefile counters counted r4`. Keep the supervisor,
its policy and cleanup tools together on the measurement host.

- `tools/evict.py` needs per-file `posix_fadvise(POSIX_FADV_DONTNEED)` and `mincore`
  to evict a file and verify its residency. Direct lacks both operations.
- The Store supervisors need spawned host PIDs for cgroup and PMU attribution
  and signal-safe cleanup to restore a leased executor. Direct exposes an opaque
  process handle and lacks that cleanup facility. The supervisors retain their
  Linux process controls and hand saved evidence to the native judge.

From a diagnostic log directory, run `"$JUDGE" io-windows events.txt stdout.jsonl`
to recalculate phase counts. The stamped output records `phase` and `mono_ns`
at each boundary. OLTP uses `"$JUDGE" io-oltp events.txt` with the three peer
intervals on stdin as JSON or empty stdin for in-trace Hirsel markers.

## Requirements

- Linux with cgroup v2 and `systemd-run --user`.
- Rust (stable) and a C compiler.
- The redb clone at the pinned commit, at the path in `datasets/MANIFEST.json` (`/tmp/ref-redb`).
- The Hirsel toolchain built from the pinned commit. The recipe is `hirsel.build` in the
  manifest.
- For diagnostic runs only: `bpftrace` runnable through `sudo -n`, and an ext4 data file system
  (Tier 1a); `strace` (YCSB).
- YCSB only:
  - the YCSB clone at the pinned commit (`/tmp/ref-ycsb`);
  - `numpy`;
  - the pinned `postgres:18` image's files, from `make postgres`. Only the build host needs
    Docker.
- Redis is not installed on turbo and is not run.

Data directories go under `$STORE_BENCH_DATA` (default `/workspace/tmp/store-bench-data`).
They must be on the drive being measured. Build products, data and traces never go in the
repo.

## Running

Run these commands from this directory. Build the judge at the repository root first. The staging targets use make, jq, readelf, unzip and GNU coreutils alongside the toolchains pinned in the manifest.

```sh
make all              # full-scale binaries
make peers SCALE=100 # a scaled smoke build (not publishable)

python3 tools/run.py                    # full-scale timed run: 3 rounds, all engines
python3 tools/run.py --diag --rounds 1  # sync and block counts, separate from timed runs
python3 tools/run.py --scale 100 --rounds 3 --idle 5 --digests   # smoke, with per-phase FP1

make ycsb                       # YCSB peers, model and Hirsel driver
python3 tools/run.py --suite ycsb                 # full-scale YCSB, every engine
python3 tools/run.py --suite ycsb --scale 100 --idle 5   # YCSB smoke
python3 tools/run.py --suite ycsb --scale 100 --diag     # YCSB sync counts (strace)

../target/judge fingerprint < results/.../raw.jsonl
../target/judge redb TIMED_DIR DIAG_DIR > TIMED_DIR/SUMMARY.md
```

`run.py` refuses a full-scale timed run while the 1-minute load average is above 8. A row
whose load exceeded 2 is marked noisy and cannot be published. METHOD.md §11 lists what a
publishable result needs.

## Portable run

`workload.json` runs the Tier 1a workload for Hirsel, redb, LMDB, SQLite and SQLite WAL through Hirsel's portable runner:

```sh
bash hirsel-perf/run --workload /ABSOLUTE/PATH/hirsel-benchmarks/store-bench
```

It uses a tenth of the full scale, one round and a noisy machine, so it tracks a gap between releases and is not publishable. At full scale the Hirsel driver was killed for memory during the bulk load under the suite's 2 GiB limit. Every engine must end with the same contents checksum. RocksDB and Fjall are left out because they run far longer than the other engines, which need about a minute each: RocksDB pops keys inside one transaction and steps over every earlier removal for each pop. `serial_ns` and `parallel_ns` time the random-read phase with one reader and with eight.

It needs the Rust release pinned in the manifest. Peer builds are kept in `~/.cache/hirsel-bench-peers/store-bench`.

## Offline R4 diagnostics

Build and stage `target/r4` with `make -f tools/Makefile r4` from the repository root.
Run `target/r4 plan-ladder --sustainable-rate 180000` for the scheduled rates.
Use `target/r4 plan-slice-1c --out RUN --overlay MODULE --stdb-bin DIR --sustainable-rate RATE`
for the full plan. Add `--format shell` to inspect the drain batches. The planner does
not acquire a lease or run the commands. The generated plan requires the staged
target directory on PATH for the offline step. Only after the lease is released
and the executor is active, run `r4 summarize raw/*/cell.json --out SUMMARY.md`
in the run directory. The report accepts cell files or directories under that
directory. An output directory receives `SUMMARY.md`.

## Diagnostic SDK staging

Use a fresh OUT for each build. From the suite directory, run

    make keynote2-arm DIRECT=/path/to/hirsel ARM=fair STORE=/path/to/store OUT=/path/to/arm
    make sdk-hirsel DIRECT=/path/to/hirsel PLACE_BIN=/path/to/arm/build/bin/hirsel-keynote2 \
        KERNEL_REPO=/path/to/reference KERNEL_REV=COMMIT OUT=/path/to/sdk
    make sdk-spacetimedb OUT=/path/to/peer-sdk

The send-once arm changes only the transfer registration. Set ARM=send-once
for that build. The two sdk targets stage and verify the corresponding driver
sources. Use native-hirsel or native-spacetimedb instead on a reference build
host to also compile the locked Rust driver and write build.json.
