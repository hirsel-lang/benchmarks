# Method

## Scope & pinned sources

This suite compares Hirsel's async runtime directly against Rust/Tokio (`current_thread` runtime) on the exact same single P-core, using identical CLI arguments, identical work sizes, and identical JSON verification contracts.

- **Hirsel benchmark source (no duplicate kernels)**: pinned in [`pins.json`](pins.json) to `hirsel-lang/hirsel` commit `3ee359bca18610de052950159d6cc17b50f50893` (`tools/perf/portable/workloads/runtime/async_stress/{main.hirsel,hirsel.hdata}`), verified by exact byte length and SHA-256 before building.
- **Rust/Tokio peer**: lives in `tokio/`, implementing the exact same CLI modes, parameters, verification invariants, and JSON schema on Tokio's `current_thread` runtime.
- **Public precedents**: grounded in pinned revisions of Tokio (`tokio-1.53.2`, `ff0c4068a4ba5f3af0fe3c5657ba42879b6ea599`), Go (`go1.27.5`, `f5502b774a978526436e7e00b1ddcdd37467d183`), and CAF benchmarks (`bf9621e4e6da368a65019eaeeb1634cc61bd9af9`).

## Execution & isolation rules

1. **Same host, same single P-core**: every process invocation is pinned with `taskset -c <CPU>` to one verified performance core (no cross-host or P-core-vs-E-core mixing).
2. **Release builds with documented flags**: both binaries are compiled in release mode, and their exact compiler versions, build flags, byte sizes, and SHA-256 digests are recorded in the raw paired JSON output.
3. **Warmups & rotating paired order**: every row runs at least 1 excluded warmup round followed by at least 5 measured paired samples (default: `1` warmup + `7` measured). Execution order alternates on every round (`hirsel-then-peer` on even rounds, `peer-then-hirsel` on odd rounds) to eliminate thermal/frequency drift bias.
4. **Separated timings & memory**:
   - `in_process_ns`: internal monotonic clock around the benchmark loop (`total_ns` in stdout JSON), aligned across both implementations.
   - `wall_ns`: external monotonic clock around the entire child process invocation.
   - `startup_teardown_ns`: `wall_ns - in_process_ns`, isolating runtime/process startup and teardown from in-process scheduling work.
   - `peak_rss_bytes`: peak resident set size captured by `/usr/bin/time -f %M` (`KiB * 1024`).
5. **Strict verification & invalidation (never rank invalid runs)**:
   - Exit status must be `0`, `stderr` must be empty, temporary RSS files must be cleanly removed (`stat` absent after unlink), and `stdout` must be a single valid JSON object.
   - Every expected count (`ops`, `delivered`, `cancelled`, `woken`, `nodes_per_round`, `cpu_checksum`) and `checksum` is verified against the row contract **and** compared across Hirsel and Tokio on every round.
   - Any failure, mismatch, non-zero exit, or missing cleanup marks the row `INVALID`, excludes it from rankings (`ranked: false`), preserves the failure reason in the raw JSON, and exits non-zero.
6. **Portable perf compatibility**: [`workload.json`](workload.json) conforms to `hirsel.perf.workload/1` so the exact same paired rows can also be executed through Hirsel's native portable perf harness (`hirsel-perf/run --workload /path/to/async --rows async`).

### Portable measurements

Configuration epoch 2 records `instructions:u` and `cycles:u` across each child process and divides by the verified operation count. Both engines use the runner’s first eligible CPU. The standalone driver can instead give `mixed-ring` its own shared CPU list with `--mixed-cpu`.

Compare `in_process_ns` or `ns_per_op` for the kernel itself. The portable `wall_with_perf_ns` also includes the counter process, while the standalone `wall_ns` measures a separate run without counters. Keep those timings separate.

## Semantic parity, tiers & exclusions from rankings

- **Tier 1 — Direct Matched Rankings** (`tier: "direct"`, `ranked: true`, single physical P-core):
  - `chained-local` (`chained local 256 32`): nested spawn-join chains.
  - `fanin-clean` (`fanin clean 16 1024 8 16`): bounded MPSC backpressure, per-producer sequence verification, full drain.
  - `fork-join` (`fork-join 10 8`): binary recursive task tree (`2^10 - 1 = 1023` nodes per round).
- **Tier 2 — Qualified Comparisons** (`tier: "qualified"`, `ranked: false`, verified to the exact same count/checksum/cleanup rules but separated from direct rankings):
  - `fanin-cancel` (`fanin cancel 16 512 4 16`, single P-core): Hirsel uses native `clock.idle(mut hand)` quiescence + `task.cancel` + linear `resource type` drop; Tokio emulates quiescence with a one-shot `NotifyOnFirstPending` wrapper + `yield_now()` loop + `JoinHandle::abort()`.
  - `timer-ties` (`timer-ties 512 8 3 8`, single P-core): Hirsel uses a nanosecond virtual clock (`100–800 ns`) + explicit `clock.idle`/`clock.advance_to`; Tokio uses a 1 ms hashed timing wheel (`1–8 ms`) with `start_paused(true)` auto-advance + `NotifyOnFirstPending`.
  - `mixed-ring` (`mixed-ring 4 16 128 32768 4`, one shared physical core in portable runs or the same four physical cores in the standalone example): Hirsel spawns memory-isolated units (`task.spawn_unit`) for each ring, every 4th link, and each CPU worker over `conn`; Tokio runs all tasks on a shared-heap `multi_thread` work-stealing pool over bounded `mpsc` + `oneshot`.
- **Tier 3 — Excluded due to semantic mismatch** (no simulated substitutes):
  - `chained-unit`: Hirsel `spawn_unit` allocates an isolated per-unit heap and capability boundary per hop; Tokio has no equivalent isolated-heap unit primitive.
  - `slot-churn`: Hirsel `TaskSet` supports non-aborting `task.remove(set, id) -> Option[Task[T]]` followed by re-insertion and generational ABA stale-ID rejection; `tokio::task::JoinSet` has no non-aborting handle extraction API.
  - `smoke` / `heavy`: composite 8-kernel digests include `chained-unit` and `slot-churn`.

## Lossless 64-bit checksum preservation

`mixed-ring` emits `checksum = 15243335070182170840` (`> 2^63 - 1` and `> 2^53`). Both `async_stress` binaries and `tool/main.hirsel` parse, compare, and serialize all checksums as exact unsigned 64-bit integers (`u64`), and `paired.json` additionally records `expected_checksum_str` and `checksum_str` so float-based JSON consumers cannot silently truncate them.
