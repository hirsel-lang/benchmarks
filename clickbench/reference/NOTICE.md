# The DuckDB reference

[ClickBench](https://github.com/ClickHouse/ClickBench/tree/6a24dbfc49a683e588ee3603e7fd02dc91509a69)
by ClickHouse and the ClickBench contributors is licensed under
[CC BY-NC-SA 4.0](https://github.com/ClickHouse/ClickBench/blob/6a24dbfc49a683e588ee3603e7fd02dc91509a69/LICENSE).
Its [DuckDB query file](https://raw.githubusercontent.com/ClickHouse/ClickBench/6a24dbfc49a683e588ee3603e7fd02dc91509a69/duckdb/queries.sql)
is an external input. The first line is Q1. The SHA-256 digest is
`274ffe1c4f83baad2fc177bbb6773bbdab0db779faeb2970de8cc531292a5dc6`.
The [peer](../peer.cpp) checks the digest before running any of the file's SQL.
The repository's MIT license does not apply to the ClickBench input. Respect
the [terms](https://creativecommons.org/licenses/by-nc-sa/4.0/) when using or
redistributing that material or adaptations. [DuckDB](https://github.com/duckdb/duckdb)
provides the [MIT-licensed](https://github.com/duckdb/duckdb/blob/8d78114e90a53823803660bf821f6073ac87da8c/LICENSE)
C API. [ClickHouse](https://github.com/ClickHouse/ClickHouse) is a separate
download under the [Apache License 2.0](https://github.com/ClickHouse/ClickHouse/blob/v26.12.14.7-stable/LICENSE).

## Adaptations for exact comparison

This benchmark runs queries on the same flat, non-null Parquet rows as the
Hirsel program. The view reads binary fields as UTF-8. It converts EventDate
from days since 1970-01-01 and EventTime from Unix seconds. The groups in Q19
use the minute of the hour. Q43 truncates the timestamp to a whole minute.
The reader returns dates in days and timestamps in seconds, in UTC.

- The peer replaces each average with its exact numerator. The row count
  supplies its denominator. Q4 adds that count as a second field. Q3, Q10
  and Q31–33 keep the original column order. Q4 needs a signed 128-bit sum.
- Q28–29 count bytes, keep the input regular expression in Q29 and order by
  mean length. For these inputs, integer division of the sum scaled by
  2^64 by the count preserves the exact order. Two distinct ratios with
  positive denominators below 2^32 differ by more than 2^-64. The sum of
  lengths in a group must be below 2^63 bytes.
- Q30 widens the width before addition, and Q36 widens ClientIP before
  subtraction. Intermediate arithmetic cannot wrap a small source field.
- Descending rankings break ties by every group key in projection order,
  ascending. Q18 selects the first ten groups by UserID and SearchPhrase.
  Q24 breaks EventTime ties by all columns in file order. It returns every
  field of each selected row. Q25 breaks EventTime ties by SearchPhrase.
  Duplicate rows stay in the answer. Offsets apply after tie-breaking.
- Integers print in decimal. Strings print in uppercase hexadecimal, one
  pair per input byte, including zero bytes. A null aggregate on an empty
  input prints as `NULL`. Scalar queries Q1–7, Q21 and Q30 separate fields
  with `|`. Other queries put a `|` after every field. A result without
  rows has zero answer bytes.

[clickhouse.sed](../clickhouse.sed) makes the same changes for ClickHouse and
leaves the result in the run's folder. Three spellings differ. Its `.` also
matches a line feed, so Q29 excludes that byte from the rest of the address.
Q24 orders by the tuple of all columns. Q4 widens the sum to 128 bits itself.
ClickHouse needs at least one row in the input, as its aggregates return zero
where DuckDB's return `NULL`.

## Commands

```text
peer [PATH_OR_GLOB [all|QID [THREADS [MEMORY [SPILL [QUERIES]]]]]]
peer answers PATH_OR_GLOB [QUERIES]
peer time PATH_OR_GLOB QID ROUNDS [perf.ctl perf.ack] [QUERIES]
```

Defaults are `target/hits.parquet`, all 43 queries, one DuckDB thread,
`4GB` memory, `64GB` temporary storage and `target/queries.sql`. Quote a
glob so DuckDB can open the files as one relation. Memory and spill limits
apply to DuckDB's buffer manager and temporary directory. They do not bound
whole-process RSS.

The first command prints query ID, elapsed nanoseconds and answer, separated
by spaces. The clock covers SQL planning, Parquet access, computation and
answer formatting. Process startup, opening the database, checking and
adapting the SQL file, creating the view and printing are outside the clock.
The `answers` command omits elapsed time. The `time` command warms one query
once, times repeated executions including exact answer checks and emits
`queries`, `answer` and `kernel_ns` in JSON. With both control paths, the peer
waits for Linux perf to acknowledge enabling and disabling counters around
the measured loop.
