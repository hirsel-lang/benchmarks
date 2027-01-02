# SpeedTest method

## Timing boundary

Every sample uses `timing_boundary = process_launch`. The timer includes
timeout, GNU time, taskset, launch, JVM or interpreter startup, imports,
input and output, and process exit. Discarding a process warms host caches
only. A warm kernel measured inside a live runtime belongs to a separate
`in_process` series and cannot qualify here or supply a cached baseline.

The historical fib(43) Rust/Vx median ratio of 125.9 is unresolved. A
correct checksum cannot exclude constant folding. A ratio of 100 or more
flags that cell for inspection and withholds its Vx ranking until the
work is verified. This is a screening threshold, not proof of optimization.

## Source and input identity

The reference is [vx-lang/SpeedTest](https://github.com/vx-lang/SpeedTest/tree/4daebb56d36606e16f4969b088f144f420bd98e6)
at `4daebb56d36606e16f4969b088f144f420bd98e6`. The runner checks Git HEAD
and checks the tracked suite files against their Git blob ids while copying
them to temporary storage. It ignores untracked programs and upstream timing
files. The catalog pairs a group with an upstream id because three names
occur in both groups. The `package` field locates the corresponding Hirsel
source.

### Primary group

The arguments and fixtures come from `bg.py`. The ten small outputs are
hashed as raw bytes. Full hashes come from `suites/benchmarksgame/expected.json`.

| Upstream id | Oracle | Full |
| --- | --- | --- |
| binarytrees | 10 | 21 |
| fannkuchredux | 7 | 12 |
| fasta | 1000 | 25000000 |
| knucleotide | 0 and fixture on stdin | 0 and fasta 25000000 |
| mandelbrot | 200 | 16000 |
| nbody | 1000 | 50000000 |
| pidigits | 27 | 10000 |
| regexredux | 0 and fixture on stdin | 0 and fasta 5000000 |
| revcomp | 0 and fixture on stdin | 0 and fasta 100000001 |
| spectralnorm | 100 | 5500 |

The three stdin jobs consume the upstream task-specific `*-input1000.txt`
in oracle mode. Their full synthetic inputs are generated before timing with
the pinned upstream C fasta program. All input files must match the catalog
SHA-256 before use. `input_sha256` is null for argument-only tasks. Each
program receives a fresh file descriptor at offset zero.

Verification includes the PBM header and packed raster, line endings, spaces
and all nine decimal places of nbody and spectralnorm. No numeric epsilon is
permitted. Upstream marks full mandelbrot non-exact because floating-point
rounding can move boundary pixels. It records disagreements with the C
reference without aborting. For full runs the same executable must first
pass the exact n=200 check. The runner regenerates the C gcc-6 reference
with the upstream flags and verifies its SHA-256 before timing. Each full
output must have the exact P4 header and length of 32,000,015 bytes.
The runner records the observed SHA-256 and the number of differing bytes
for each sample. The reporting gate also requires repeatable output and
sets a local audit limit of 32,000 differing bytes (0.1%). The only upstream small-check waiver
(`bg.py` `SMALL_CHECK_FAILS`) concerns Python pidigits: it neither pads nor
labels a last line of fewer than ten digits. At n=27 it must print exactly
`3141592653\t:10\n5897932384\t:20\n6264338` (37 bytes, SHA-256
`bf0491af…2331a`, recorded as `known_discrepancy` in the oracle profile),
and at n=10000 its output must match `expected.json` exactly. Every other
subject, and any other Python output, must match the oracle.

### Separate benchLANG group

The upstream runners print `name checksum seconds`. Their fixed parameters
have no upstream tiny equivalents. The local oracle sizes below exercise the
same kernels with smaller inputs. The pinned Rust program produced both sets
of integer checksums in [tasks.json](tasks.json), once with the small constants
and once unchanged. These values are fixed before any measured execution.

| Workload | Oracle | Full |
| --- | --- | --- |
| primes | 10000 | 8000000 |
| fib | 20 | 43 |
| mandelbrot | 64 | 2048 |
| binarytrees | 10, 6 | 20, 16 |
| knucleotide | 4096 | 3000000 |
| text | 4, 128 | 2000, 4096 |
| dispatch | 10000 | 64000000 |

Upstream runs seven kernels in one process. To measure process wall time,
RSS and executable size separately, the runner retains just the selected
invocation and timer in the Rust or Vx `main` in a temporary copy. It preserves
the kernel bodies and full constants. In oracle mode only, it substitutes
the reduced size constants. Hirsel uses one package per workload, with sizes
from explicit arguments in both profiles. The same sizes are passed to
the peers, whose compiled constants determine their work. The runner
checks the workload name and exact integer checksum and requires finite,
nonnegative printed seconds. The expected and observed SHA-256 cover the
canonical `name checksum` line including LF, excluding variable time. Each
sample also retains `raw_output_sha256` for the actual bytes. The checksum
is the comparison key. In dispatch, Vx uses
enum matching where Rust uses trait objects. Treat the ratio as a comparison
of those implementations.

## Builds and timing

All builds and input generation precede the rounds. The temporary Hirsel
workspace includes the local libraries so relative package bindings resolve.
The live subject is `hirsel-direct`, built with `--frozen --offline`.
The runner records the compiler's code generator, target, ABI, worker count
and build key. An explicit package store adds `--package-store PATH`.
Historical LLVM and Cranelift records retain their original identities.
Cached peer timings cannot qualify a live comparison. `--reuse-prepared`
can reuse trusted Game inputs and external executables. It always rebuilds
Direct, Clang and all benchLANG programs, then measures every selected live subject.
It supplies only the necessary command-line grants for packages without
manifest grants. The compiler hash binds a Hirsel kit to its build metadata.
Rust uses the locked upstream Cargo workspace with native CPU targeting for
Game programs with dependencies. Dependency-free nbody uses rustc directly
with the same release settings. benchLANG uses the upstream rustc settings
including fat LTO. Vx uses the upstream object build and C link sequence,
with GMP for pidigits and PCRE2 for regexredux. Use the official v0.0.7
Linux x86-64 distribution. Set `VXC` to its `bin/vxc` or place that
directory on PATH. The runner checks the version and revision, compiles
with `-O3 -c`, and links the sibling `lib/libvx_std_core.so` with its
directory on the executable search path for shared libraries.
For Game knucleotide only, vxc 0.0.7 traps during lowering with its default
emitter. The runner selects the same compiler's AST emitter with
`--legacy-codegen` and records the complete flags in `flags_by_task`.
The pinned source, optimization level and output checks stay unchanged.
benchLANG knucleotide uses the default emitter.

### Three-way engineering comparison

With exactly `hirsel-direct,rust,c-clang` the runner also builds the seven
benchLANG C programs from the pin. It selects one timed call per process
and uses the upstream Clang C23 flags including `-O3`, LTO and
`-ffp-contract=off`. The Game uses the upstream Clang-specific C programs.
All three subjects run in one alternating queue. Each group requires every
output to match, including the full reference PBM. The eight-peer
competition and archived results keep their original subject sets.

`--compiler-controls DIR` requires a new directory. It saves the measured
primes binaries there for separate A/A counter checks. After runtime sampling,
the runner times each compiler on the same CPU under the
same alternating order. Each cycle starts with a new output directory and
empty Direct build cache, repeats the unchanged release command, then changes
the checksum expression by adding one. Rust and Clang use their ordinary
standalone release commands on all three steps. No-op means the same request,
without a source change. It makes no promise of incremental compilation.
The cold cache excludes the OS page cache and installed toolchains.

Timings include process launch through compiler exit. Outside that interval
the runner strips a copy of each executable, runs it and checks the original
primes checksum or the edited value. `compiler_controls.samples` records
nanoseconds, source and binary identities, output digests and stripped sizes.
`comparison.primes_build_ns` reports medians. `stripped_direct_bytes` sums
the 17 separately stripped Direct runtime executables. These diagnostics
do not contribute to any runtime ratio or gate.

### External entries

The Benchmarks Game compares each Hirsel backend with eight external entries,
keyed as upstream `bg.py` names them: `c` (GCC), `c-clang` (Clang), `cpp` (G++),
`java`, `ocaml`, `python`, `rust` and `vx`. Rust and Vx keep their fixed
builds above; the six others build exactly as `bg.py` does at the pin, with
the host's toolchain:

| Entry | Build | Run |
| --- | --- | --- |
| c, c-clang | `gcc`/`clang -pipe -Wall -O3 -fomit-frame-pointer -march=native FLAGS src -o exe LIBS` | `exe` |
| cpp | `g++ -c -pipe -O3 -fomit-frame-pointer -march=native FLAGS src -o obj`, then `g++ obj -o exe LIBS` | `exe` |
| java | copy to `<task>.java`, `javac -d out -cp CLASSPATH` | `java JVM -cp CLASSPATH <task>` |
| ocaml | in a copy: `ocamlopt -noassert -unsafe -fPIC -nodynlink -inline 100 -O3 LIBS -ccopt -march=native` | `exe` |
| python | none | `python3 -OO src` |

`FLAGS`, `LIBS`, `JVM` and the classpath are `bg.py`'s per-program `FLAGS`
table, copied into `run.py`; Clang takes GCC's entry unless it has its own.
Each subject records its version, the SHA-256 of its compiler or
interpreter (Java also its `javac` version and its `lib/modules` image), its
common flags and, in `flags_by_task`, each program's own flags as upstream
states them. Java knucleotide needs `fastutil-8.3.1.jar`: the runner fetches
it from Maven or takes `--fastutil-jar` and checks its SHA-256. OCaml
pidigits and regexredux need opam `zarith.1.14` and `re.1.13.2`: pass the
opam `lib` directory with `--opam-lib` (default `$OPAM_SWITCH_PREFIX/lib`);
the runner checks each library's version. In the full competition these six entries run only in
the Benchmarks Game. The separate three-way comparison includes Clang in both groups.

A missing compiler, interpreter, header, library, jar or opam package
leaves that entry's row `missing_toolchain` with the reason (for example
`host lacks gmp.h`), never a borrowed or upstream timing. The other rows
still run. A failed Direct or Rust build stops the run before timing, as does a failed
Clang build in the three-way comparison.

Each row records `binary_bytes` and `binary_sha256` for the program's own
artifact (the executable, Java's class files or Python's source) and,
separately, `shared_runtime_bytes` and `shared_runtime`: the dynamic
libraries it loads, plus the interpreter, or the JVM, its module image and
the classpath jars. Python's imported standard library is not counted.

To reuse a trusted full-profile work directory, pass `--reuse-prepared DIR`.
Supply the original compilers, package store and upstream checkout. The operator
must establish how those binaries were built. The runner records their hashes,
checks the FASTA and C reference hashes and repeats the exact small PBM check.
It refuses incomplete preparation before timing. Direct, Clang and all benchLANG
builds still run first. Other external Game binaries can be reused.

Use `--checkpoint PATH` outside the checkout for a single run. The runner
atomically saves each window's start and every execution, including warmups
and failures. Repeat the same command after interruption to replay the saved
prefix and continue in a new window. The host, CPU sets, harness, subjects,
binary hashes, inputs, timeout and schedule must still match. A complete
checkpoint replays without running anything. Use a fresh path for a new run.

Each invocation uses one host, which may be shared. The runner takes no
lock and stops no service. Every subject runs on the same pinned CPUs in one
alternating queue, so other work on the host reaches each of them, and the
receipt records the load average at the start and before every process. A
difference that does not hold across the measured rounds is unresolved. Repeat
the run rather than read it as parity.

Run the harness under taskset to choose the
CPU set. After compilation the runner records the first four allowed CPUs
for Game jobs and the first one for benchLANG. If a pinned CPU becomes
unavailable before a launch, the row fails. Jobs run serially in catalog and
selected-subject order for the first measured round. With `--order alternating`
(the default, upstream's) later rounds alternate between that order reversed
and forward across the entire list; with `--order rotated` each round starts
at another job and wraps, the starts spread evenly over the measured rounds.
Warmups continue the pattern backwards from round one. Seed zero denotes
fixed ordering without shuffling. A full run defaults to one warm-up and
eight measured rounds. The count is fixed before the run
(`rounds.stopping_rule: "fixed"`): no round is added or dropped after
seeing a result. Every round completes before the next starts, so every
subject has one sample from each round. Each sample records its round,
execution sequence, peak RSS and the one-minute load before its launch. A failed warmup or measured run removes that row's samples,
disqualifies the run and leaves the other programs running.

A monotonic clock measures the subprocess including launch, affinity and
timing wrappers, stdin reads and stdout writes to a file. GNU time records
maximum resident set size in KiB. Output verification happens after the
process exits. The summary uses measured rounds only, with the largest RSS,
median, minimum, maximum and inclusive interquartile range (zero for a
single observation). Ratios divide the subject median by the corresponding
peer median in this same task and invocation. A lower ratio means a shorter
elapsed time. No up-front calibration, filtering or replacement of slow
samples occurs.

## Reporting conditions

The result schema is `hirsel-speedtest/results/1`. Every selected row
needs successful compilation, successful execution and verified output on
every attempt. A missing compiler, package, dependency, input or peer leaves
an explicit refusal. A Vx failure withholds that task’s Vx row and its
ratios. The other verified subjects remain reportable. In a full run,
a failed Hirsel or Rust build or fixture stops before timing. Ratios against a failed or absent peer stay null.
The oracle profile and partial task selections cannot qualify. A run with
`--tasks` or `--group` other than `all` records `selection.kind: "partial"`,
writes `partial-results.json` by default and refuses to write `results.json`.
The validator never gives it a score, and the release manifest ranks any
complete file of the same group above it, however recent.

The reporting gate accepts any host but benchmark host-03 and turbo2-sam, with the
recorded CPU sets. Start with a clean committed suite, all eight
external entries, at least one Hirsel backend with release provenance, all
17 full inputs and at least three measured rounds (eight by default). The runner records host conditions
immediately before execution. The
independent repository validator must also accept the candidate receipt
before the runner marks it qualified. Retain the original JSON including
all refusal reasons. Never merge partial runs or compare across hosts.

A complete run refuses to start unless the suite is a clean Git checkout, so
its receipt names the harness commit that produced it. A receipt
also records, for later comparison:

- the host, the four allowed CPUs and whether each is a performance or an
  efficiency core, and the vector and bit-manipulation instructions it offers;
- the instruction set each compiler may use: every feature
  `-C target-cpu=native` enables for Rust, and for Hirsel the x86-64 baseline
  with wider instructions behind a CPU probe at run time;
- for each Hirsel program, the source root, build plan and compiler digest the
  build reported, after checking that the measured executable is the one that
  build wrote.

Diagnostic controls, such as an algorithm variant or a stripped executable,
stay outside `tasks` and are not Benchmarks Game results.

## Fastest external program per task

The [native contract](../tools/judge/speed.hirsel) recomputes every median
and ratio from verified samples, checks the reported summaries and makes
its own qualification decision. The runner, loss profiler and release
manifest use this contract. The historical results file lacks a timing
boundary and cannot qualify. Its explicitly tagged test fixture retains
the original sample values for regression checks.

For each Benchmarks Game task and each Hirsel backend separately, H is that
backend's median and P the lowest median of the eight external entries. The
board shows the fastest entry, both times, 100 × (H/P − 1) as a bar centred
on zero (left: less time, right: more), peak RSS, artifact bytes and shared
runtime bytes for both, and the direct Rust and Vx ratios. The two Hirsel
backends are never merged and never picked by result.

The 95% interval for H/P comes from 2,000 bootstrap resamples of whole
measured rounds (Hirsel std.rand PCG with seed 20261219 and a stream
derived from the task ID, using the same round indices for every subject), taking the fastest entry again in each resample. Against the
predeclared band 0.99–1.01 a task is a **win** when the interval lies
below 0.99, a **loss** when above 1.01, a **tie** when inside, and otherwise
**inconclusive**. The median rank among the nine programs is shown apart
from the class.

A task carries a claim only when H and all eight external entries are
verified in the file. A missing entry, an invalid output, rounds out of
their declared order or subjects from another machine suppress it; the task
still shows the fastest verified entry, marked partial. The score
exp(mean(log H/P)) exists only with claims on all ten tasks in a complete
selection. The two-peer fixture of 2026-12-16 always has partial coverage here.

Trends key each point by backend and compiler commit. The competition id
digests the host, pinned CPUs, round design and every external entry's
toolchain, flags and runtime. It includes the timing boundary and uses
canonical JSON. This starts a new series. Rebuild previous peer baselines.
The native random stream can yield different interval endpoints from the
former Python implementation.

The shared fixture suite
[`tools/fixtures/speedtest-contract/`](../tools/fixtures/speedtest-contract/)
is exercised by `make -f tools/Makefile test`. Its ten cases cover subject and task
ordering, partial results, missing peers, output checks and derived scores.
The separate Hirsel performance board can check against the same fixtures.

## Verification queue

The checked-in `speedtest/results.json` predates the process-launch boundary.
It is archive-only and cannot seed or receive a live baseline.

Run from a clean checkout, with the upstream checkout at the pin and the Hirsel kit:

```sh
# Initial host baseline: time all installed peers once per host/toolchain alongside Hirsel
# and save the verified peer baseline (missing peers stay explicit missing_toolchain).
speedtest/queue.sh baseline \
  --upstream /tmp/ref-vx-speedtest --hirsel /path/to/kit/bin/hirsel \
  --package-store /path/to/store --peer-baseline /path/to/peer-baseline.json \
  --checkpoint /tmp/speedtest-baseline.ckpt --out speedtest/results/live/results.json

# Weekly complete run: re-run Hirsel ONLY against the cached peer baseline (verifying
# host, CPU set, round design and installed peer digests match), then profile losses.
speedtest/queue.sh weekly \
  --upstream /tmp/ref-vx-speedtest --hirsel /path/to/kit/bin/hirsel \
  --package-store /path/to/store --peer-baseline /path/to/peer-baseline.json \
  --checkpoint /tmp/speedtest-weekly.ckpt --out speedtest/weekly-results.json \
  --losses-dir /tmp/speedtest-losses

# Targeted partial run (never replaces the complete score; writes partial-results.json).
speedtest/queue.sh partial \
  --upstream /tmp/ref-vx-speedtest --hirsel /path/to/kit/bin/hirsel \
  --package-store /path/to/store --peer-baseline /path/to/peer-baseline.json \
  --group benchmarks_game --tasks nbody,pidigits \
  --checkpoint /tmp/speedtest-partial.ckpt --out speedtest/partial-results.json
```

`--peer-baseline` refuses any change to host identity, pinned CPUs, round design or
installed peer binaries/runtimes, requiring a fresh `baseline` run whenever the host or
any peer toolchain changes.

`profile_losses.py` validates the file with `target/judge speedtest` and takes
only tasks whose claim is classified `loss`, largest H/P first (or, with
`--allow-partial-peers`, verified losses against available peers when other peers are
recorded `missing_toolchain`, explicitly marked `partial_peers: true`). It refuses a
`--hirsel` whose SHA-256 differs from the measured compiler, checks each
profiled output against the oracle and writes `losses.json`, which names
the results file's SHA-256 and competition id and links every profile to its
claim. `--dry-run` lists the selection without profiling.
