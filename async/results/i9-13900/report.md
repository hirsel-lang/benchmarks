# Paired Async Benchmark Results (Hirsel vs tokio)

- **Host**: `bazelbox-04` — `13th Gen Intel(R) Core(TM) i9-13900` (`Linux 7.0.0-22-generic x86_64`, 24 CPUs)
- **Pinning**: local rows on single P-core `taskset -c 2`; `mixed-ring` on matched physical P-cores `taskset -c 0,2,8,10` (governor `powersave`, turbo `on`)
- **Sampling**: 1 excluded warmup + 7 measured paired samples per row, rotating execution order (`hirsel-then-peer` / `peer-then-hirsel`)
- **Hirsel**: `hirsel 0.0.0-dev (918ce30f58); compiler 314845d0b82f0a520d858d0ea883e7fcc9e2f86d2a120c12fdeec1c8234aec07; docs https://hirsel.ai` (`--release --grant Tasks --grant Clock --grant Stdout`), binary 1830680 B (`sha256:b3926f60159288e5feaf66acfe6ec52bdef78d422fae349e4049efd1954e6f6a`)
- **tokio**: `rustc 1.98.1 (48a229cea 2026-09-01) + tokio 1.53.2 + pin-project-lite 0.2.19` (`rustc --edition=2021 -C opt-level=3 -C lto=thin -C codegen-units=1 (deps: -C opt-level=3)`), binary 3071816 B (`sha256:9614cf7ca4a8b7e7e57a0468622add98f558586e68a72af0da3fa0d6e2a372b2`)

## Direct Matched Rankings

| Row | CPUs | Ops | Hirsel in-proc (ms) | tokio in-proc (ms) | Ratio (H/P) | Hirsel ns/op | tokio ns/op | Hirsel wall / startup (ms) | tokio wall / startup (ms) | Hirsel RSS (MiB) | tokio RSS (MiB) | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `chained-local` | `2` | 8192 | 13.818 | 1.706 | 8.10x | 1686.7 | 208.3 | 15.48 / 1.67 | 2.95 / 1.25 | 9.21 | 2.69 | OK |
| `fanin-clean` | `2` | 262144 | 31.472 | 54.206 | 0.58x | 120.1 | 206.8 | 32.97 / 1.50 | 55.80 / 1.77 | 2.48 | 2.74 | OK |
| `fork-join` | `2` | 8184 | 29.185 | 2.536 | 11.51x | 3566.1 | 309.8 | 32.02 / 2.94 | 4.30 / 1.74 | 16.21 | 3.23 | OK |

## Qualified Comparisons (Excluded from Direct Rankings)

| Row | CPUs | Ops | Hirsel in-proc (ms) | tokio in-proc (ms) | Ratio (H/P) | Hirsel ns/op | tokio ns/op | Hirsel wall / startup (ms) | tokio wall / startup (ms) | Hirsel RSS (MiB) | tokio RSS (MiB) | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `fanin-cancel` | `2` | 65664 | 50.663 | 17.614 | 2.88x | 771.5 | 268.2 | 52.73 / 1.84 | 19.47 / 1.83 | 2.98 | 2.71 | QUALIFIED |
| `timer-ties` | `2` | 4096 | 22.655 | 2.122 | 10.67x | 5531.1 | 518.2 | 24.99 / 2.40 | 3.45 / 1.35 | 18.23 | 2.98 | QUALIFIED |
| `mixed-ring` | `0,2,8,10` | 32768 | 8.642 | 3.787 | 2.28x | 263.7 | 115.6 | 10.13 / 1.65 | 5.41 / 1.65 | 4.23 | 3.47 | QUALIFIED |

### Qualifications

- **`fanin-cancel`**: Different quiescence mechanisms: Hirsel uses native clock.idle(hand) + task.cancel + linear resource drop; Tokio emulates quiescence via NotifyOnFirstPending + yield_now() + JoinHandle::abort().
- **`timer-ties`**: Different virtual clock granularity and quiescence: Hirsel uses nanosecond virtual clock (100-800 ns) with clock.idle/advance_to; Tokio uses 1 ms hashed wheel (1-8 ms) with start_paused(true) auto-advance + NotifyOnFirstPending.
- **`mixed-ring`**: Different isolation models on equal physical P-cores: Hirsel spawns memory-isolated units (spawn_unit) for rings, every 4th link, and CPU workers over conn; Tokio runs shared-heap tasks on multi_thread over mpsc/oneshot.
