"""Warm in-process cells for Polars, DuckDB and PyArrow.

    python -I peers.py TOOL DATASET OP COMP W WARM ITERS SRC OUT

TOOL is polars, duckdb or pyarrow. OP is full, proj, pred (reads of SRC),
ramwrite (SRC loaded into the engine's own in-memory table before the timer,
then written to OUT) or streamwrite (SRC transcoded to OUT by the engine's
streaming path). Imports, connection setup and preloads happen before the
first timed iteration. Every engine computes the checksums of METHOD.md §4
with its own native expressions: no Arrow export, no Python row loop.

Prints one JSON line: warm_ns, ns, and `sums` for reads.
"""
import datetime
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
M64 = (1 << 64) - 1
TWO32 = 4294967296


def load_ds(name):
    m = json.load(open(os.path.join(HERE, "datasets", "MANIFEST.json")))
    return next(d for d in m["datasets"] if d["name"] == name)


def cell_of(ds, op):
    spec = ds["cells"][op]
    cols = [c["name"] for c in ds["columns"]] if spec["columns"] == "*" else spec["columns"]
    return cols, spec.get("filter") or []


def micros_dt(v):
    return datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(microseconds=v)


def fold(names, row):
    """Combine engine scalars into [n, a, b] triples (a mod 2^64)."""
    out = {}
    for c in names:
        n, a_hi, a_lo, b = (int(row.get(f"{c}#{k}") or 0) for k in ("n", "ahi", "alo", "b"))
        out[c] = [n, (a_hi * TWO32 + a_lo) & M64, b]
    return out


# ---------------------------------------------------------------- polars

def polars_cells(ds, cols, flt):
    import polars as pl
    kinds = {c["name"]: c["kind"] for c in ds["columns"]}
    aggs = [pl.len().alias("rows")]
    for c in cols:
        k, e = kinds[c], pl.col(c)
        aggs.append(e.count().alias(f"{c}#n"))
        if k == "f64":
            bits = e.reinterpret(dtype=pl.UInt64)
            aggs += [(bits // TWO32).sum().alias(f"{c}#alo"), (bits % TWO32).sum().alias(f"{c}#b")]
        elif k in ("text", "blob"):
            b = e.cast(pl.Binary) if k == "text" else e
            aggs += [b.bin.size().cast(pl.UInt64).sum().alias(f"{c}#alo"),
                     b.bin.get(0, null_on_oob=True).cast(pl.UInt64).sum().alias(f"{c}#b")]
        else:
            x = e.cast(pl.Int64)
            hi = x // TWO32
            aggs += [hi.sum().alias(f"{c}#ahi"), (x - hi * TWO32).sum().alias(f"{c}#alo")]
    pred = None
    for c, op, v in flt:
        lit = pl.lit(micros_dt(v), dtype=pl.Datetime("us", "UTC")) if kinds[c] == "micros" else pl.lit(v)
        e = {">=": pl.col(c) >= lit, ">": pl.col(c) > lit, "<": pl.col(c) < lit,
             "<=": pl.col(c) <= lit, "==": pl.col(c) == lit}[op]
        pred = e if pred is None else pred & e
    return aggs, pred


def polars_run(ds, op, comp, src, out, w):
    import polars as pl
    assert pl.thread_pool_size() == w, (pl.thread_pool_size(), w)
    g = ds["group_rows"]
    wkw = dict(compression="zstd", compression_level=3) if comp == "zstd" else dict(compression="uncompressed")
    wkw.update(row_group_size=g, statistics=True)
    if op == "ramwrite":
        df = pl.read_parquet(src)
        return (lambda: df.write_parquet(out, **wkw)), df
    if op == "streamwrite":
        return (lambda: pl.scan_parquet(src).sink_parquet(out, **wkw)), None
    cols, flt = cell_of(ds, op)
    aggs, pred = polars_cells(ds, cols, flt)

    def run():
        lf = pl.scan_parquet(src)
        if pred is not None:
            lf = lf.filter(pred)
        row = lf.select(aggs).collect().row(0, named=True)
        return {"rows": int(row["rows"]), "cols": fold(cols, row)}
    return run, None


# ---------------------------------------------------------------- duckdb

def duck_sql(ds, cols, flt, src):
    kinds = {c["name"]: c["kind"] for c in ds["columns"]}
    sel = ["count(*) AS rows"]
    for c in cols:
        k, q = kinds[c], f'"{c}"'
        sel.append(f'count({q}) AS "{c}#n"')
        if k == "f64":
            bits = f"{q}::BIT::UBIGINT"
            sel += [f'sum({bits} >> 32) AS "{c}#alo"', f'sum({bits} & 4294967295) AS "{c}#b"']
        elif k == "text":
            sel += [f'sum(strlen({q})) AS "{c}#alo"', f"""sum(('0x0' || left(hex({q}[1:1]), 2))::INTEGER) AS "{c}#b\""""]
        elif k == "blob":
            sel += [f'sum(octet_length({q})) AS "{c}#alo"', f"""sum(('0x0' || hex({q}[1:1]))::INTEGER) AS "{c}#b\""""]
        else:
            x = f"epoch_us({q})" if k == "micros" else q
            sel.append(f'sum({x}::HUGEINT) AS "{c}#alo"')
    where = []
    for c, op, v in flt:
        lit = f"TIMESTAMPTZ '{micros_dt(v).isoformat()}'" if kinds[c] == "micros" else str(v)
        where.append(f'"{c}" {"=" if op == "==" else op} {lit}')
    w = f" WHERE {' AND '.join(where)}" if where else ""
    return f"SELECT {', '.join(sel)} FROM read_parquet('{src}'){w}"


def duck_run(ds, op, comp, src, out, w):
    import duckdb
    con = duckdb.connect(config={"threads": w, "preserve_insertion_order": True})
    opts = "COMPRESSION zstd, COMPRESSION_LEVEL 3" if comp == "zstd" else "COMPRESSION uncompressed"
    opts = f"(FORMAT parquet, {opts}, ROW_GROUP_SIZE {ds['group_rows']})"
    if op == "ramwrite":
        con.execute(f"CREATE TABLE t AS SELECT * FROM read_parquet('{src}')")
        return (lambda: con.execute(f"COPY t TO '{out}' {opts}")), con
    if op == "streamwrite":
        return (lambda: con.execute(f"COPY (SELECT * FROM read_parquet('{src}')) TO '{out}' {opts}")), con
    cols, flt = cell_of(ds, op)
    q = duck_sql(ds, cols, flt, src)

    def run():
        cur = con.execute(q)
        names = [d[0] for d in cur.description]
        row = dict(zip(names, cur.fetchone()))
        return {"rows": int(row["rows"]), "cols": fold(cols, row)}
    return run, con


# ---------------------------------------------------------------- pyarrow

def pa_sums(ds, t, cols):
    import pyarrow as pa
    import pyarrow.compute as pc
    kinds = {c["name"]: c["kind"] for c in ds["columns"]}

    def s(x):
        return int(pc.sum(x).as_py() or 0)
    out = {}
    for c in cols:
        k, col = kinds[c], t[c]
        n = len(col) - col.null_count
        if k == "f64":
            bits = pa.chunked_array([ch.view(pa.uint64()) for ch in col.chunks], pa.uint64())
            out[c] = [n, s(pc.shift_right(bits, pa.scalar(32, pa.uint64()))), s(pc.bit_wise_and(bits, pa.scalar(TWO32 - 1, pa.uint64())))]
        elif k in ("text", "blob"):
            b = pc.cast(col, pa.large_binary())
            first = pc.binary_slice(b, 0, 1)
            first = pc.if_else(pc.equal(pc.binary_length(first), 0), pa.scalar(b"\x00"), first)
            first = pa.chunked_array([ch.view(pa.uint8()) for ch in pc.cast(first, pa.binary(1)).chunks], pa.uint8())
            out[c] = [n, s(pc.binary_length(b)), s(pc.cast(first, pa.uint64()))]
        else:
            x = col
            if k == "micros":
                x = pa.chunked_array([ch.view(pa.int64()) for ch in col.chunks], pa.int64())
            out[c] = [n, s(pc.cast(x, pa.int64())) & M64, 0]
    return out


def pa_run(ds, op, comp, src, out, w):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    pa.set_cpu_count(w)
    pa.set_io_thread_count(w)
    g = ds["group_rows"]
    wkw = dict(compression="zstd", compression_level=3) if comp == "zstd" else dict(compression="none")
    if op == "ramwrite":
        t = pq.read_table(src)
        return (lambda: pq.write_table(t, out, row_group_size=g, **wkw)), t
    if op == "streamwrite":
        def stream():
            pf = pq.ParquetFile(src)
            with pq.ParquetWriter(out, pf.schema_arrow, **wkw) as wr:
                for b in pf.iter_batches(batch_size=g, use_threads=True):
                    wr.write_batch(b, row_group_size=g)
        return stream, None
    cols, flt = cell_of(ds, op)
    kinds = {c["name"]: c["kind"] for c in ds["columns"]}
    expr = None
    for c, o, v in flt:
        lit = pa.scalar(v, pa.timestamp("us", tz="UTC")) if kinds[c] == "micros" else v
        f = pc.field(c)
        e = {">=": f >= lit, ">": f > lit, "<": f < lit, "<=": f <= lit, "==": f == lit}[o]
        expr = e if expr is None else expr & e

    def run():
        t = pq.read_table(src, columns=cols, filters=expr, use_threads=True)
        return {"rows": t.num_rows, "cols": pa_sums(ds, t, cols)}
    return run, None


def main():
    tool, name, op, comp, w, warm, iters, src, out = sys.argv[1:10]
    w, warm, iters = int(w), int(warm), int(iters)
    ds = load_ds(name)
    run, keep = {"polars": polars_run, "duckdb": duck_run, "pyarrow": pa_run}[tool](ds, op, comp, src, out, w)
    warm_ns, ns, last = [], [], None
    for k in range(warm + iters):
        t0 = time.perf_counter_ns()
        last = run()
        dt = time.perf_counter_ns() - t0
        (warm_ns if k < warm else ns).append(dt)
    res = {"warm_ns": warm_ns, "ns": ns}
    if op in ("full", "proj", "pred"):
        res["sums"] = last
    del keep
    print(json.dumps(res))


if __name__ == "__main__":
    main()
