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
make profile QUERY=34 NAME=profile-urls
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
make measure HITS='target/hits/hits_*.parquet' THREADS=4 CPU=0,2,4,6 \\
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
| `settings.txt`, `build.sha256` | Input, affinity, limits, binary and dependency identities |
| `samples.csv` | Elapsed nanoseconds for each engine, pair and one-based query ID |
| `*.time` | Whole-process wall time, CPU, peak RSS in KiB and page faults |
| `*.answers`, `*.raw` | Canonical answers and the original timed lines |
| `*.scan.csv` | File visits, row groups, pruning, projected reads, workers and spill I/O |

Q24 can visit a file twice. Byte counts are logical reader and scratch
operations. They do not measure device traffic. One pair is a diagnostic.
Repeat on a quiet machine with the same affinity and inputs for comparisons.

`make profile` checks both profiled answers against DuckDB. It writes separate
CPU and sampled allocation captures, plus `cycles.json`, `instructions.json`
and `memory.json`. Inspect coverage, sample counts and incomplete stacks before
drawing conclusions. Use a larger input when a query finishes too quickly.

```sh
hirsel prof summary target/profile-urls/cpu.hprof
hirsel prof top target/profile-urls/cpu.hprof --event cycles
hirsel prof peak-mem target/profile-urls/memory.hprof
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
