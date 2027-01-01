# Agent durability

For the [Restate W4 and S2 workload](restate/), run eight parallel child workflows with three durable steps each on Lash or Hirsel Store, then measure two hours at 70% of the highest passing ten-minute rate.

## Lash and Nanocode

The suite runs the pinned Nanocode W and W-compact workloads against two native Lash Store backends and two Nanocode gate-log backends. `pins.env` selects the revisions the next build uses. `pins.json` records those of the latest archived wave. [Reference specification](https://github.com/nanocodexyz/nanocode-durability-bench/blob/92bc5dd615314192ca86adcf1586bf8930e840e0/SPEC.md)

## Build

Source the Kiln fork environment and run `build-reference.sh "$PWD/ndb"` from the fork, using a fresh directory. Set `LASH_SRC` to a clone of `https://github.com/hirsel-lang/lash` and `HIRSEL` to the executable of a toolchain built at or after `HIRSEL_SHA`. Run `lash-driver/build.sh`. The build unpacks the pinned Lash commit into an isolated workspace, imports its vendored libraries and resolves a lock for Lash and the driver. The reference build applies `workload-f-build.patch` to restore the missing overflow helper in its Workload F module. Its W and W-compact Rust sources stay byte-identical to the pinned driver. The upstream patch fragment is licensed under Apache 2.0 (`LICENSE.reference`).

## Run

Stage this suite, the compiled binaries, and the reference driver's `arms.txt`, `run.sh`, `run.py`, `warm.txt` and `lib/logbytes.bt` on the same measurement box. The runtime binaries belong in `lash-driver/bin/lash-driver` and `reference/nanocode-driver/bin/nanocode-driver`. Use a device-backed filesystem. Run this command after the rollout completes on the selected box.

```sh
bash suite/window.sh state reference
```

The window takes the exclusive box lock, drains the executor, admits each cell below load1 1, and restarts the executor and checks its scheduler registration on exit. Exit 75 ends a window. Run the same command again on that box to continue from its receipts. The matrix rotates arm order in each of three repeats and retains the first run's store for independent cold-resume copies. Keep `state` with its stores until the matrix finishes. Each resume drops the page caches and rereads only the files listed by the corresponding driver's `warm.txt`.

Generate the board with `python3 scoreboard.py REFERENCE_CHECKOUT state/results.jsonl`. The pinned upstream scorer computes the parity tables and the four bars. Its `scripts/check_regressions.py` compares the same named arm across waves on matched silicon. Use a new state directory for each wave. The checked-in `results.jsonl` and `pins.json` record the latest archived full wave.

A local smoke runs five N=10 cells on the current host with one compaction after turn 5. It evicts only its own Store copies and warms the driver binary before each reopen.

```sh
python3 -m unittest -v test_diagnostics.py
python3 matrix.py /path/to/local-state REFERENCE_CHECKOUT --local-smoke --until "$(( $(date +%s) + 180 ))"
python3 scoreboard.py REFERENCE_CHECKOUT results.jsonl --smoke-results /path/to/local-state/results.jsonl --out /tmp/scoreboard.md
```

## Lash measurements

Both Lash arms use `lash.submit`, the same registered effect, tool and settle handlers, and `runner.run_due_triggers` to settle due work. The native driver verifies the terminal run, stored answer and compacted frame seed. It calls the mock in process with a real Anthropic request body. Each W-compact boundary calls `lash.command(Compact(None))`. The benchmark uses the pinned Lash revision's default compaction policy. It counts summary requests separately from the two model calls and one read per turn. The turn timer includes automatic summaries. Standalone compaction timing covers scheduled summaries. A request over 200,000 tokens returns Lash's typed `ContextExceeded` fault.

The 200, 1,200, 300 and 600 byte strings generated independently from the reference word list and wrapping recurrence were all present verbatim in the local smoke journal.

Lash holds one Store per session. The memory arm calls `store.memory`. The strict arm opens a Directory writer and waits for durable tickets. A local syscall trace verified `F_SETFL` with `O_DIRECT|O_DSYNC` on the direct writer. Linux can use other operations for manifests and directory metadata. The idle mode holds 1,000 independently opened sessions. The executable has an 8 GiB logical root allowance for all modes. The window sets a process-local 65,536 descriptor limit for every arm.

The pinned eBPF program counts requested bytes at `rw_verify_area`. Its `log_write_bytes` and `log_writes` still drive parity. Only separate Lash strict diagnostic twins (mode `completions`, new store per repeat, excluded from scoring) trace positive VFS scalar and vectored returns and successful io_uring read and write completions on regular files in the Store root. These counters include writes served through io-wq once per completion. The difference between requested and completed bytes can include repeated checks, short writes and failures. Both drivers expose native loop CPU time. The receipts also retain process-tree cell CPU and startup CPU for the formula in the specification.

The original resume cell keeps all three repeats. Fresh cold resume starts immediately after the strict arm's repeat-one run. Aged cold resume starts after the original repeats and at least 70 seconds after close. Each opens an independent copy of the same image. A fresh copy with a deadline already due at open records a DNF, including its measured age. The archived N=10 smoke uses per-file cache eviction and contributes no values to the historical comparison.

Strict run receipts record the image's Store format, checkpoint version and closed main-branch version, journal frontiers `first_live` and `prev_first`, and file counts and bytes by family. Resume receipts retain the source image information, age at each reopen, process-relative open/bind/ready/first-request timestamps and versions at reopen and after the first turn. The sampler pauses at Store-open return before binding and takes another sample at the first serialized model request. The scored interval removes the open-return pause. The driver scans the pre-submit snapshot after each timed turn. Deadline cohorts report pending count, due count at open, and the earliest and latest wall-clock deadline. The second reopen runs in the same process after closing the first.
