# Find and check performance improvements

Start with the elapsed gap on the [43 ClickBench queries](../../clickbench/README.md).
Select a query, inspect its captured functions, and read the measured source
locations beside the generated instructions. Compare a change by recording a
second run. Every report is a local HTML file with its own data.

## Get a profile

Use Linux x86-64, GNU Make, GNU time, the [workload tools](../../clickbench/README.md#run-a-small-case)
and a full Hirsel kit with `prof exec`, `prof costs --observed` and `debug bundle`.
The kernel must allow user-space PMU sampling. Linux perf adds process counters.
Choose logical CPUs your process can use, from one PMU type. Select P cores
on hybrid Intel machines. The reader rejects simultaneous P and E counts.

```sh
cd clickbench
hirsel fetch . --locked
make study QUERY=33 PAIRS=3 NAME=one
make report-check NAME=one
```

Open `target/one/index.html` in a current browser with gzip `DecompressionStream`.
There is no server or network dependency. The optional `report-check` needs
Node 20 or later. It checks hashes, decompresses the embedded study, compares
it byte for byte with the JSON, and exercises the JavaScript views. Run
`make report-test` for the native library and workload tests.

Omit `QUERY` to cover all 43. The generated fixture uses Zstandard and fits
many keys in memory. The [full input](../../clickbench/README.md#run-the-full-input)
uses Snappy and different key distributions. For example, on a machine where
logical CPUs 0, 2, 4 and 6 are independent P cores, run

```sh
make full-data
make study NAME=large PAIRS=3 CPU=0,2,4,6 THREADS=4 \
  HITS='target/hits/hits_*.parquet' WORKSPACE_MIB=12288 DUCKDB_MEMORY=16GB
make study NAME=small PAIRS=3 CPU=0,2,4,6 THREADS=4 \
  HITS='target/hits/hits_*.parquet' WORKSPACE_MIB=384 DUCKDB_MEMORY=4GB
make report NAME=working-set RUNS='large small'
```

The input, assemblies, debug information and profiles can take tens of GiB.
Keep space for sort scratch too. The two budgets govern different structures.
Read the per-process peaks in **Evidence** before drawing memory conclusions.

## Separate measurement from diagnosis

`make study` runs these steps in order. Each can also run independently.
Use a fresh `NAME` for each new measurement. To add profiles or a build probe,
repeat the exact settings on the original source and input.

| Target | Work and evidence in `target/NAME/` |
| --- | --- |
| `measure` | Take turns between Hirsel, DuckDB and ClickHouse. Compare canonical answers for every query and round. The report shows the first two; ClickHouse's times are in `samples.csv`. Record elapsed samples, scans, process usage and SHA-256 identities. |
| `build-profile` | On a disposable copy, build with the normal cache, repeat unchanged, then change the top-k limit from 10 to 11. Check the executable hit, the single changed body and the resulting binary. Preserve `build/*.trace.json`, `--self-profile` reports and `prof builds`. |
| `capture` | Build the identical release image with frames, create a source bundle and build a separate task runtime. Record per-query CPU, sampled heap and task archives. Run user-mode counters in a fourth process if available. Compare each successful output with DuckDB. |
| `explain` | Read existing captures. Check archive hashes. Use `prof top`, `peak-mem`, `tail`, `costs --observed`, `annotate --code` and `callers`. No replay of the workload. |
| `profile` | Run `capture` and `explain`. |
| `refine` | Try one additional CPU capture for each query missing a ranking for either event. Keep it alongside the original under `profiles/refined/`. |
| `kernel` | Collect user and kernel periods and immediate callers in a separate pass under `profiles/kernel/`. |
| `report` | Validate measurements, read optional profiles and build probes, then produce the explorer and machine-readable files. Runs offline on saved text receipts. |
| `report-profile` | Regenerate the report under CPU and sampled heap profiling. Require all four exported files to match their original hashes in both passes. Save the reader's own captures, costs and code under `target/NAME-report/`. |

The default `SAMPLE_HZ` is 997 for the short fixture and 199 for other inputs.
A higher request can cause kernel throttling and worse coverage. Use
`make refine NAME=one QUERY=33 REFINE_HZ=99` followed by `make report NAME=one`
to try a different rate. The alternative never replaces the primary or enters
aggregate shares. Preserve the original archives, source bundle, release
binary and `.build-id` directory to re-open captures.

Each probe gives the limit a unique local name in the function being edited.
This keeps a previous run's value of 11 from satisfying the next edit out of
cache. A fresh comment in a different file would still allow that reuse.
`build/setup.diff` records the binding at 10 and `build/edit.diff` records
the single change to 11. Apply them in order to reproduce the sources.

The first build can reuse prior work. An artifact hit can skip stages and
retain historical compiler details. Use current phase and process measurements
for timing. Compare nested stages by both name and parent. Adding their
durations can double-count work. Trace files can be opened in Perfetto.

In **Machine code**, the profiler selects a function using cycles. The
instruction event can have different coverage. If its ranking was withheld,
you can still inspect the disassembly and verified source. Switching events
shows the reason and hides the unsupported weights and highlights. Raw
samples remain in the capture.

## Trace time in the kernel

When the host allows Linux user and kernel sampling, repeat an original
capture with `prof exec --kernel`. Keep `QUERY` and the other original
settings. Use `KERNEL_QUERIES` to select a subset, or omit it to inspect
every query in the capture.

```sh
make kernel NAME=large QUERY=all KERNEL_QUERIES='22 23 24 35' \
  CPU=0,2,4,6 THREADS=4 HITS='target/hits/hits_*.parquet' \
  WORKSPACE_MIB=12288 DUCKDB_MEMORY=16GB
make report NAME=large
make report-check NAME=large
```

Open **Evidence → User and kernel** and select a query. Its **Kernel** view
shows the recorded host, both event rankings, sampling coverage and stack
quality. The original measurements and the **Hot functions** totals stay
unchanged. The supplemental CPU capture needs the same input, settings,
release, bundle and answers. It must achieve `user_and_kernel` for both
events. A refused attempt leaves its logs under `profiles/extra.*`.
A completed pass creates `profiles/kernel/` and cannot overwrite a prior one.

The kernel share sums only the listed exclusive `[kernel]` and
`[kernel] symbol` weights and divides by all retained period for that event.
An absent row or withheld ranking leaves the share unknown. When the literal
`[kernel]` row exists for cycles, `prof callers --depth 1` shows the
immediately interrupted contexts. The first denominator is that row's
entire period. Named kernel symbols stay separate. The second denominator
is the total retained cycles of this capture. Missing stacks and omitted
callers stay in both denominators. A caller identifies a place to investigate.
Corroborate it with faults, process time and a matched change before
attributing any delay to copies, allocation or I/O.

## Compare runs

```sh
make measure NAME=before PAIRS=5
# Build the changed library or compiler and select the new locked inputs.
make measure NAME=after PAIRS=5
make report NAME=change RUNS='after before'
make report-profile NAME=reader RUNS='after before'
```

In **Queries**, select the other Hirsel run under **Compare**. The selector
requires the same host, input manifest, query selection, SQL and answers.
Check the recorded affinity, budgets, toolchain and identities yourself.
This also allows controlled comparisons between worker counts and workspaces.
For a change attribution, hold those constant and interleave runs on one quiet
machine. Run the same focused input again after any change in bottleneck.

Choose **Largest saving** to find where the selected run gained the most
time or traffic. Use **Largest increase** to inspect regressions. Both sort
by the absolute units of the metric, with missing values last. The totals
and counts follow the active filter. Open **Measurements** for either run’s
individual samples. Comparisons tolerate different numbers of repeats.

Use `RUNS='base+base2 candidate+candidate2'` to pool timing repeats. The first
name supplies any profiles and compiler probe. Further names must contain
timings only. Pooling checks the machine, CPU set, settings, complete input
and source manifests, binary, peer, library, queries, lock and answers.
A different build belongs in its own group.

Direct totals sum selected query times **within each pair** and then take
the median. The paired ratio takes the median of within-pair ratios.
Independent run comparisons use the ratio of their medians. A missing
observation never becomes zero. The query timer excludes building and
process startup. Profile times and whole-process counters have other scopes.

The CSV keeps all queries and marks the active filter in `selected`.
Negative `difference` values mean less work or elapsed time for the selected
run. A `comparison_basis` of `paired` reports the median of paired differences.
The value `medians` reports the difference of the two medians. A missing
comparison leaves both fields blank. A zero denominator leaves the ratio
blank but still allows an absolute comparison.

## Consume the evidence

| File | Meaning |
| --- | --- |
| `index.html` | Offline explorer. The first timing table appears while the browser expands the rest of the study. |
| `study.json` | `hirsel.clickbench.study/1` with per-run settings, identities, pairs, diagnostic tables, exact code locations and compiler reports. Use the original JSON for 64-bit counters. |
| `functions.jsonl` | One row per retained function and event, with run, case, image, producer session, verdict, rank, event period and samples. A withheld table has a null rank and site. Supplemental rows carry `+refined` or `+kernel`. Select one pass before aggregating. |
| `hotspots.jsonl` | Optional existing Hirsel discovery format. An empty file is valid when the miner was omitted or no leads qualified. Use the source path and revision with the ID to distinguish repeated observations. |
| `study.sha256` | Digests of those four files. |

In each `runs[].pairs[].rows` array the columns are query ID, Hirsel ns,
DuckDB ns, files, visited groups, skipped groups, logical bytes read,
workers, sort runs, scratch bytes written, scratch bytes read and peak
scratch bytes. The two group counts are disjoint. Logical I/O differs from
device traffic. Whole-process RSS includes costs outside the sort budget.

Use `site.self_total / total_period` for a function's exclusive share.
The direct aggregate sums those exclusive weights across queries and divides
by all retained event periods, including unranked queries and the remainder
outside the top 40. A compiler site and a function can describe the same
samples. Required work, unclaimed periods, inclusive frames and sample
mentions cannot be added as potential savings. The code view follows the
leading **cycle** function. Samples can skid past the expensive instruction.
Inspect session quality, unresolved frames and throttling before using small
differences. Task duration percentiles describe the captured tasks. A handful
of tasks provides little tail evidence.

### Reuse the Hirsel miner

Build the [existing hotspots program](https://github.com/hirsel-lang/hirsellang/tree/main/tools/perf/hotspots)
from a complete matching Hirsel source checkout. Give the Makefile its absolute path.

```sh
(cd "$HIRSEL_SRC" && hirsel build tools/perf/hotspots --frozen --release -o "$PWD/hotspots")
make explain NAME=one HOTSPOTS="$HIRSEL_SRC/hotspots"
make report NAME=one
```

`--observed` selects relevant rows after attribution. The importer refuses
truncated cost or unclaimed-function tables. The miner receives the release
frame receipt and costs for the same image. Only ranked cycle captures supply
leads. Read the underlying `profiles/qN/costs.json` for all selected rows.
`PROF` defaults to `$(HIRSEL) prof`. It can name a matching standalone profiler
launcher when analyzing saved captures with a newer reader.

### Import repeated portable queries

The [portable workload](https://github.com/hirsel-lang/hirsellang/tree/main/tools/perf/portable/workloads/clickbench)
uses its own executable and measured repeat counts. Follow the
[runner instructions](https://github.com/hirsel-lang/hirsellang/tree/main/tools/perf/portable#inspect-every-profiled-row)
to prepare and profile the complete workload. In `work/runs/clickbench/`
record the following immediately before measuring.

```sh
sha256sum hirsel peer hits.parquet duckdb.answers hirsel.answers profile.json > source.sha256
```

Run the prepared runner's `--phase measure --rows clickbench` with the same
settings. Repeat the checksum command into `after.sha256`. Place both manifests,
the profile phase's `profile.json` and the measurement phase's `result.json` in
`target/repeated/` here. These manifests attest to the files at the two checks.
Keep the runner logs alongside them.

```sh
make report NAME=combined RUNS='one' PORTABLE=repeated
```

The importer checks all 86 engine rows, nine metrics, five observations per
metric, the reported medians, matching round counts and counter normalization.
It accepts the runner's `hirsel.perf.profiles/1` sidecar, including gaps and
combined captures. A merged ranking can span more sessions than the last
saved archive. CPU totals for this view distribute each median per-query
counter by its sampled self shares. Portable and direct results stay separate.

## Extend the library

The [evidence module](lib/hirsel.hdata) owns bounded reads, process accounting,
PMU parsing, build comparisons, session checks, exclusive weights, archive
metadata, function exports and HTML packing. It depends only on the standard
library. [ClickBench](clickbench/hirsel.hdata) owns the query and answer
contract, run grouping, portable configuration and interface. A different
workload can reuse the module from its own consumer and supply its own answer
checks. See the [library laws](lib/laws.hirsel) and [workload laws](clickbench/laws.hirsel)
for examples of what to reject.
