# Hirsel UI benchmarks

[Hirsel UI](https://github.com/hirsel-lang/ui/tree/5c5a8f32c36f0bd12c2f29c4ffc9e94ba28ed320) runs six list and editor workloads alongside Rune and nine offscreen dashboard workloads alongside GPUI. Each pair uses the same fonts, CPU affinity and logical dimensions. [Method and reproduction](METHOD.md) · [Source pins](pins.json) · [Raw results](results/i9-13900/)

## 26 December 2026 · Core i9-13900

Hirsel UI `5c5a8f3` built in release mode with [Hirsel `c3eaffa50d`](https://github.com/hirsel-lang/hirsel/tree/c3eaffa50dc05c05bb378b48f816ccb3bc76973f). Both sides ran on Linux 7.0.0-22, pinned to CPUs 2, 4, 6 and 8 on four physical performance cores. This was a shared machine with turbo enabled and the powersave governor. [All 51 CPU workloads passed](results/i9-13900/check.txt).

Times are **milliseconds per operation**, lower is better. Each cell is the median of three interleaved round medians. A ratio below 1 means Hirsel spent less time. [Native pair output](results/i9-13900/pair.txt) gives the ranges and reasons for withheld ratios.

### CPU through draw list · Rune `1d6ebfb3`

| Workload | Hirsel | Rune | Hirsel / Rune |
|---|---:|---:|---:|
| `dynamic_list_churn_virt` | 0.121 | 0.599 | 0.201 |
| `editor_typing` | 0.650 | 0.149 | 4.369 |
| `rebuild_50k_eager` | 672.837 | 91.136 | 7.383 |
| `rebuild_50k_virt` | 0.528 | 0.950 | 0.556 |
| `resize_10k_eager` | 34.306 | 2.628 | 13.053 |
| `resize_10k_virt` | 0.180 | 0.332 | 0.543 |

Hirsel spent less CPU time on virtual churn and resize. Rune spent less on typing and the two eager lists. The virtual rebuild varied widely, with Rune spanning 0.691–1.380 ms and Hirsel spanning 0.405–0.531 ms. Treat that ratio as descriptive.

### CPU through offscreen submission · GPUI `2bb35aa7`

| Dashboard action | Rows | Hirsel | GPUI | Hirsel / GPUI | Hirsel GPU | GPUI GPU |
|---|---:|---:|---:|---:|---:|---:|
| hover | 30 | 0.182 | 0.582 | — | 7.343 | 0.627 |
| hover | 300 | 0.223 | 4.147 | 0.054 | 7.134 | 1.294 |
| hover | 3000 | 2.164 | 54.921 | 0.039 | 7.152 | 1.373 |
| refresh | 30 | 0.764 | 0.584 | — | 7.343 | 0.627 |
| refresh | 300 | 6.671 | 3.679 | 1.813 | 7.148 | 1.281 |
| refresh | 3000 | 108.679 | 53.815 | 2.019 | 16.750 | 1.365 |
| scroll | 30 | 0.217 | 0.594 | — | 7.381 | 0.627 |
| scroll | 300 | 0.385 | 4.327 | 0.089 | 7.190 | 1.354 |
| scroll | 3000 | 3.762 | 52.661 | 0.071 | 7.187 | 1.300 |

The last two columns show the median of each round’s GPU p50 values on Intel RPL-S graphics with Mesa 26.2.4. GPUI includes warmup and calibration in its GPU report. GPU execution overlaps CPU work. Hirsel records GPU samples separately and pauses its timer while waiting for a free frame. GPUI includes backpressure in its step. At 30 rows, GPUI's GPU time was comparable to the step, so the table shows **no ratio**. At the larger sizes, CPU submission timings can differ substantially from what the GPU can sustain. At 300 rows, Hirsel submitted a hover in 0.223 ms but waited before every measured frame. Its GPU took 7.134 ms against GPUI’s 1.294 ms. No window is presented.

### Chat · Hirsel only

[Three runs](results/i9-13900/chat.txt) on CPU 10, with the accessibility tree enabled for frames. The chat executable was built with the same kit and UI revision. No built GPUIX checkout was available for a fresh comparison.

| Turns | Cold mount | Idle p50 | Alternating wheel p50 | Wheel down p50 / p95 |
|---:|---:|---:|---:|---:|
| 1,000 | 3.745 | 0.036 | 0.079 | 0.164 / 0.440 |
| 10,000 | 16.380 | 0.036 | 0.066 | 0.169 / 0.440 |

### Run locally

From this directory on Linux with Hirsel, Make, jq, Git and taskset, select CPUs available on your machine.

```sh
make check CPU=2
make measure CPU=2 GPU=0
make measure-peers CPU=2,4,6,8 GPU=0
make pair
```

The last two commands run the Rune comparison with Cargo or the pinned binaries. See [METHOD.md](METHOD.md) for GPUI, chat, or replaying all 15 recorded cases without a GPU or Rust toolchain.
