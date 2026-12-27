# parquet-bench method

parquet-bench measures Hirsel's Parquet library ([hirsel-parquet](hirsel-parquet)) against four peers on three public datasets. Every peer reads the same files and computes the same checksums. Every file a peer writes is read back by two independent readers. A run is publishable only when it ran on bb03 and the native judge (`target/judge parquet`) accepts every cell.

## 1. Datasets

`tools/fetch.py` downloads each source, checks its sha256 against [`datasets/MANIFEST.json`](datasets/MANIFEST.json), applies a fixed transform and writes two prepared files with one pinned PyArrow writer: `<name>-zstd.parquet` (Zstd level 3) and `<name>-plain.parquet` (Uncompressed). Both prepared files must match their pinned sha256, so every host measures byte-identical inputs. The files live in the gitignored `data/` directory.

| name | source | rows | columns | row group | transform |
|---|---|---:|---:|---:|---|
| `taxi` | NYC TLC Yellow Taxi 2024-01 | 2,964,624 | 19 | 131,072 | snake_case names; timestamps re-tagged UTC (same microseconds); source order |
| `hits` | ClickBench `hits_0.parquet` (the first of the 100 partitions: a deterministic 1M-row slice) | 1,000,000 | 105 | 65,536 | snake_case names; types, nulls and order kept; strings stay binary |
| `lineitem` | TPC-H `lineitem` SF1 from DuckDB `dbgen(sf=1)` | 6,001,215 | 16 | 131,072 | DECIMAL(15,2) as BIGINT hundredths; DATE as INTEGER days; ordered by `l_orderkey, l_linenumber`; all columns required |

## 2. Peers

All peers run warm and in process. Hirsel and arrow-rs both include footer reads, projection and predicate planning, group selection, decoding and aggregation in every timed read. Hirsel opens worker pools before the loop. Arrow-rs starts scoped threads inside each parallel read. For Hirsel and arrow-rs writes the untimed readback also checks column order and each output group against the source in order. Imports, connections and preloads happen before the first timed iteration.

| peer | version | reads | `ramwrite` | `streamwrite` |
|---|---|---|---|---|
| `hirsel` | hirsel-parquet at the commit in BUILD.json, `--release`, `build.workers=W` | `fold_column_groups_parallel`; the plan's filter gives each group's row mask | `pool_write_columns_stream_parallel` from shared batches | `write_column_groups_parallel`; each worker decodes one source group and re-encodes it |
| `rust` | arrow-rs `parquet` crate (Cargo.lock) | kept row groups split over W threads, one reader each | parallel group encoding from preloaded RecordBatches | serial input decode and parallel group encoding in bounded waves |
| `polars` | 2.2.0 (`POLARS_MAX_THREADS=W`) | `scan_parquet` → filter → aggregate | `DataFrame.write_parquet` | `scan_parquet().sink_parquet()` |
| `duckdb` | 2.0.1 (`threads=W`) | SQL over `read_parquet` | `COPY t TO` from a table | `COPY (SELECT * FROM read_parquet) TO` |
| `pyarrow` | 26.0.1 (`set_cpu_count(W)`) | `read_table(columns, filters)` + compute | `write_table` | `ParquetWriter.write_batch` over `iter_batches` |

`tools/build.py` builds Hirsel from the hirsel-parquet commit (via `git archive`, never the working tree), packs the library, and stages the driver as a consumer of that archive. It builds one executable per worker count, since `build.workers` is fixed at build time, and records every binary's sha256 in `BUILD.json`.

Python peers are pinned in [`engines/python/requirements.txt`](engines/python/requirements.txt) and run with `-I` from `.venv/`.

## 3. Operations

Each operation runs under both compressions: `zstd` (Zstd level 3) and `plain` (Uncompressed).

- `full`: every column of every row.
- `proj`: four columns (`taxi`: pickup time, distance, fare, total; `hits`: counter_id, event_date, url, search_phrase; `lineitem`: the TPC-H Q6 columns).
- `pred`: a filter. `taxi` keeps `tpep_pickup_datetime >= 2024-01-25` (707,377 rows) and returns every column. `hits` keeps `counter_id == 62` (413,825 rows) and returns every column. `lineitem` is the TPC-H Q6 filter over the Q6 columns (114,160 rows). The `lineitem` file is ordered by order key, so Q6's ship-date range cannot prune row groups for any peer.
- `ramwrite`: decode the zstd prepared file into the engine's own in-memory table before the timer, then time writing it to `out.parquet` with the cell's compression and the dataset's row-group size. Hirsel shares decoded column batches before timing when all nonfinal batches end on output group boundaries. Otherwise it concatenates and rebases them before sharing the table.
- `streamwrite`: time transcoding the zstd prepared file into `out.parquet`.

Reads of compression C read the C prepared file. Writes always read the zstd prepared file.

**Disclosed difference.** In `streamwrite`, Hirsel reads the compressed source fully into memory inside the timer before the parallel writer starts. The writer's `fill` callback cannot perform I/O, so it decodes from those bytes. The other peers stream from the file. Each Hirsel worker decodes one column at a time into the group's writer input.

## 4. Checksums and parity

Each column of a read cell yields a triple `[n, a, b]` over the rows the cell keeps:

- integers and timestamps: n = non-null count; a = sum mod 2^64 (two's complement); b = 0;
- doubles: n; a = sum of the high 32 bits of each IEEE-754 bit pattern; b = sum of the low 32 bits. These sums are exact, independent of order and NaN-safe;
- text and blobs: n; a = sum of byte lengths; b = sum of the first byte of every non-empty value.

Every engine computes the triples with its own native code: SQL or expressions for DuckDB, Polars and PyArrow, and the decoded buffers for Rust and Hirsel. No engine exports through Arrow and none uses a Python row loop. The oracle ([`tools/oracle.py`](tools/oracle.py)) computes the same triples with numpy from the in-memory table *before* `fetch.py` writes it, so it depends on no Parquet reader. Its values are pinned in the MANIFEST.

A read cell is at parity when its row count and every column triple equal the oracle exactly. Every written `out.parquet` is read back twice: by the PyArrow oracle and by Hirsel's `read full`. Both read-backs must equal the oracle's `full` cell.

## 5. Measurement

- Each cell is one fresh process pinned with `taskset -c` to the CPU set for its worker count W. On bb03 the CPU sets are `1: 2`, `2: 2,8`, `4: 0,2,8,10`, `8: 0,2,8,10,16-19` and `16: 0,2,8,10,16-27`. On other hosts each set is the first W allowed CPUs, and the run records the set used.
- A cell runs `--warm` untimed iterations (at least 1) and `--iters` timed iterations (at least 7). Each iteration is timed with a monotonic clock in process and recorded in nanoseconds.
- Statistics are computed from the raw samples in milliseconds: median, p25, p75, IQR, p95 and max, using linear interpolation between closest ranks.
- Peak RSS is `ru_maxrss` from `wait4` on the cell process. It covers the preload for `ramwrite`.
- Hirsel phase split, from the same driver:
  - `rmem`: decode the preloaded file bytes, no I/O;
  - `fetch`: `read_at` of the planned column ranges only, no decode;
  - `wmem`: encode the preloaded table into memory, no file I/O.

## 6. Identity and the judge

`tools/run.py` records the following identity:

- host, kernel, `lscpu` and its CPU topology;
- CPU sets, SMT state and each CPU's governor;
- load average at start, at end and per cell;
- the bench commit and whether its tree is dirty;
- `BUILD.json`;
- every binary re-hashed against its build hash;
- every prepared dataset re-hashed against the MANIFEST;
- Python package versions.

A run is publishable only when it is not `--smoke` and all of the following hold:

- the host is not `turbo2-sam`;
- no binary has changed since its build.

`run.py` refuses to start a non-smoke run that fails any of these. Smoke results go to the build directory, never to `results/`.

The host is shared. The peers of a cell run back to back on the same CPUs, and each row records the load average it started under.

`target/judge parquet < RESULTS.json` (native Hirsel: [`tools/judge/parquet.hirsel`](../tools/judge/parquet.hirsel)) re-checks all of this and demands the complete 3 dataset × 2 compression × 5 op × 5 peer × W matrix plus the Hirsel phase cells. It recomputes every statistic from the samples and compares every sum to the MANIFEST as exact u64s. It is green only when every cell passes.

## 7. Known limits (hirsel-parquet 73693e57)

- The timing host is shared. Each result records its load, and a difference smaller than the spread of its samples is inconclusive.
- Uncompressed output size for `taxi`, measured at 97b89b76:

  | writer | size |
  |---|---:|
  | Hirsel | 290 MB |
  | Polars | 283 MB |
  | DuckDB | 84 MB |
  | arrow-rs | 71 MB |
  | PyArrow | 71 MB |

  Hirsel's plain writer does not dictionary-encode. The read-backs judge parity, not size.
