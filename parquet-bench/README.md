# parquet-bench

This suite measures Hirsel's Parquet library against arrow-rs, Polars, DuckDB and PyArrow on NYC Taxi, ClickBench `hits` and TPC-H `lineitem` SF1. Each peer runs five operations (`full`, `proj`, `pred`, `ramwrite` and `streamwrite`) under Zstd(3) and Uncompressed. Every read must equal a pinned oracle, and every written file is read back by both PyArrow and Hirsel. [METHOD.md](METHOD.md) holds the rules.

## Layout

| path | role |
|---|---|
| `datasets/MANIFEST.json` | sources, transforms and sha256s; per-cell columns and filters; the pinned oracle sums |
| `tools/fetch.py`, `tools/oracle.py` | download, verify and prepare `data/`; the numpy oracle |
| `tools/build.py` | Hirsel driver (one binary per worker count) and Rust peer; writes `BUILD.json` |
| `tools/run.py` | the matrix: pinned processes, wait4 RSS, read-backs, identity; writes the results JSON |
| `tools/report.py` | Markdown tables and the Hirsel phase split |
| `engines/hirsel/driver.hirsel` | the native Hirsel peer (columnar API) |
| `engines/rust/` | the arrow-rs peer |
| `engines/python/peers.py` | the Polars, DuckDB and PyArrow peers |

The native judge is `target/judge parquet` ([`tools/judge/parquet.hirsel`](../tools/judge/parquet.hirsel)), and the results schema is [`schema/parquet-results.schema.json`](../schema/parquet-results.schema.json). The Hirsel engine and the judge are native Hirsel. The orchestration scripts and the three Python peers are Python, as in the other suites.

## Setup (once per host)

```sh
cd parquet-bench
python3 -m venv .venv && .venv/bin/pip install -r engines/python/requirements.txt
.venv/bin/python -I tools/fetch.py            # about 0.4 GB of sources, 1.1 GB prepared, all sha256-checked
export PARQUET_BENCH_BUILD=~/.cache/parquet-bench-build
python3 tools/build.py                         # hirsel-w{1,2,4,8,16} and pqrs; uses the self-hosted Direct kit, or --hirsel PATH
```

## Hybrid pages

Run on one idle CPU. The page command uses the single-worker file driver and a
separately pinned arrow-rs peer. It leaves the file matrix and its judge unchanged.

```sh
python3 tools/build.py --pages --reuse --out "$PARQUET_BENCH_BUILD"
python3 tools/run.py --pages --build "$PARQUET_BENCH_BUILD" --cpu 4 --out pages.json
```

The four inputs in `datasets/pages.sha256` come from apache/parquet-testing
at `dd09f3582a7aa86ad6cc6d8445972c845b7b9698`. Set `--data` to that checkout's
`data` directory or use the copies in the Parquet library. The extractor reads
decompressed pages in row group, column and page order. Each record in
`pages/{levels,indices,gather}.bin` has four little-endian u32 fields for bit
width, logical count, payload byte length and dictionary word count, followed
by the hybrid payload and any little-endian dictionary words. The mixed-run
and padded-tail cases from the hybrid laws cover widths 1 through 32.

Before timing, the runner compares every definition byte, u32 index and
gathered word with the grammar and arrow-rs. It reconstructs null positions
and dictionary values, including binary, 64-bit and INT96 entries. Only 32-bit
physical dictionary words enter the gather row. The file consumer separately
checks `fold_column_groups_parallel` against `datasets/pages.fold.json` for all
supported columns. These are PyArrow 26.0.1 sums from `tools/oracle.py` with
booleans cast to integers and floats viewed as unsigned words. The file reader
does not support the INT96 timestamp column. Truncated batches and invalid
dictionary indices must fail in separate runs.

Use `--verify-only` for those checks and corpus preparation alone. An optional
`--before PATH` adds a baseline driver to the same checks and rotating sample
order. Each timed process warms up once, then measures `--rounds` passes with
reused destinations. Arrow's `set_data` reloads the first run but can leave
the other run counter set, so its reset includes draining residual padding.
The JSON records raw nanoseconds, build inputs, CPU, per-slice hashes and
verification results. Profile separately using the prepared files.

## Smoke (any host, never publishable)

```sh
python3 tools/run.py --smoke --datasets taxi --workers 4
(cd .. && make -f tools/Makefile build && target/judge parquet < "$PARQUET_BENCH_BUILD"/results/smoke-*.json)   # refuses: smoke; lists any parity failure
```

## Publishable baseline (bb03 only)

```sh
cd /path/to/hirsel-benchmarks/parquet-bench
for w in 1 4 8 16; do python3 tools/run.py --timeout 300 --workers "$w"; done
(cd .. && make -f tools/Makefile build && target/judge parquet < parquet-bench/results/HOST-UTC.json > parquet-bench/results/HOST-UTC.verdict.json)
python3 tools/report.py results/<host>-<utc>.json results/<host>-<utc>.verdict.json
```

Commit a result only when the judge is green, and only from a bb03 run.
