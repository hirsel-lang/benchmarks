# Async runtime benchmarks (Hirsel vs Rust/Tokio)

Paired release-mode comparison of [Hirsel](https://github.com/hirsel-lang/hirsel)'s async runtime against [Rust/Tokio](https://github.com/tokio-rs/tokio) (`tokio 1.53.2`, direct `rustc`, no `cargo`) on identical CLI arguments, identical work counts, exact 64-bit checksum verification, and equal CPU pinning on the same host.

- **No duplicate Hirsel kernels**: [`pins.json`](pins.json) pins Hirsel's existing `async_stress` source at commit [`3ee359bca18610de052950159d6cc17b50f50893`](https://github.com/hirsel-lang/hirsel/tree/3ee359bca18610de052950159d6cc17b50f50893/tools/perf/portable/workloads/runtime/async_stress) with exact byte lengths and SHA-256 digests.
- **Rust/Tokio peer**: [`tokio/`](tokio/README.md) implements the exact same CLI and JSON contract using pinned `tokio 1.53.2` + `pin-project-lite 0.2.19` compiled directly via `rustc`.
- **Native portable perf compatibility**: [`workload.json`](workload.json) conforms to `hirsel.perf.workload/1` (`direct` and `qualified` tiers kept separate) alongside the standalone pure-Hirsel paired driver [`tool/main.hirsel`](tool/main.hirsel).

## Historical results on `13th Gen Intel(R) Core(TM) i9-13900` (`bazelbox-04`)

These measurements used the original kernel pin `c11a9f0b2e08e9e4c1f1cb0750bb0495cee641e1`. The current pin adopts the compiler’s inferred waits and explicit pattern matching. The workloads and expected answers are unchanged.

- **Host**: `bazelbox-04` — `13th Gen Intel(R) Core(TM) i9-13900`, `Linux 7.0.0-22-generic x86_64`, governor `powersave`, turbo `on`, allowed CPUs `0-3,8-11,16-31` (P-cores `0-15`).
- **Equal CPU pinning**:
  - All single-core local rows (`chained-local`, `fanin-clean`, `fork-join`, `fanin-cancel`, `timer-ties`): single physical P-core `taskset -c 2` for both engines (`current_thread` in Tokio).
  - `mixed-ring`: four distinct physical P-cores `taskset -c 0,2,8,10` (no hyperthread siblings) for both engines (`multi_thread` sized to affinity = 4 workers in Tokio; Hirsel runtime sized to affinity = 4 workers).
- **Sampling**: `1` excluded warmup + `7` measured paired samples per row, rotating execution order (`hirsel-then-peer` / `peer-then-hirsel`) on every round.
- **Toolchains & flags**:
  - **Hirsel**: `hirsel 0.0.0-dev (918ce30f58)`, compiler `314845d0b82f0a520d858d0ea883e7fcc9e2f86d2a120c12fdeec1c8234aec07`, `--release --grant Tasks --grant Clock --grant Stdout` (binary `1,830,680 B`, `sha256:b3926f60159288e5feaf66acfe6ec52bdef78d422fae349e4049efd1954e6f6a`).
  - **Rust/Tokio**: `rustc 1.98.1 (48a229cea 2026-09-01)` + `tokio 1.53.2` + `pin-project-lite 0.2.19`, `rustc --edition=2021 -C opt-level=3 -C lto=thin -C codegen-units=1` (deps: `-C opt-level=3`; binary `3,071,816 B`, `sha256:9614cf7ca4a8b7e7e57a0468622add98f558586e68a72af0da3fa0d6e2a372b2`).
- **Raw artifacts**: [`results/i9-13900/paired.json`](results/i9-13900/paired.json) (every warmup + measured pair, exact 64-bit checksums, wall/in-process/startup-teardown/RSS) and [`results/i9-13900/report.md`](results/i9-13900/report.md).

### Direct Matched Rankings (Single P-Core `taskset -c 2`)

Lower is better. Ratio `H/T < 1.00x` means Hirsel is faster; `> 1.00x` means Tokio is faster.

| Row | Ops | Hirsel in-proc (ms) | Tokio in-proc (ms) | Ratio (H/T) | Hirsel ns/op | Tokio ns/op | Hirsel wall / startup (ms) | Tokio wall / startup (ms) | Hirsel RSS (MiB) | Tokio RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `fanin-clean` | 262,144 | **31.472** | 54.206 | **0.58x** | **120.1** | 206.8 | 32.97 / 1.50 | 55.80 / 1.77 | **2.48** | 2.74 |
| `chained-local` | 8,192 | 13.818 | **1.706** | 8.10x | 1,686.7 | **208.3** | 15.48 / 1.67 | 2.95 / 1.25 | 9.21 | **2.69** |
| `fork-join` | 8,184 | 29.185 | **2.536** | 11.51x | 3,566.1 | **309.8** | 32.02 / 2.94 | 4.30 / 1.74 | 16.21 | **3.23** |

### Qualified Comparisons (Excluded from Direct Rankings)

All three rows passed identical work-count and 64-bit checksum parity checks, but involve structural/semantic differences documented below and are kept out of direct rankings:

| Row | CPUs | Ops | Hirsel in-proc (ms) | Tokio in-proc (ms) | Ratio (H/T) | Hirsel ns/op | Tokio ns/op | Hirsel wall / startup (ms) | Tokio wall / startup (ms) | Hirsel RSS (MiB) | Tokio RSS (MiB) | Qualification |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `fanin-cancel` | `2` | 65,664 | 50.663 | 17.614 | 2.88x | 771.5 | 268.2 | 52.73 / 1.84 | 19.47 / 1.83 | 2.98 | 2.71 | Native `clock.idle` quiescence + linear resource drop vs `NotifyOnFirstPending` + `yield_now()` + `abort()` |
| `timer-ties` | `2` | 4,096 | 22.655 | 2.122 | 10.67x | 5,531.1 | 518.2 | 24.99 / 2.40 | 3.45 / 1.35 | 18.23 | 2.98 | Nanosecond virtual clock (`100-800 ns`) + `clock.idle`/`advance_to` vs 1 ms paused wheel (`1-8 ms`) auto-advance |
| `mixed-ring` | `0,2,8,10` | 32,768 | 8.642 | 3.787 | 2.28x | 263.7 | 115.6 | 10.13 / 1.65 | 5.41 / 1.65 | 4.23 | 3.47 | Memory-isolated Hirsel `spawn_unit` + `conn` boundaries vs shared-heap Tokio `multi_thread` + `mpsc`/`oneshot` |

### Excluded Due to Semantic Mismatch (No Simulated Substitutes)

- `chained-unit`: Hirsel `task.spawn_unit` creates a memory-isolated unit heap and capability boundary per hop; Tokio has no equivalent primitive.
- `slot-churn`: Hirsel `TaskSet` provides non-aborting `remove(id) -> Option[Task[T]]`, reinsertion, and generational ABA stale-ID rejection; `tokio::task::JoinSet` has no non-aborting handle extraction API.
- `smoke` / `heavy`: Composite 8-kernel digests include `chained-unit` and `slot-churn`.

## Analysis of Largest Gaps (Observed Counters & Hypotheses)

Single-run whole-process `perf stat` diagnostics on the exact same `bazelbox-04` cores provide user-space instruction/cycle counts (`instructions:u`, `cycles:u`) and total `page-faults` alongside the paired medians above. Because `instructions:u` and `cycles:u` exclude kernel execution, CPU frequency was not fixed (`powersave` with turbo `on`), and `page-faults` counts all process faults without identifying their source, the measurements below establish correlations only; causal attributions are labeled explicitly as hypotheses.

| Row | Hirsel `instructions:u` | Tokio `instructions:u` | Hirsel `cycles:u` | Tokio `cycles:u` | Hirsel `page-faults` | Tokio `page-faults` |
|---|---:|---:|---:|---:|---:|---:|
| `fanin-clean` | **212.7M** | 327.7M | **89.2M** | 186.3M | 117 | 105 |
| `chained-local` | 53.6M | **18.2M** | 39.8M | **7.7M** | 1,882 | **125** |
| `fork-join` | 41.9M | **16.7M** | 36.0M | **7.2M** | 5,425 | **306** |
| `fanin-cancel` | 284.4M | **93.4M** | 117.3M | **60.6M** | 222 | **107** |
| `timer-ties` | 54.8M | **16.4M** | 66.6M | **9.0M** | 4,131 | **175** |
| `mixed-ring` | 105.4M | **36.7M** | 78.9M | **26.0M** | 632 | **178** |

1. **Largest gaps — `fork-join` (`11.51x`), `timer-ties` (`10.67x`), and `chained-local` (`8.10x`)**:
   - **Observed**:
     - `fork-join` (`fork-join 10 8`, `1,023` binary-tree nodes per round / `8,184` total ops): Hirsel runs in `29.185 ms` vs `2.536 ms` (`11.51x`) with `2.51x` more `instructions:u` (`41.9M` vs `16.7M`), `5.00x` more `cycles:u` (`36.0M` vs `7.2M`), `5,425` vs `306` `page-faults`, and `16.21` vs `3.23 MiB` peak RSS. Note that `1,023` is the total tree node count per round, not a measured simultaneous live-fiber peak.
     - `chained-local` (`chained local 256 32`, 256-deep nested spawn-join chain per round / `8,192` total ops): `13.818 ms` vs `1.706 ms` (`8.10x`), `53.6M` vs `18.2M` `instructions:u` (`2.95x`), `39.8M` vs `7.7M` `cycles:u` (`5.17x`), `1,882` vs `125` `page-faults`, and `9.21` vs `2.69 MiB` peak RSS.
     - `timer-ties` (`timer-ties 512 8 3 8`, 512 waiters per round / `4,096` total ops; qualified comparison): `22.655 ms` vs `2.122 ms` (`10.67x`), `54.8M` vs `16.4M` `instructions:u` (`3.34x`), `66.6M` vs `9.0M` `cycles:u` (`7.40x`; user IPC `0.82` vs `1.82`), `4,131` vs `175` `page-faults`, and `18.23` vs `2.98 MiB` peak RSS.
     - On all three rows, the in-process time ratio (`8.10x`–`11.51x`) exceeds both the `instructions:u` ratio (`2.51x`–`3.34x`) and the `cycles:u` ratio (`5.00x`–`7.40x`), and coincides with much higher `page-faults` and peak RSS. User-only cycles cannot apportion an exact kernel vs user time share.
   - **Hypotheses**:
     - Per-task stack/arena allocation, virtual-memory syscalls (`mmap`/`mprotect`), and minor page faults in Hirsel's runtime may account for a substantial portion of the excess time, `page-faults`, and RSS relative to Tokio's small heap-allocated state-machine futures.
     - Lower user IPC on `timer-ties` (`0.82` vs `1.82`) could reflect cache or TLB misses over a larger footprint, branch mispredictions, or timer/scheduler data-structure stalls; IPC alone does not identify the stall source.
   - **How to test**: Collect `perf stat` with separated user/kernel events (`cycles:u`, `cycles:k`, `instructions:u`, `instructions:k`, `dTLB-load-misses`, `LLC-load-misses`, `branch-misses`, and `cpu-clock`/`task-clock`) at fixed frequency (or with `APERF`/`MPERF`), plus `strace -c` and `perf record -e page-faults,cycles:k,cycles:u` with call stacks to attribute kernel time, syscalls, and fault origins.
2. **Hirsel's strongest win — `fanin-clean` (`0.58x`, Hirsel `1.72x` faster than Tokio)**:
   - **Observed**: On `fanin clean 16 1024 8 16` (`262,144` ops, 16 producers per round), Hirsel completes in `31.472 ms` vs `54.206 ms` (`120.1` vs `206.8 ns/op`), with `35%` fewer `instructions:u` (`212.7M` vs `327.7M`, `~811` vs `~1,250` user inst/op), `52%` fewer `cycles:u` (`89.2M` vs `186.3M`), and comparable `page-faults` (`117` vs `105`) and peak RSS (`2.48` vs `2.74 MiB`).
   - **Hypothesis**: With 16 producers amortized over `262,144` messages, steady-state bounded-channel send/recv and single-core wakeups dominate over task allocation, and Hirsel's channel fast path executes fewer user instructions per message than Tokio's `mpsc::channel`.
   - **How to test**: Profile `fanin-clean` with `perf record -e instructions:u,cycles:u` and symbol-level breakdown on both binaries to confirm send/recv and local scheduling dominate.
3. **Inversion on `fanin-cancel` (`2.88x`, qualified comparison) relative to `fanin-clean` (`0.58x`)**:
   - **Observed**: On `fanin cancel 16 512 4 16` (`65,664` ops = `65,536` delivered + `128` cancelled across 16 rounds), Hirsel runs in `50.663 ms` vs `17.614 ms` (`2.88x`), executing `284.4M` vs `93.4M` `instructions:u` (`~4,330` vs `~1,420` user inst/op) and `117.3M` vs `60.6M` `cycles:u`, with `222` vs `107` `page-faults` and `2.98` vs `2.71 MiB` peak RSS. Across the two workloads, Hirsel's total `instructions:u` rises (`212.7M` to `284.4M`) despite `4x` fewer ops, whereas Tokio's falls (`327.7M` to `93.4M`).
   - **Hypotheses**: Because `fanin-cancel` differs from `fanin-clean` in multiple respects — per-message `AccountedToken` cloning `channel.sender(dropped)` on send and dropping it on consume, smaller channel capacity (`4` vs `8`), `clock.idle` quiescence, and cancellation/drop accounting — comparing aggregate counters across the two workloads cannot isolate an instruction cost for any single operation. Candidate contributors include per-message `Sender` clone/drop overhead, increased backpressure/parking at capacity `4`, and cancellation/quiescence bookkeeping.
   - **How to test**: Capture symbol-level `perf record -e instructions:u,cycles:u` flamegraphs on `fanin-cancel`, and run controlled single-variable ablations (e.g., `fanin clean` at capacity `4` vs `8`, and `AccountedToken` with vs without handle cloning).
4. **Cross-unit isolation comparison — `mixed-ring` (`2.28x` on 4 P-cores, qualified comparison)**:
   - **Observed**: On `mixed-ring 4 16 128 32768 4` pinned to CPUs `0,2,8,10` (`32,768` ops), Hirsel runs in `8.642 ms` vs `3.787 ms` (`2.28x`), executing `2.87x` more `instructions:u` (`105.4M` vs `36.7M`), `3.03x` more `cycles:u` (`78.9M` vs `26.0M`), `632` vs `178` `page-faults`, `4.23` vs `3.47 MiB` peak RSS, and `170` vs `151` OS context switches.
   - **Hypotheses**: The extra user instructions, cycles, and page faults are consistent with Hirsel's memory-isolated `spawn_unit` heaps and `conn` boundaries (used for each ring, every 4th link, and each CPU worker) relative to Tokio's shared-heap `multi_thread` pool over `mpsc`/`oneshot`, though multi-worker scheduling or synchronization overhead may also contribute.
   - **How to test**: Capture `perf record` call stacks on `mixed-ring` to separate unit-spawn / `conn` transport from ring-relay and CPU work, and compare against a local-task ring variant on the same 4 P-cores.

## Reproducible Commands

From `async/` on x86-64 Linux with `hirsel`, `rustc`, `make`, `taskset`, `/usr/bin/time`, `curl`, and `sha256sum`:

```sh
# 1. Build the pure-Hirsel paired driver
hirsel build --release tool --frozen --grant Exec=host -o target/async-bench-driver

# 2. Fetch, SHA-256 verify, and build the pinned Hirsel async_stress binary (commit 3ee359bca18)
./target/async-bench-driver build --hirsel "$(command -v hirsel)"

# 3. Build the pinned Rust/Tokio peer directly with rustc (no cargo)
make -C tokio build

# 4. Run driver self-test (proves different work and non-zero exits are rejected & never ranked)
./target/async-bench-driver self-test --hirsel-bin target/hirsel_async_stress --cpu 2

# 5. Run the paired benchmark (1 warmup + 7 rotating pairs; replace CPUs with your host's P-cores)
./target/async-bench-driver measure \
  --hirsel-bin target/hirsel_async_stress \
  --peer-bin tokio/target/async_stress_tokio \
  --peer-name tokio \
  --cpu 2 \
  --mixed-cpu 0,2,8,10 \
  --warmup 1 \
  --samples 7 \
  --hirsel-version "$(hirsel --version | tr '\n' ';' | sed 's/;*$//; s/;/; /g')" \
  --peer-version "$(rustc --version) + tokio 1.53.2 + pin-project-lite 0.2.19" \
  --peer-flags "rustc --edition=2021 -C opt-level=3 -C lto=thin -C codegen-units=1 (deps: -C opt-level=3)" \
  --out target/paired.json \
  --report target/report.md
```

The portable runner requires Linux `perf`. Its working files stay in the setup directory. It pins every case, including `mixed-ring`, to the same single core for both engines. For a four-core ring, use the standalone command above.

```sh
bash hirsel-perf/run --workload /absolute/path/to/hirsel-public-benchmarks/async --rows async
```

See [`METHOD.md`](METHOD.md) for full methodology and invalidation rules, and [`tokio/README.md`](tokio/README.md) for Tokio peer implementation details.
