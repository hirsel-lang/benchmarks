# Query a durable Store.Log through Parquet

This application records 3,811 sales in a disposable Store. It publishes the
log in batches, queries a pinned archive during compaction, closes and reopens
the Store, appends more sales and retries publication. [The query](main.hirsel)
is Hirsel code. [DuckDB](oracle.sql) independently reconstructs the events and
checks the answers and final files.

## Reproduce

Use a recent Hirsel toolchain with Store.LogSeq, GNU Make, GNU time and the
[DuckDB 2.0.1 CLI](https://github.com/duckdb/duckdb/releases/tag/v2.0.1).
Run from this directory. Use absolute paths for `HIRSEL` and `DUCKDB` if
the programs are outside PATH.

```sh
hirsel fetch . --locked
make check
make profile
```

Each invocation creates its own directory below `target/`, prints the path and
leaves the archive there. `result.csv` contains one row per channel at each
observation. `oracle.csv` must report 15 answers, seven files, 3,811 unique
sequences from 0 to 3,810 and zero errors. DuckDB fails the command on a
difference in either direction, including duplicate or missing rows.

| Observation | Published rows | Files | Read guarantee |
| --- | ---: | ---: | --- |
| initial | 2,573 | 6 | All initial commits reached the archive |
| compact | 2,573 | 4 | One new part replaces three contiguous parts |
| retained | 2,573 | 6 | Existing handles still read the old generation after collection |
| prefix | 3,082 | 5 | The partial publication ends at the recorded cursor |
| resumed | 3,811 | 7 | A retry leaves the catalog unchanged and the archive can stand alone |

The program pins the catalog through
[log_parquet](https://github.com/hirsel-lang/durable/tree/2caf4b621884610f15caf109eb4ce8b449238fc6/log_parquet).
It checks the sequence of every input row and feeds each verified row group
to [DataFrame](https://github.com/hirsel-lang/dataframe/blob/e143e56b887c4c729a804980ffc3a70271ff041e/PARTIAL.md).
A merged partial computes sales, distinct buyers, gross cents, discount count
and discount cents. The exact distinct sets grow with the number of buyers.

Only the checker reads the final archive by glob, after collection and writer
shutdown. An active writer can leave older or unpublished files beside the
current generation. Use the pinned part handles for live reads.

## Measure

`make check` records whole-process CPU, wall time, peak RSS and file I/O in
`process.time`. It includes opening, syncing, compacting and querying.
`make profile` uses the task recorder and saves `sales.hprof` and
`tasks.json`. Both runs apply the same external check. Use the separate
[projection benchmark](https://github.com/hirsel-lang/durable/tree/2caf4b621884610f15caf109eb4ce8b449238fc6/log_parquet/bench)
for publication throughput or the
[ClickBench suite](../clickbench/) for analytical throughput.

The default source root is this directory. To include lines from the linked
packages on Linux, use a Hirsel profiler with debug bundle support. Generate
the bundle from the same package and compiler used for the executable.

```sh
hirsel debug bundle . --frozen --out target/sales.hdb
make profile SOURCES=target/sales.hdb
```

A matching source bundle supplies file contents for resolved frames. Check
the quality report for lost samples and truncated stacks separately.
