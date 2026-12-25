# Tokio Async Stress Comparison Peer

Standalone external Rust/Tokio peer matching Hirsel's portable async stress contract at [`tools/perf/portable/workloads/runtime/async_stress`](https://github.com/hirsel-lang/hirsel/tree/c11a9f0b2e08e9e4c1f1cb0750bb0495cee641e1/tools/perf/portable/workloads/runtime/async_stress) (commit `c11a9f0b2e08e9e4c1f1cb0750bb0495cee641e1`).

This executable accepts the identical positional CLI and emits matching machine-readable JSON fields, exact work counts, exact deterministic checksums, and matching in-process timing boundaries (`/total_ns` around the rounds loop after runtime initialization).

## Pinned Toolchain & Dependencies

See [`pins.json`](pins.json) for machine-readable pins:

- `tokio` `1.53.2` (`ff0c4068a4ba5f3af0fe3c5657ba42879b6ea599`, matching the version cited in `async_stress/README.md`)
  - SHA-256 (`tokio-1.53.2.crate`): `e95f91fcc7a621e8b030f6aa23c71fe9838ae2fb4d8118b75602a328f5144044`
  - Enabled features: `rt`, `rt-multi-thread`, `sync`, `time`, `test-util`
- `pin-project-lite` `0.2.19` (the sole non-optional dependency of `tokio` for these features)
  - SHA-256 (`pin-project-lite-0.2.19.crate`): `f120c8d5021b34abd2f2ffd7ee96687cbcd6c54a3e68d86b6169f4a5cd480ffe`

## Reproducible Release Build (Direct `rustc`, No `cargo`)

```sh
make -C async/tokio build
```

`Makefile` fetches (or reuses a SHA-256-verified local crate cache copy of) the pinned `.crate` archives from `static.crates.io`, checks both SHA-256 digests, unpacks into `target/vendor/`, and invokes `rustc` directly:

1. `pin_project_lite` (`--edition=2018 --crate-type lib -C opt-level=3`)
2. `tokio` (`--edition=2021 --crate-type lib -C opt-level=3` with `--cfg 'feature="rt"' --cfg 'feature="rt-multi-thread"' --cfg 'feature="sync"' --cfg 'feature="time"' --cfg 'feature="test-util"'`)
3. `async_stress_tokio` (`--edition=2021 --crate-type bin -C opt-level=3 -C lto=thin -C codegen-units=1`)

Override the compiler path if needed via `RUSTC=/path/to/rustc make -C async/tokio build`.

## Supported & Unsupported Modes

| Mode | Tokio Runtime | Status | Notes |
|---|---|---|---|
| `chained local DEPTH ROUNDS` | `current_thread` | Supported | Exact `depth - 1` recursive `tokio::spawn` chain per round (no `Box::pin`) |
| `fanin clean PRODUCERS MSGS CAP ROUNDS` | `current_thread` | Supported | Bounded `mpsc::channel(cap)`, per-producer monotonic sequence check |
| `fanin cancel PRODUCERS MSGS CAP ROUNDS` | `current_thread` | Supported | Bounded `mpsc::channel(cap)` of `AccountedToken`, cancel odd producers while parked, verify exact `Drop` log |
| `fork-join DEPTH ROUNDS` | `current_thread` | Supported | Exact `2^depth - 2` recursive `tokio::spawn` binary tree per round |
| `mixed-ring RINGS RING_SIZE HOPS CPU_WORK ROUNDS` | `multi_thread` | Supported | `JoinSet` of `rings` concurrent rings of `ring_size` relay tasks over bounded `mpsc::channel(2)` + concurrent `cpu_compute` |
| `timer-ties WAITERS BUCKETS CANCEL_MOD ROUNDS` | `current_thread` + `enable_time` + `start_paused(true)` | Supported (see caveat) | Virtual paused clock, `buckets` distinct deadline buckets, mid-tie `abort()`, witness `Drop` accounting |
| `chained unit DEPTH ROUNDS` | — | Unsupported (`rc=2`) | Hirsel `task.spawn_unit` measures isolated-unit spawning; Tokio has no memory-isolated unit primitive |
| `slot-churn WIDTH TOTAL REINSERT_MOD ROUNDS` | — | Unsupported (`rc=2`) | Hirsel `TaskSet` tests non-aborting `remove(id) -> Task`, reinsertion, and ABA generational slot rejection; `tokio::task::JoinSet` does not provide this API |
| `smoke` / `heavy` | — | Unsupported (`rc=2`) | Composite 8-kernel modes invoke `chained unit` and `slot-churn` and fold them into one combined digest; run the 6 comparable single-kernel modes directly |

## Example Runs (Matching `workload.json` Parameters)

```sh
BIN=async/tokio/target/async_stress_tokio

taskset -c 0 "$BIN" chained local 256 32
taskset -c 0 "$BIN" fanin clean 16 1024 8 16
taskset -c 0 "$BIN" fanin cancel 16 512 4 16
taskset -c 0 "$BIN" timer-ties 512 8 3 8
taskset -c 0 "$BIN" fork-join 10 8
taskset -c 0-3 "$BIN" mixed-ring 4 16 128 32768 4
```

## Unavoidable Semantic Differences

1. **Per-task byte budgets:** Hirsel enforces explicit per-task byte budgets (`bytes N`) and checks `unused_bytes() == before` after every kernel. Tokio tasks allocate from the global process allocator with no per-task byte-budget accounting.
2. **Unit isolation in `mixed-ring`:** Hirsel runs each ring, every 4th relay node, and `cpu_compute` in isolated units (`task.spawn_unit`) over `conn` channels. Tokio runs all tasks on a shared-heap `multi_thread` work-stealing runtime (sized to `available_parallelism()`, respecting `taskset`). Ring links use bounded `mpsc::channel(2)`; the one-shot ring-wiring handshake uses idiomatic `oneshot::channel()` (capacity 1). `cpu_compute` (~30 µs at `cpu_work = 32768`) runs via `tokio::spawn` on the worker pool rather than spawning extra `spawn_blocking` OS threads.
3. **Quiescence barrier (`fanin cancel`, `timer-ties`):** Hirsel calls `clock.idle(mut hand)` to wait until all runnable tasks have parked. Tokio does not expose a general scheduler-idle hook, so each task wraps only its initial `send`/`sleep_until` in a one-shot `NotifyOnFirstPending` wrapper that increments an `AtomicUsize` on the first `Poll::Pending` (or early exit), while the parent yields via `tokio::task::yield_now().await` until all tasks have parked. After cancellation, surviving producers in `fanin cancel` run bare `tx.send(tok).await` without the wrapper.
4. **Cancellation mechanics:** Hirsel cancels via `task.cancel` and runs linear `resource type` destructors; Tokio cancels via `JoinHandle::abort()` + awaiting `JoinError::is_cancelled()`, which drops the suspended future (running `Drop` for `AccountedToken` and `TimerWitness`) before `await` returns.
5. **Virtual-clock tick granularity in `timer-ties`:** Hirsel's virtual clock has nanosecond resolution (`(rng % buckets + 1) * 100` ns) and explicit `clock.idle` + `clock.advance_to`. Tokio's hashed timing wheel has 1 ms resolution (sub-ms sleeps round up to 1 ms, collapsing 100–800 ns into a single tick). To preserve all `buckets` distinct tied-deadline buckets from the identical PRNG sequence without real-time waiting, the Tokio peer schedules `Duration::from_millis(rng % buckets + 1)` on `start_paused(true)`, asserts `tokio::time::Instant::now() == base` before and after cancellation, and relies on Tokio's paused-clock auto-advance to wake each bucket in order.
