# Ten ClickBench queries on Parquet

Run `make measure CPU=25` with Hirsel, Make, taskset, a C++17 compiler and the DuckDB C library.
The locked [Parquet package](https://github.com/hirsel-lang/parquet/tree/376a46d4bdc087b37aa645bccdf8fa499798de8a)
and its dependencies need to be available to Hirsel. If using the unpacked
[DuckDB 1.4.3 library](https://github.com/duckdb/duckdb/releases/tag/v1.4.3), set
`CPPFLAGS=-I/path/to/duckdb DUCKDB_LIBS="-L/path/to/duckdb -Wl,-rpath,/path/to/duckdb -lduckdb"`.

[Hirsel](main.hirsel) writes 250,000 deterministic hits in eight Zstd row groups with
five columns, skewed IDs and phrases, missing searches represented by empty strings,
and a mix of matching and nonmatching URLs. Use `make measure HITS=/path/to/hits.parquet`
for a supplied file. Make copies it under `target/`. Both engines query the same file.
The runner expects the ClickBench non-null columns and signed integer widths. It opens
the footer and fetches projected ranges per group. Distinct and group maps still need
memory proportional to cardinality. The configured file cap is 256 GiB.

The [SQL peer](peer.cpp) uses one DuckDB thread and reads binary string columns as text.
IDs below are one-based lines in the [DuckDB query list](https://github.com/ClickHouse/ClickBench/blob/main/duckdb/queries.sql).
This is a subset. Q3 returns the width sum and row count as an exact rational average.
Ties sort by ascending key. Q13 returns the complete phrase bytes as hex. Q20 can
return no rows. Every answer is compared byte for byte in all three pairs.

## Measurements

Median milliseconds from three interleaved pairs on logical CPU 25, shared Intel
Core i9-13900, Linux x86-64. Hirsel `e53f109959` release and DuckDB 1.4.3 with GCC 15.2
`-O3`. Timers cover planning, reading, computation and result formatting. They exclude
fixture creation, process startup, DuckDB connection and view setup, and printing.
The second input is the [first million-row ClickBench shard](https://datasets.clickhouse.com/hits_compatible/athena_partitioned/hits_0.parquet).
The full hits file was not measured.

| Query | Generated Hirsel | DuckDB | Shard Hirsel | DuckDB |
|---|---:|---:|---:|---:|
| 1 Count | 0.114 | 0.673 | 0.470 | 1.779 |
| 2 Count nonzero ad engines | 1.740 | 2.213 | 4.468 | 4.690 |
| 3 Ad sum, count, mean width | 2.102 | 2.003 | 7.896 | 6.878 |
| 5 Distinct users | 10.066 | 8.366 | 21.758 | 14.447 |
| 6 Distinct phrases | 18.228 | 6.747 | 14.404 | 12.424 |
| 8 Hits by nonzero ad engine | 5.107 | 3.149 | 6.347 | 5.771 |
| 13 Top ten nonempty phrases | 16.217 | 9.156 | 13.060 | 17.918 |
| 16 Top ten users | 10.444 | 7.736 | 22.233 | 15.339 |
| 20 One user ID | 1.782 | 1.973 | 4.324 | 2.088 |
| 21 URL LIKE '%google%' | 20.029 | 17.289 | 250.244 | 99.699 |

[Generated answers](results/answers.txt) · [Hashes](results/files.sha256) · [Samples](results/samples.txt)
· [Shard answers](results/shard.txt) · [Shard hashes](results/supplied.sha256) · [Shard samples](results/supplied-samples.txt).
Sample columns are engine, round, query, ns and answer. The saved shard tables show
`<empty>` for the empty Q20 result. Hashes cover the original program output after
removing timings.

The runner counts dictionary IDs before copying phrase bytes, keeps only ten ranked
rows for top-K, and avoids a second buffer copy for single-range reads. A separate
release profile on the shard put Snappy decoding first by self cycles across the ten
queries. Byte moves, map updates and variable-width offset parsing also appeared.
Q21 dominated shard time. The profile did not isolate its costs from the other queries.
