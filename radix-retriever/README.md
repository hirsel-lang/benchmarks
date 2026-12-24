# Radix retriever

A native [Hirsel](https://github.com/hirsel-lang/hirsel) port of the one-million-pixel LSD radix
restore benchmark from
[kujolang/kujo (`benchmarks/radix-cat/retriever/four`)](https://github.com/kujolang/kujo/tree/976109f8af9473fe140744d2eeb277f3be167587/benchmarks/radix-cat/retriever/four).

Each restore shuffles the 1,000,000 grayscale pixels of `dog.gray` (packed as
`value * 1_000_000 + index`) with a continuous Park-Miller Fisher-Yates stream starting at seed
`42`, then restores original pixel order using two base-1000 counting/scatter passes on distinct
buffers.

## Check and measure with stock Hirsel

You need x86-64 Linux, `curl`, and `jq` (plus `taskset` if pinning to a CPU). From this directory:

```sh
mkdir -p target/hirsel
curl -fsSL "$(jq -r .hirsel.url pins.json)" -o target/hirsel.tar.gz
echo "$(jq -r .hirsel.sha256 pins.json)  target/hirsel.tar.gz" | sha256sum -c
tar -xzf target/hirsel.tar.gz -C target/hirsel
target/hirsel/hirsel build --release tool --grant Exec=host -o target/radix-retriever
target/radix-retriever check --hirsel target/hirsel/hirsel
target/radix-retriever measure --hirsel target/hirsel/hirsel --rounds 4 --cpu 2 --width 64 --out target/results-u64.json
```

To run the standalone single-threaded benchmark binary directly after `target/radix-retriever fetch`:

```sh
target/hirsel/hirsel build --release bench -o target/radix-retriever-bench
target/radix-retriever-bench --check --width 64 --input target/dog.gray
target/radix-retriever-bench --width 64 --input target/dog.gray
```

Pass `--width 32` to measure 32-bit (`u32`) packed records alongside the default 64-bit (`u64`)
records.

## Matched Rust comparison

The [paired runs](results/i9-13900/rust-paired.json) use the upstream Rust reference and Hirsel
with 64-bit records. Both ran on CPU 2 of the same host in each session. The table shows
milliseconds per restore across 432 measured samples per implementation per host.

| i9-13900 host | Hirsel mean | Rust mean | Hirsel median | Rust median |
|---|---:|---:|---:|---:|
| A | 6.223 | 6.136 | 4.898 | 7.045 |
| B | 6.517 | 5.696 | 4.691 | 4.688 |

Rust had the lower mean in both sessions. Times shifted substantially between processes.
On A, for example, Hirsel's round medians ranged from 4.31 to 8.10 ms. The pooled median
alone is a poor guide to the gap. See the [paired method](METHOD.md#paired-rust-runs)
and [instruction samples](results/i9-13900/rust-instructions.json).

## Preserved baseline

Measured on a remote `13th Gen Intel(R) Core(TM) i9-13900` (`Linux 7.0.0-22-generic x86_64`, pinned
to CPU 2 with `taskset -c 2`), built with stock Hirsel `bootstrap-09acc7dd` (`--release`), four
fresh-process rounds of 1 excluded warmup + 108 measured restores (432 measured restores per width).
All raw samples and host/build/command metadata are preserved in
[results-u64.json](results/i9-13900/results-u64.json) and
[results-u32.json](results/i9-13900/results-u32.json).

| Record width | Round 0 mean | Round 1 mean | Round 2 mean | Round 3 mean | Overall mean (432) | Overall median | Overall p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 64-bit (`u64`, default) | 6.588 ms | 4.963 ms | 4.755 ms | 4.944 ms | 5.312 ms | 4.825 ms | 9.804 ms |
| 32-bit (`u32`) | 5.255 ms | 5.046 ms | 5.006 ms | 5.070 ms | 5.094 ms | 4.891 ms | 5.864 ms |

**No cross-hardware speed claims.** These numbers describe this specific machine and build only.
They cannot be compared directly to upstream numbers measured on different hardware (such as an
Intel Core i7-9750H virtual machine).

## Layout

- [bench/main.hirsel](bench/main.hirsel): pure single-threaded benchmark (`Dir`, `Clock`, `Stdout`
  only; no `Tasks` or `HostExec`). Verifies `dog.gray` length and SHA-256, runs the 109-restore
  stream, checks full 1,000,000-element equality on every restore, and supports `--check` for the
  independent stable merge-sort check of pass 1's intermediate buffer.
- [tool/main.hirsel](tool/main.hirsel): pure Hirsel runner for `fetch`, `check`, and `measure`.
  Fetches `dog.gray` from the pinned upstream commit, verifies its byte length and SHA-256, builds
  `bench` in `--release`, runs the stability check, executes four fresh processes, and writes raw
  samples and metadata to JSON.
- [pins.json](pins.json): pinned stock Hirsel release and upstream `dog.gray` commit, URL, byte
  length, and SHA-256.
- [METHOD.md](METHOD.md): timing boundaries, correctness invariants, record width, warmup, order
  effects, and fixture licensing.

## Attribution and fixture licensing

The benchmark specification and `dog.gray` fixture come from
[kujolang/kujo](https://github.com/kujolang/kujo/tree/976109f8af9473fe140744d2eeb277f3be167587/benchmarks/radix-cat/retriever/four),
which is MIT-licensed. Because `dog.gray` has no separate standalone media license notice upstream,
this repository does not redistribute `dog.gray`; instead, `tool` downloads it at the pinned commit
and verifies its exact size (`1,000,000` bytes) and SHA-256
(`1d7492772971ea9a61ac49f22689b8b636b9d29e57e3bbaf2a7593c1ea8574c1`).
