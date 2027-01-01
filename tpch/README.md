# Six TPC-H queries in Hirsel

[Ordinary Hirsel functions](queries.hirsel) answer TPC-H queries 1, 3, 5, 6, 12 and 18
straight from Parquet files with [DataFrame](https://github.com/hirsel-lang/dataframe) and
[Parquet](https://github.com/hirsel-lang/parquet). DuckDB and ClickHouse answer the same
queries over the same files. Together they cover decimal arithmetic, date ranges, joins of up
to six tables and grouping with few and with many groups, which
[ClickBench](../clickbench/) mostly leaves out.

This is not a TPC-H result: it has no power or throughput run, no refresh functions and
16 queries fewer than the benchmark.

## Run

Use Linux x86-64, a recent Hirsel toolchain, GNU Make, curl, tar, taskset, sha256sum and GNU
time. Run from this directory. The first run downloads pinned DuckDB 2.0.1 and ClickHouse
26.12.14.7 into `target/`, and DuckDB's `tpch` extension generates the tables.

```sh
make check
make measure SCALE=10 THREADS=4 CPU=0,2,8,10 NAME=sf10
```

`make check` compares every answer at scale 0.1 with one and four workers. Scale 10 needs
about 3 GB of disk. On a hybrid Intel host, choose one logical CPU on each of four P cores.
`QUERIES`, `ENGINES`, `ROUNDS` and `MEMORY` narrow or change a run.

## What is compared

The SQL is the text from `tpch_queries()` in DuckDB's extension, with the specification's
validation parameters. DuckDB and ClickHouse both run it unchanged, except that query 1 rounds
its three averages to hundredths, because both peers compute them in binary floating point.
Every answer has to match the first engine's byte for byte in every round, or the run stops.

The Hirsel plans are written by hand, while both peers plan from SQL. Two choices need
knowledge that a planner takes from statistics or keys:

- Joins build their index on the smaller side, in an order chosen by hand.
- Query 18 uses that `o_orderkey` is unique, so an order's quantity from the first pass over
  `lineitem` is also the sum it reports. Nothing reads `lineitem` twice.

Timers start before planning and end when the answer is formatted. Process startup and view or
table definitions are outside them. ClickHouse reports whole milliseconds. Files are in the
page cache after the first round. CPU seconds and peak memory are for the whole process.

## Results

Scale 10, 60 million `lineitem` rows, four P cores of an i9-13900, 16 GB limit, median of three
rounds on 1 January 2027 with DataFrame `46a7d96`:

| Query | Hirsel ms | DuckDB ms | ClickHouse ms | Hirsel MiB | DuckDB MiB | ClickHouse MiB |
|---|---:|---:|---:|---:|---:|---:|
| 1, sums over 8 expressions in 4 groups | 511 | **291** | 546 | 44 | 193 | 1406 |
| 3, two joins, top 10 of many groups | 408 | **375** | 531 | 144 | 561 | 2353 |
| 5, five joins | 461 | **350** | 1589 | 70 | 414 | 3942 |
| 6, one filtered sum | **118** | 145 | 163 | 26 | 246 | 727 |
| 12, filter and one join | 277 | **208** | 406 | 50 | 214 | 761 |
| 18, 15 million groups, two joins | 666 | 562 | **504** | 765 | 941 | 1484 |
| Sum | 2441 | **1931** | 3739 | | | |

DuckDB is fastest overall. Hirsel takes 1.26 times as long with the least memory on every
query. Its widest gap is query 1, where no single step dominates the profile: Snappy, gathering
the filtered rows, adding to the group totals and reading dictionary codes take 6 to 10% each.
