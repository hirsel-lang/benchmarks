"""Fetch, verify and prepare the parquet-bench datasets.

    .venv/bin/python -I tools/fetch.py [--data DIR] [--only NAME ...] [--pin]

Every source download is checked against the sha256 in datasets/MANIFEST.json
before anything reads it. Each prepared file (`<name>-zstd.parquet`,
`<name>-plain.parquet`) is produced by one pinned PyArrow writer from a fixed
transform of the source and must match its pinned sha256 too, so every host
measures byte-identical inputs. `--pin` records the prepared digests, the
column list and the oracle checksums instead of checking them (maintainers
only; it refuses to run with a peer version other than the manifest's).
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(HERE, "datasets", "MANIFEST.json")
sys.path.insert(0, os.path.join(HERE, "tools"))
import oracle  # noqa: E402


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def download(url, path, want):
    if os.path.exists(path) and sha256(path) == want:
        return
    tmp = path + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "parquet-bench-fetch"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while b := r.read(1 << 22):
            f.write(b)
    got = sha256(tmp)
    if got != want:
        os.remove(tmp)
        raise SystemExit(f"{url}: sha256 {got} != pinned {want}")
    os.replace(tmp, path)


def snake(name):
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name)
    return s.lower()


def prep_taxi(src):
    import pyarrow as pa
    import pyarrow.parquet as pq
    t = pq.read_table(src)
    cols, fields = [], []
    for f, c in zip(t.schema, t.columns):
        name = {"VendorID": "vendor_id", "RatecodeID": "ratecode_id", "PULocationID": "pu_location_id",
                "DOLocationID": "do_location_id", "Airport_fee": "airport_fee"}.get(f.name, f.name)
        if pa.types.is_timestamp(f.type):
            c = c.cast(pa.timestamp("us", tz="UTC"))
        cols.append(c)
        fields.append(pa.field(name, c.type, nullable=True))
    return pa.Table.from_arrays(cols, schema=pa.schema(fields))


def prep_hits(src):
    import pyarrow as pa
    import pyarrow.parquet as pq
    t = pq.read_table(src)
    return t.rename_columns([snake(n) for n in t.column_names])


TPCH_SQL = """
SELECT l_orderkey, l_partkey, l_suppkey, l_linenumber,
       (l_quantity * 100)::BIGINT AS l_quantity,
       (l_extendedprice * 100)::BIGINT AS l_extendedprice,
       (l_discount * 100)::BIGINT AS l_discount,
       (l_tax * 100)::BIGINT AS l_tax,
       l_returnflag, l_linestatus,
       date_diff('day', DATE '1970-01-01', l_shipdate)::INTEGER AS l_shipdate,
       date_diff('day', DATE '1970-01-01', l_commitdate)::INTEGER AS l_commitdate,
       date_diff('day', DATE '1970-01-01', l_receiptdate)::INTEGER AS l_receiptdate,
       l_shipinstruct, l_shipmode, l_comment
FROM lineitem ORDER BY l_orderkey, l_linenumber
"""


def prep_lineitem(sf):
    import duckdb
    import pyarrow as pa
    con = duckdb.connect(config={"threads": 1})
    con.execute("INSTALL tpch; LOAD tpch")
    con.execute(f"CALL dbgen(sf={sf})")
    t = con.execute(TPCH_SQL).to_arrow_table()
    if hasattr(t, "read_all"):
        t = t.read_all()
    fields = [pa.field(f.name, pa.string() if pa.types.is_large_string(f.type) else f.type, nullable=False)
              for f in t.schema]
    cols = [c.cast(f.type) for c, f in zip(t.columns, fields)]
    return pa.Table.from_arrays(cols, schema=pa.schema(fields))


def write(t, path, comp, group_rows):
    import pyarrow.parquet as pq
    kw = dict(compression="zstd", compression_level=3) if comp == "zstd" else dict(compression="none")
    pq.write_table(t, path, row_group_size=group_rows, use_dictionary=True, write_statistics=True,
                   data_page_version="1.0", **kw)


def kind_of(f):
    import pyarrow as pa
    t = f.type
    if pa.types.is_timestamp(t):
        return "micros"
    if pa.types.is_boolean(t):
        return "bool"
    if pa.types.is_integer(t):
        return ("int" if pa.types.is_signed_integer(t) else "uint") + str(t.bit_width)
    if pa.types.is_float64(t):
        return "f64"
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "text"
    if pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return "blob"
    raise SystemExit(f"{f.name}: unsupported type {t}")


def peer_versions():
    import duckdb
    import pyarrow
    return {"pyarrow": pyarrow.__version__, "duckdb": duckdb.__version__}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.environ.get("PARQUET_BENCH_DATA", os.path.join(HERE, "data")))
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--pin", action="store_true")
    a = ap.parse_args()
    m = json.load(open(MANIFEST))
    if peer_versions() != m["prepare_with"]:
        raise SystemExit(f"prepare needs {m['prepare_with']}, have {peer_versions()}")
    os.makedirs(os.path.join(a.data, "src"), exist_ok=True)
    for ds in m["datasets"]:
        name = ds["name"]
        if a.only and name not in a.only:
            continue
        src = ds["source"]
        if "url" in src:
            sp = os.path.join(a.data, "src", src["file"])
            download(src["url"], sp, src["sha256"])
            t = {"taxi": prep_taxi, "hits": prep_hits}[name](sp)
        else:
            t = prep_lineitem(src["dbgen_sf"])
        if t.num_rows != ds["rows"]:
            raise SystemExit(f"{name}: {t.num_rows} rows, pinned {ds['rows']}")
        cols = [{"name": f.name, "kind": kind_of(f), "nullable": f.nullable} for f in t.schema]
        for comp in ("zstd", "plain"):
            out = os.path.join(a.data, f"{name}-{comp}.parquet")
            if not (os.path.exists(out) and not a.pin and sha256(out) == ds["prepared"][comp]["sha256"]):
                write(t, out + ".part", comp, ds["group_rows"])
                os.replace(out + ".part", out)
            got = sha256(out)
            if a.pin:
                ds["prepared"][comp] = {"sha256": got, "bytes": os.path.getsize(out)}
            elif got != ds["prepared"][comp]["sha256"]:
                raise SystemExit(f"{out}: sha256 {got} != pinned {ds['prepared'][comp]['sha256']}")
        if a.pin:
            ds["columns"] = cols
            ds["oracle"] = oracle.expected(ds, t)
        elif cols != ds["columns"]:
            raise SystemExit(f"{name}: prepared schema differs from the manifest")
        print(f"{name}: ok ({t.num_rows} rows)")
        del t
    if a.pin:
        with open(MANIFEST, "w") as f:
            json.dump(m, f, indent=1)
            f.write("\n")


if __name__ == "__main__":
    main()
