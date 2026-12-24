# Method

## Workload and timing boundary

This suite ports the `radix-cat/retriever/four` benchmark from
[kujolang/kujo](https://github.com/kujolang/kujo/tree/976109f8af9473fe140744d2eeb277f3be167587/benchmarks/radix-cat/retriever/four)
and its native reference (`benchmarks/radix-cat/radix.rs`) to native Hirsel:

- **Input**: exact 1,000,000-byte `dog.gray` verified against SHA-256
  `1d7492772971ea9a61ac49f22689b8b636b9d29e57e3bbaf2a7593c1ea8574c1`.
- **Encoding**: `record[i] = image[i] * 1_000_000 + i` for `i` in `0..1_000_000`. The grayscale byte
  rides along in the upper digits while the low six decimal digits hold `(row, col)`.
- **Permutation stream**: single-threaded, continuous Park-Miller Fisher-Yates shuffle starting
  from `seed = 42` (`seed = (seed * 48271) % 2147483647`, swapping `i` with `seed % (i + 1)` for
  `i = 999_999` down to `1`). The seed continues across all 109 restores in a process and resets to
  `42` in each new process.
- **Buffers**: alias-free `pixels` and `scratch` buffers of 1,000,000 elements allocated once before
  the loop and reused across all 109 restores, plus distinct 1,000-element `cols` and `rows`
  histogram buffers.
- **Timed region**: measured with Hirsel's monotonic nanosecond clock (`host.mono_ns`). Includes
  only:
  1. zeroing `cols[0..1000]` and `rows[0..1000]`
  2. building both histograms over `pixels` (`x = v % 1000`, `y = (v / 1000) % 1000`)
  3. computing exclusive prefix sums for `cols` and `rows`
  4. stable scatter 1: `pixels` -> `scratch` by `x`
  5. stable scatter 2: `scratch` -> `pixels` by `y`
- **Excluded from timing**: file I/O, SHA-256 verification, Park-Miller shuffle, and full
  restoration verification.

## Correctness checks

- **Every restore**: after stopping the monotonic clock, the benchmark asserts `pixels == original`
  across all 1,000,000 records. Any mismatch aborts the run.
- **Independent intermediate stability check (`--check`)**: outside measurement, the first
  permutation (seed `42`) is copied and sorted by `v % 1000` using an independent bottom-up stable
  merge sort. After running the exact same restore function, `--check` asserts both
  `scratch == expected` (proving pass 1 is stable and ordered by column) and `pixels == original`.
  `measure` runs `--check` automatically before timing.

## Record width

The maximum packed record is `255 * 1_000_000 + 999_999 = 255_999_999`, which fits in 28 bits.

- **64-bit (`--width 64`, default)**: matches upstream `radix.rs` (`Vec<usize>` on x86-64). Each
  1,000,000-element buffer occupies 8 MB (`pixels` + `scratch` = 16 MB).
- **32-bit (`--width 32`)**: uses `List[u32]`, halving buffer footprint to 4 MB per buffer (8 MB
  total). Upstream Kujo transparently packs eligible integer arrays into 32-bit cells while the
  native baselines used 64-bit records; providing both widths makes the memory-traffic effect
  directly observable on the same compiler and machine.

## Warmup

Each process runs 109 restores: index `0` is an excluded warmup restore and indices `1..=108` are
the 108 measured restores. The warmup sample is preserved as entry `0` of `samples_ms` and
`samples_ns` in each round's JSON record (matching upstream's `samples.json` convention) and is
excluded from all summary statistics. Excluding entry `0` removes first-touch page faults, cold
cache/TLB fills, and initial frequency ramp-up (visible in the preserved i9-13900 baseline, where
entry `0` frequently exceeds 10 ms before settling near 4.8–5.0 ms).

## Four rounds and order effects

Upstream ran four rounds rotating the start position of four implementations so each occupied every
slot once (`4 × 108 = 432` measured restores per implementation). Rotating order is essential in
head-to-head runs because sustained load can trigger thermal throttling, power-limit step-downs,
or background scheduler drift late in a session (upstream observed host CPU speed limits drop late
in round 4).

This standalone Hirsel suite preserves the same four fresh-process rounds (`4 × 108 = 432` measured
restores) and records every round separately so round-to-round drift remains visible. For any
multi-implementation comparison on a shared host, run all candidates on the same machine in the
same session and rotate their execution order across the four rounds.

## Paired Rust runs

Use the pinned Hirsel toolchain and fixture from the [standalone instructions](README.md).
Stage the same bytes under the filename expected by the unmodified upstream reference.
With Rust 1.96.0 on x86-64 Linux, run these commands from this directory.

```sh
target/hirsel/hirsel build --release bench -o target/hirsel-bench
cd target
cp dog.gray cat.gray
curl -fsSL https://raw.githubusercontent.com/kujolang/kujo/976109f8af9473fe140744d2eeb277f3be167587/benchmarks/radix-cat/radix.rs -o radix.rs
echo "fdbc26e3a1bf4c7a9a90c931d1a2b5a1f0e268043e6782fd3ab3175ed9aba63f  radix.rs" | sha256sum -c -
rustc -O -C target-cpu=x86-64-v3 radix.rs -o rust-bench
taskset -c 2 ./hirsel-bench --width 64 --input cat.gray --check
taskset -c 2 ./hirsel-bench --width 64 --input cat.gray
taskset -c 2 ./rust-bench
```

The last two commands form one pair. Use four pairs in order HR, RH, RH, HR, starting
each process separately. Capture all 109 lines of milliseconds per process and exclude
the first line of each from statistics. For the untimed Rust stability check use the
[upstream check variant](https://github.com/kujolang/kujo/blob/976109f8af9473fe140744d2eeb277f3be167587/benchmarks/radix-cat/retriever/four/build.sh)
which runs just the first permutation and compares scratch against a stable sort by column.
The [two sessions](results/i9-13900/rust-paired.json) used different physical hosts of the
same model. The hosts were shared and the frequency governor was set to powersave.

### Instruction attribution

On host B a separate profile of each binary used `taskset -c 2 perf record -c 200003 -e cpu_core/instructions/upp`
with the same benchmark arguments. The [offset histograms](results/i9-13900/rust-instructions.json)
come from `perf script -F period,ip,dso,dsoff`. Offsets apply only to the recorded binaries.
Hirsel's DWARF identifies the body of `restore_u64` at file offsets [0x30e10, 0x31535).
Rust inlined the sort between the clock calls at virtual addresses 0x16803 and 0x16b20.
Its executable segment has a 0x1000 address bias, giving file offsets [0x15809, 0x15b20).

Multiplying in-range sample counts by the sampling period and dividing by 109 restores
(including warmup) gives approximately 100.5 million instructions for Hirsel and 47.4 million
for Rust per restore. This estimates work in the two code ranges. It excludes library calls
outside those ranges and does not predict elapsed time. The Hirsel histogram loop computes
the quotient by 1000 twice per pixel, once for the column remainder and again for the row.
The Rust loop reuses that quotient.

## Fixture licensing

The upstream `kujolang/kujo` repository is MIT-licensed, but its `dog.gray` image asset does not
carry an explicit standalone media license notice. Rather than copying `dog.gray` into this
repository, `tool` downloads it on demand from the pinned commit in [pins.json](pins.json) and
rejects any file whose length or SHA-256 differs.
