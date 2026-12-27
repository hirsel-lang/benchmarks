# SpeedTest

This suite runs native Hirsel programs alongside local Rust and Vx builds from
[vx-lang/SpeedTest at 4daebb56](https://github.com/vx-lang/SpeedTest/tree/4daebb56d36606e16f4969b088f144f420bd98e6).
The ten Computer Language Benchmarks Game tasks form the primary group.
The seven benchLANG workloads form a separate group. All inputs are synthetic.
Every sample includes process launch and runtime startup. The [native judge](../tools/judge/)
requires `timing_boundary=process_launch` and excludes the untagged historical
results file. No results from upstream machines enter the comparisons.

## Quick check

Run from the benchmarks repository root on Linux with Python 3.11 or newer,
Git, GNU time at `/usr/bin/time`, GNU timeout and taskset. Clone once if
the pinned checkout is absent.

```sh
git clone https://github.com/vx-lang/SpeedTest /tmp/ref-vx-speedtest
git -C /tmp/ref-vx-speedtest checkout --detach 4daebb56d36606e16f4969b088f144f420bd98e6
python3 speedtest/run.py --profile oracle --subjects rust --tasks nbody
python3 speedtest/run.py --profile oracle --hirsel /path/to/kit/hirsel --package-store /path/to/store
```

The default profile runs one small correctness check per selected program.
It writes `speedtest/oracle-results.json`, always with `qualified: false`.
Use `--out PATH` to preserve a separate run or `--out -` for JSON on stdout.
A missing toolchain or failed check produces a nonzero exit after writing
the results. Check each row's `status` and `refusal_reason`.

- `--group benchmarks_game|benchlang|all` selects a group. The default is all.
- `--tasks nbody,fasta` filters by upstream id or Hirsel directory name.
  Use `benchlang/mandelbrot` or `benchmarks_game/mandelbrot` to disambiguate.
  Bare shared ids select both groups.
- `--subjects hirsel-direct,rust,vx` selects Direct and both controls. The default also includes C, Clang, C++, Java, OCaml and Python.
  A subset is useful for debugging. An omitted or failed peer has no ratio.
- `--hirsel PATH` selects the native compiler. The default is `hirsel` on PATH.
  Use a kit with its matching `hirsel-build.json` for provenance.
- `--package-store DIR` selects a verified Hirsel store. The regex-redux
  package reads `vendor/regex-2.0.4.hpkg` (hirsel-lang/regex `ff4f829`)
  through its own archive locator. The runner admits `vendor/fasta-1.1.0.hpkg`
  (hirsel-lang/formats `7def23a`), `vendor/bitpack-1.1.0.hpkg`
  (hirsel-lang/bitpack `8143e15`) and `vendor/bigint-1.1.0.hpkg`
  (hirsel-lang/bigint `67f2578`) into it before its offline builds. The
  compiler creates a new store only under the working directory or the user
  cache, so pass an existing store or leave the option out.
- `--upstream DIR` selects another checkout at the exact pin. The default is
  `/tmp/ref-vx-speedtest`. The runner builds in a temporary directory.
- `--rounds N`, `--warmup N` and `--timeout SECONDS` set measured rounds,
  warmup rounds and the per-process deadline (default 300 seconds).

Rust needs rustc with edition 2024 support and Cargo for the pinned Game
dependencies. Install the system GMP and PCRE2 development libraries.
The full stdin fixtures also need GCC. For Vx, set `VX_ROOT` to the Vx
source tree (default `~/Vx`). The runner uses `VXC`, then `vxc` or `vx` on
PATH, then the release `vxc` under that tree. Set `VX_RUNTIME` to the
directory containing `libvx_std_core.a` if outside `$VX_ROOT/target/release`.
Vx needs a C linker driver and the same system libraries.

## Live Direct, Rust and Clang comparison

Run both groups together on one host. For example,

```sh
python3 speedtest/run.py --profile full --subjects hirsel-direct,rust,c-clang --rounds 3 \
    --order alternating \
    --hirsel /path/to/kit/hirsel --package-store /path/to/store \
    --compiler-controls /tmp/new-primes-controls --out trio.json
```

This comparison omits six external entries, so the competition verdict stays
`qualified: false` and the full runner exits 1. Check all refusals. The
`comparison` field reports the geometric mean of Direct median time divided
by each peer's median. It keeps all seven benchLANG cases, including the
reduced work from recursive sharing in fib. The six cases without fib are a
separate diagnostic. All ten Game cases must also match exactly.

The native importer checks both peers and keeps this comparison off the
competition board. The CLI shows the Rust ratios. Read the Clang ratios,
compiler timings and total stripped Direct size in the runner output.
Omit `,c-clang` and `--compiler-controls DIR` to run the two-way comparison.

## Full run

Run the whole suite in a single invocation from a clean checkout.
[METHOD.md](METHOD.md) describes the host and the queue.

```sh
python3 speedtest/run.py --profile full --hirsel /path/to/kit/hirsel --package-store /path/to/store
make -f tools/Makefile build
target/judge speedtest < speedtest/results/live/results.json
```

Full runs default to one warmup and eight measured rounds and write
`speedtest/results/live/results.json`. The original `speedtest/results.json`
lacks a timing boundary and is read-only historical evidence. Allow several GiB of temporary space for builds,
inputs and outputs. A full run exits nonzero unless it qualifies.
Check [tasks.json](tasks.json) for exact
inputs and oracles and [THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md)
for attribution and redistribution terms.
