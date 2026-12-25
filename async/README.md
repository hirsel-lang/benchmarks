# Async runtime benchmarks (Hirsel vs Rust/Tokio)

Paired release-mode comparison of [Hirsel](https://github.com/hirsel-lang/hirsel)'s async runtime against [Rust/Tokio](https://github.com/tokio-rs/tokio) (`tokio 1.53.2`, direct `rustc`, no `cargo`) on identical CLI arguments, identical work counts, exact 64-bit checksum verification, and equal CPU pinning on the same host.

- **No duplicate Hirsel kernels**: [`pins.json`](pins.json) pins Hirsel's existing `async_stress` source at commit [`c11a9f0b2e08e9e4c1f1cb0750bb0495cee641e1`](https://github.com/hirsel-lang/hirsel/tree/c11a9f0b2e08e9e4c1f1cb0750bb0495cee641e1/tools/perf/portable/workloads/runtime/async_stress) with exact byte lengths and SHA-256 digests.
- **Rust/Tokio peer**: [`tokio/`](tokio/README.md) implements the exact same CLI and JSON contract using pinned `tokio 1.53.2` + `pin-project-lite 0.2.19` compiled directly via `rustc`.
- **Native portable perf compatibility**: [`workload.json`](workload.json) conforms to `hirsel.perf.workload/1` (`direct` and `qualified` tiers kept separate) alongside the standalone pure-Hirsel paired driver [`tool/main.hirsel`](tool/main.hirsel).

## Results on `13th Gen Intel(R) Core(TM) i9-13900` (`bazelbox-04`)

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

## Analysis of Largest Gaps (Hardware Counter Evidence)

Single-run `perf stat` diagnostics on the exact same `bazelbox-04` cores explain each gap:

| Row | Hirsel `instructions:u` | Tokio `instructions:u` | Hirsel `cycles:u` | Tokio `cycles:u` | Hirsel `page-faults` | Tokio `page-faults` |
|---|---:|---:|---:|---:|---:|---:|
| `fanin-clean` | **212.7M** | 327.7M | **89.2M** | 186.3M | 117 | 105 |
| `chained-local` | 53.6M | **18.2M** | 39.8M | **7.7M** | 1,882 | **125** |
| `fork-join` | 41.9M | **16.7M** | 36.0M | **7.2M** | 5,425 | **306** |
| `fanin-cancel` | 284.4M | **93.4M** | 117.3M | **60.6M** | 222 | **107** |
| `timer-ties` | 54.8M | **16.4M** | 66.6M | **9.0M** | 4,131 | **175** |
| `mixed-ring` | 105.4M | **36.7M** | 78.9M | **26.0M** | 632 | **178** |

1. **Largest gap — Stackful fiber allocation & page-fault kernel overhead (`fork-join` 11.51x, `timer-ties` 10.67x, `chained-local` 8.10x)**:
   - On `fork-join`, Hirsel executes only **2.5x** more user instructions (`41.9M` vs `16.7M`) and **5.0x** more user cycles (`36.0M` vs `7.2M`, ~8 ms of user CPU time), yet takes **29.2 ms** in-process. The remaining **~21 ms (~72% of runtime)** is kernel overhead from **5,425 page faults** (vs 306 in Tokio) and `mmap`/`mprotect` stack/guard-page churn across 1,023 simultaneously live stackful fibers (`16.21 MiB` RSS vs `3.23 MiB`).
   - `chained-local` (256 simultaneously nested fibers: `1,882` vs `125` page faults, `9.21` vs `2.69 MiB` RSS) and `timer-ties` (512 simultaneously parked waiters: `4,131` vs `175` page faults, `18.23` vs `2.98 MiB` RSS, IPC dropping to `0.82` from cold stack/TLB misses) show the exact same fiber-stack footprint bottleneck compared to Tokio's ~100-byte heap-allocated stackless futures.
2. **Hirsel's strongest win — Bounded MPSC channel throughput (`fanin-clean` 0.58x, 1.72x faster than Tokio)**:
   - With only 16 concurrent producers (`117` vs `105` page faults, `2.48` vs `2.74 MiB` RSS), fiber allocation is amortized across 262,144 messages. Hirsel's bounded channel executes **35% fewer user instructions** (`811` vs `1,250` inst/msg) and **52% fewer user cycles** than Tokio's `mpsc::channel`.
3. **Inversion under per-message handle cloning (`fanin-cancel` 2.88x vs `fanin-clean` 0.58x)**:
   - Despite delivering 4x fewer messages (`65,536` vs `262,144`), Hirsel's instruction count *increases* from `212.7M` (`811` inst/op) to `284.4M` (`4,330` inst/op), whereas Tokio drops linearly from `327.7M` to `93.4M` (`1,423` inst/op). In `fanin-cancel`, every message constructs an `AccountedToken` cloning `channel.sender(dropped)` on send and dropping it on consume, pointing directly at per-message `Sender` handle clone/drop cost (~3,500 inst/token) as a concrete optimization target.
4. **Cross-unit isolation overhead (`mixed-ring` 2.28x on 4 P-cores)**:
   - Hirsel runs 2.87x more user instructions (`105.4M` vs `36.7M`) with nearly identical OS context switches (`170` vs `151`) while maintaining memory-isolated `spawn_unit` heaps and `conn` transfers for each ring, every 4th link, and each CPU worker.

## Reproducible Commands

From `async/` on x86-64 Linux with `hirsel`, `rustc`, `make`, `taskset`, `/usr/bin/time`, `curl`, and `sha256sum`:

```sh
# 1. Build the pure-Hirsel paired driver
hirsel build --release tool --frozen --grant Exec=host -o target/async-bench-driver

# 2. Fetch, SHA-256 verify, and build the pinned Hirsel async_stress binary (commit c11a9f0b2e0)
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

Or run via Hirsel's native portable perf harness:

```sh
bash hirsel-perf/run --workload /absolute/path/to/hirsel-public-benchmarks/async --rows async
```

See [`METHOD.md`](METHOD.md) for full methodology and invalidation rules, and [`tokio/README.md`](tokio/README.md) for Tokio peer implementation details.
