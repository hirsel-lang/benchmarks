# All 43 ClickBench queries in Hirsel

[Ordinary Hirsel functions](main.hirsel) query Parquet files directly. The
[DuckDB peer](peer.cpp) evaluates the corresponding
[ClickBench SQL](https://github.com/ClickHouse/ClickBench/blob/6a24dbfc49a683e588ee3603e7fd02dc91509a69/duckdb/queries.sql)
over the same files. We compare every result field, including all 105 columns
of the full input for Q24. [Reference conventions](reference/NOTICE.md) cover
ties, nulls, signed sums, averages, time units, SQL changes and licensing.

## Run a small case

Use Linux x86-64, a recent Hirsel toolchain, GNU Make, a C++17 compiler,
curl, tar, taskset, sha256sum and GNU time. Run from this directory. The first
peer build downloads the pinned query file and DuckDB 2.0.1 shared library
into `target/` and checks [both hashes](reference/inputs.sha256).

```sh
hirsel fetch . --locked
make check
make measure PAIRS=3 NAME=generated
make measure QUERY=34 THREADS=4 CPU=0,2,4,6 WORKSPACE_MIB=1 NAME=urls
make study QUERY=34 NAME=study-urls
```

Choose logical CPUs your process can use. The default is its first allowed
CPU and one worker. Set `HIRSEL` to an absolute path to select a toolchain.
The generated [fixture](fixture.hirsel) contains 250,000 deterministic rows,
28 columns and eight Zstandard row groups. It exercises the query expressions
and their edge cases. Its timings describe only this input.

`make check` runs the package tests and compares all 43 answers against DuckDB
at one and four workers over five generated datasets. It includes an empty
input, a single row, duplicate keys, embedded zero bytes and a 1 MiB sorting
workspace that must spill. It also compares 65,535 rows laid out as one file
and two files with different group sizes.

## Run the full input

```sh
make full-data
make measure HITS='target/hits/hits_*.parquet' THREADS=4 CPU=0,2,4,6 \
  WORKSPACE_MIB=384 DUCKDB_MEMORY=16GB PAIRS=1 NAME=full
```

Only `make full-data` downloads the 100 Snappy Parquet files. It verifies
[every shard](reference/hits.sha256), including any already present. They total
14,737,666,736 bytes, 99,997,497 rows and 325 row groups. Allow free space for
temporary files as well. A quoted glob selects files inside the program's
directory grant. To run just the first million rows, use
`HITS=target/hits/hits_0.parquet`. Supplied inputs must have compatible types,
column order and non-null values for the requested fields.

`WORKSPACE_MIB` controls the sorter's workspace, from 1 to 12,288 MiB, with
64 MiB by default. Parquet decoding, in-flight batches, resident aggregates
and output use additional memory. The Hirsel build declares a 16 GiB root
limit. The sorter allows up to 64 GiB of scratch for a query. DuckDB's
`DUCKDB_MEMORY` controls its buffer manager and defaults to 4GB. It also has
a 64GB temporary storage limit. Neither workspace setting bounds process RSS.
Check the recorded peaks and run counts before calling a run memory-resident.

## Read the results

`make measure` alternates which process runs first on successive pairs. Each
program executes the requested queries once in order. A timer starts before
planning and ends after formatting the answer. Building the native code,
process startup, enumerating input paths, DuckDB connection and view setup,
and printing are outside the query timers. Hirsel uses its normal build cache.
The phase report goes to `target/build.log`. DuckDB plans SQL during execution.
These direct Parquet measurements are separate from loaded-table scores.

The harness requires matching answers within and across pairs. Full runs on
either standard input also check the [canonical answer digests](reference/answers.sha256).
Each run writes under `target/NAME/`. Choose a new name to retain earlier results.

| File | What to inspect |
| --- | --- |
| `settings.txt`, `host.txt` | Host, toolchain, input, affinity and limits |
| `build.sha256`, `source.sha256`, `input.sha256` | Binary, dependency, source and file identities |
| `samples.csv` | Elapsed nanoseconds for each engine, pair and one-based query ID |
| `*.time` | Whole-process wall time, CPU, peak RSS in KiB and page faults |
| `*.answers`, `*.raw` | Canonical answers and the original timed lines |
| `*.scan.csv` | File visits, row groups, pruning, projected reads, workers and spill I/O |

For local library experiments, put path members under the ClickBench workspace.
Timing, capture and the disposable build probe share one source list. It covers
`*.hirsel`, `hirsel.hdata` and `hirsel.lock` below this directory, excluding
`target` and `.git`. This includes nested tests and benchmarks. Published
dependencies are identified by their locked roots. Start a new run after
editing a member so the report can reject mismatched inputs.

Q24 can visit a file twice. Byte counts are logical reader and scratch
operations. They do not measure device traffic. One pair is a diagnostic.
Repeat on a quiet machine with the same affinity and inputs for comparisons.

## Find the cost of a query

`make study` runs the paired comparison, records a first build, a cache hit
and a one-body edit, then collects separate query profiles and writes an
offline explorer. It needs a full Hirsel kit with `hirsel prof costs --observed`,
Linux hardware sampling, and a browser with gzip `DecompressionStream`.
Install Linux perf for process counters. Use P cores on hybrid Intel hosts.

Open `target/study-urls/index.html` and select Q34 to see its measurements,
CPU coverage, sampled allocations, task durations, compiler decisions and
the leading cycle function's source and instructions. Rankings stay empty
where the profiler withholds them. The [profiling guide](../tools/profile/README.md)
describes the machine-readable exports, discovery leads, direct comparisons
between revisions and the separate portable workload.

To profile a measurement later, use the same inputs and settings with
`make profile`, then `make report`. To inspect an archive directly, run
the following commands.

```sh
dir=target/study-urls/profiles/q34
hirsel prof summary "$dir/cpu.hprof"
hirsel prof top "$dir/cpu.hprof" --event cycles
hirsel prof peak-mem "$dir/memory.hprof"
hirsel prof tail "$dir/tasks.hprof"
hirsel prof costs "$dir/cpu.hprof" --observed --limit 1000000 --json > "$dir/cost-review.json"
```

## Where to change an operation

| Query logic | Library work |
| --- | --- |
| [Scans and reductions](main.hirsel), [scalar expressions](scalars.hirsel) | [Parquet](https://github.com/hirsel-lang/parquet) projects columns, prunes groups and delivers parallel batches in order |
| [Counts, sums and distinct keys](frequencies.hirsel) | [DataFrame frequencies](https://github.com/hirsel-lang/dataframe/blob/main/FREQUENCIES.md) combine repeated keys and use [bounded sorting](https://github.com/hirsel-lang/collections/tree/main/spill) |
| [Grouped results](grouped.hirsel), [page filters](pages.hirsel) | [Partial aggregates](https://github.com/hirsel-lang/dataframe/blob/main/PARTIAL.md) merge typed states, including exact distinct sets |
| [First rows](firstrows.hirsel), [mean ranking](means.hirsel) | [DataFrame ranking](https://github.com/hirsel-lang/dataframe/blob/main/RANK.md) selects winners. Q24 revisits cutoff ties and Q28–29 compare exact ratios |

The [lock](hirsel.lock) records the source revisions. Query-specific predicates,
tie rules, formatting and the harness live here. The portable performance suite
imports this same package as `hirsel.ai/hits_bench`.

## Controlled cardinality and skew matrix

`tools/cardinality_sweep.py` plans and runs a reusable matrix that separates
frequency, sort and scan costs hidden by the fixed ClickBench corpus. The safe
planning mode writes a machine-readable `plan.json` without touching inputs.
Execution is explicit and requires pinned Hirsel and DuckDB binaries. A local
Parquet generator can be supplied as a shell template. It receives
`SWEEP_ROWS`, `SWEEP_CARDINALITY`, `SWEEP_ZIPF`, `SWEEP_NULL_RATE`,
`SWEEP_KEY_WIDTH`, `SWEEP_LAYOUT`, `SWEEP_CASE` and `SWEEP_OUTPUT`.

```sh
python3 tools/cardinality_sweep.py --output target/cardinality-plan \
  --rows 100000000 --limit 0

python3 tools/cardinality_sweep.py --execute \
  --hirsel target/hirsel --duckdb target/duckdb \
  --generator-template 'my-pinned-generator --output {output}' \
  --output target/cardinality-full --pairs 5 --workers 4 \
  --workspace-mib 384
```

The default matrix is 360 cases over cardinalities `1,8,128,2048,1M`, Zipf
exponents `0,0.5,0.99,1.5`, null rates `0,1%,20%`, key widths `4B,16B,64B`
and ordered or shuffled layout. Queries Q9, Q10, Q19, Q33, Q34, Q35 plus Q8
and Q23 controls run with exact answer parity. `receipt.json` and
`results.jsonl` retain input digests, `/usr/bin/time -v` CPU/RSS/page-fault
metrics and Hirsel scan counters. Use `--limit` for a bounded smoke before
allocating the full matrix.
