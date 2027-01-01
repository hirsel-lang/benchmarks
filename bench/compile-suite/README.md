# Compile suite

Compiles frozen programs, so a change in the numbers comes from the compiler. The programs are
at the commits named in [`drive/rows.hirsel`](drive/rows.hirsel). The runner fetches them once, while preparing.

```sh
bash hirsel-perf/run --workload /ABSOLUTE/PATH/hirsel-benchmarks/bench/compile-suite --workload /ABSOLUTE/PATH/hirsel-benchmarks/bench/compile-cross
```

[`workload.json`](workload.json) is generated. Change `drive/`, then run `hirsel build drive --dir / --grant Stdout --grant Stderr -o DRIVE`
and regenerate all three documents from this directory.

```sh
./DRIVE rows > workload.json
./DRIVE loop > ../git-loop/workload.json
./DRIVE cross > ../compile-cross/workload.json
```

Epoch 5 pins the compiler input and the Place starter at the revision in the driver.
The starter uses `MEMBER_KEY` for its hosted program. Setup fetches the
QUIC libraries by their lock. The Git snapshot calls `ssh.client.Command`, so setup
binds the last SSH revision with that API, removes its obsolete `waits` annotations
and types the request passed into Git’s command task. These changes apply to the
unedited source and every edit. The driver requires each edit site to occur exactly once.
Git tests use their declared loopback network grants. Only the redirect test adds
the TLS rule for its pinned local certificate.

The process counter for a resident edit covers only work performed by the measured
process and its children. Compare resident edits by wall time. A resident row
leaves the checker enabled and uses the same worker limit for its initial and edited
builds. It may still miss the checker. Other rows set
`HIRSEL_RESIDENT_MAX=0` to include the compiler’s foreground work in the counters.

For native compile-suite edits with that cap, all arms use the same explicit code-store path
inside their own sample. This makes the unedited build finish saving before the
runner releases its process group. A default cache may still be saving in the
background then. Git and QUIC keep their frozen manifests. The separate
Git loop retains its shared cache and uses the ordinary publication protocol.

## Tiers

The runner reports a separate geometric mean for each tier. Use the primary rows for
the headline. The secondary rows test how work grows as each input doubles.

| Tier | Programs |
|---|---|
| `primary` | `hello`, the Git client, the compiler, a Place, a QUIC packet transfer and a diamond of four packages, each by `check`, dev, release and test linking |
| `edit` | One edit of the Git client, QUIC or the diamond, by `check`, dev and release, built over the unedited program's cache and from nothing |
| `secondary` | Eight stress families in nine doubling series, plus paired literals |
| `secondary-edit` | One edit beside 10,000 siblings, plus release scaling of unrelated and dependent bodies |
| `cross` | A compute library of arithmetic for two native targets, and as WebAssembly one of functions, four of the kernels and the 64-file tree |
| `edit-loop` | One body edited in a tree of 16, 32, 64 or 128 files, with one and four workers, over the unedited tree's cache and from nothing |
| `app` | Dev and release builds of a fleet simulation, a larger application still being developed |
| `diagnostic` | Seeded orders, traces and per-phase profiles |
| `cache` | Local-only control and two independent empty local stores with the depot enabled |
| `cache-state` | The diamond's release build from an empty cache, over the cache of another program with the same libraries, after a change to its own body and over its own finished executable |
| `workers` | Cold release builds of the compiler and the Place with one and four workers |
| `kernel-build` | A release build from nothing of each of the 41 small programs in [`kernels/`](kernels) |
| `kernel-run` | Each of those programs run once at its default size, its input generation included |
| `verdict` | One named Git test, which must execute and pass, and two small tests whose verdicts are reused or not |

`protocol` is held out: budgets are set from the other programs and never tuned to it.

Each primary program has a check, a paired dev and release build, and a test link.
For hello, the diamond and the QUIC driver, setup adds one test to the copy used by
the test row. The other programs already have tests. The Git client also has a
test-only edit that must leave the application executable unchanged. The no-op, a leaf body,
a public type, two broken edits and the test-only edit of the Git client, and both diamond edits,
are also built by release.

## What a row checks

- **Scaling.** The runner fits instructions against input size by ordinary least squares.
  Each series uses four powers of two. Place handlers and Tasks scale independently.
- **Edits.** The incremental and the clean build must give the same diagnostics and the same
  executable, byte for byte. `compiled` stays within the edit's budget, and so does `rechecked`
  where it has one. The executable must differ from the unedited one, or equal it for the
  negative controls `noop` and `test-only`. A comment changes the source digests an executable
  carries, so it differs there too.
- **Refusals.** A broken edit must be refused in the same words both ways.
- **Cache states.** `empty` may reuse nothing. `other-program` builds over the cache of a second
  program with the same libraries and has no ceiling, so read `compiled` and `rechecked`.
  `own-body` must reuse everything outside the one body that changed, and `executable` must be
  answered by the finished executable.
- **Workers.** One and four workers must write the same executable.
- **WebAssembly.** Each `-wasm` row runs its first function on one input as a module and as
  native code, and both must give the same answer.
- **Simulation.** The dev and the release build must print the same placement report.
- **Verdicts.** Each test's own `source` says whether it ran. An edit to a table must execute the
  test that reads it and reuse the other test's pass. `--no-cache` must execute both, and
  undoing the edit must reuse both earlier passes.
- **Kernels.** Each run must print the answer in [`drive/kernels.hirsel`](drive/kernels.hirsel).
  Those answers come from a separate implementation of the same operations in another language,
  except `zstd-frame`, whose answer comes from decoding `text.zst` with the `zstd` tool. Do not
  paste a kernel's own output there. A kernel takes its size as an optional first argument.
- **Seeds.** `--randomize` must not change the executable or the refusal.
- **Traces.** `--generate-trace` must lose no event and leave the executable as it was.

## Reading the numbers

- Every program, its libraries included, is fixed, except the standard library, which comes with
  the toolchain. `tools/perf/portable/workloads/pinned` in the Hirsel repository separates the two:
  its `frozen-SHA` engines keep the library still.
- `lower_ns` and `compile_ns` sum worker time. `lower_codegen_ns` measures elapsed time
  across both stages when comparing a serial walk with a parallel one. The runner reads the combined stage
  or sums the two elapsed stages when the compiler reports them separately. Restored images omit phases and unavailable counts.
- Each edit starts from its own unedited tree. The incremental build uses two workers
  and the clean build uses eight. A check can revisit every definition on both paths.
- The no-op touches a file without changing its contents. A trailing tree comment
  must compile zero functions. The inline comment separately measures source-position changes.
- A cache answers only for the absolute path it was filled from, so an edit is made in the
  directory that filled it.
- `rechecked` and `bodies_reused` count function bodies of every package, so they can exceed the
  source definitions. `lowering_hits` and `probe_hits` count replayed lowerings and probes,
  and `probe_misses` the probes that ran again.
  `compiler_samples` keeps each report's recheck reasons and stages, and the runner refuses
  reasons that do not add up to `rechecked`.
- `verdict-reuse` runs with `--offline`, so its passes come only from the local store, and without
  grants, because a run that holds `Tasks` is live and executes every test. A
  toolchain whose files have a second hard link also reuses no pass, so copy one, never link it.
- Profile rows record each phase's instructions. `heap_bytes` can be negative and leaves out the
  workers, so it is not a metric.

[`../compile-cross`](../compile-cross/README.md) holds the rows that need another target's files.

## Sizes

Every row that builds a file and is meant to succeed names it as `artifact`, and the runner reads
its sizes. `sibling-negative` and the other refused edits write no new file, so they name none. These
combinations have no row:

- **hello, Git, the compiler, the simulation and test links as WebAssembly.** A module exports
  pure functions. These programs need grants, which a compute build refuses, and a compute build
  has no dev, release or test form.
- **Everything except `hello` and Git for ARM64 Linux and Darwin.** Those need a bundle with the
  target's shell, which `compile-cross` checks on a minimal program and a real one.

## Incremental measurements

Use the command above with an unpacked bundle containing both target shells.
To select one row, append `--rows compile-suite/sibling-small-dev`. For a slope,
select all four sizes of a series. Each sample starts from its own copy and cache.
The runner rotates the starting engine. A failed edit must exit 1 before the
recovery build can count. The recovered image, diagnostics and stdout must
match a clean build of the repaired tree.

- `sibling` grows the module untouched by the edit. Only one body may be
  rechecked. `fanout` changes a fact read by each of 128, 256, 512 or 1,024
  functions. The recheck ceiling is the number of readers. Compare
  `growth[].instructions_per_unit` separately for incremental and clean builds.
  `files` grows the number of files around one edited body, so its slope is the cost of files
  nobody changed, and `fanout` is the cost of what the edit reaches.
  `local` sets `HIRSEL_RESIDENT_MAX=0`. `resident` omits it. The environment
  alone cannot prove that a compiler reused a resident process.
- The diagnostic tier compares separate plain and instrumented launches.
  Only use their paired ratios to estimate instrumentation cost. Inspect
  `compiler_samples` for work, cache, passes and phase profiles. Missing
  fields stay absent. An unsupported instruction counter is null. A profile
  with only zeros during active compilation fails. The CPU control pins
  the two-worker command to one allowed CPU.
- Run the cache row on a second host with the same kit after the first run.
  Each engine uses a fresh directory. `remote-first` and `remote-next` name
  request order. Read `cache_source` and the remote counters to classify hits,
  misses and mixed results. Keep transfer bytes, requests and compiler wait
  separate from local elapsed time. The compiler's work wait includes other
  waits and cannot isolate network latency.
