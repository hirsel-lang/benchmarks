"""The parity oracle: per-cell checksums computed with numpy over Arrow buffers.

Every column of a cell yields one triple `[n, a, b]` over the rows the cell
keeps (METHOD.md §4):

- integers and timestamps: n non-null values, a = their sum mod 2^64 (two's
  complement), b = 0;
- doubles: n, a = sum of the high 32 bits of each IEEE bit pattern, b = sum
  of the low 32 bits (exact, order-independent, NaN-safe);
- text and blobs: n, a = sum of byte lengths, b = sum of the first byte of
  every non-empty value.

The pinned values in datasets/MANIFEST.json are computed here from the
in-memory table *before* it is written, so they depend on no Parquet reader
of the prepared files. Peers never call this module.
"""
import numpy as np

M64 = (1 << 64) - 1
OPS = {">=": np.greater_equal, ">": np.greater, "<": np.less, "<=": np.less_equal, "==": np.equal}


def cells(ds):
    allc = [c["name"] for c in ds["columns"]]
    out = {}
    for cell, spec in ds["cells"].items():
        cols = allc if spec["columns"] == "*" else spec["columns"]
        out[cell] = (cols, spec.get("filter") or [])
    return out


def _flat(col):
    return col.combine_chunks() if col.num_chunks != 1 else col.chunk(0)


def _valid(arr):
    if arr.null_count == 0:
        return np.ones(len(arr), dtype=bool)
    return np.asarray(arr.is_valid().to_numpy(zero_copy_only=False), dtype=bool)


def _ints(arr):
    import pyarrow as pa
    if pa.types.is_timestamp(arr.type):
        arr = arr.view(pa.int64())
    return np.asarray(arr.fill_null(0).to_numpy(zero_copy_only=False)).astype(np.int64)


def _bin(arr):
    import pyarrow as pa
    arr = arr.cast(pa.large_binary())
    off = np.frombuffer(arr.buffers()[1], dtype=np.int64)[arr.offset:arr.offset + len(arr) + 1]
    buf = arr.buffers()[2]
    data = np.frombuffer(buf, dtype=np.uint8) if buf is not None and buf.size else np.zeros(0, np.uint8)
    data = np.concatenate([data, np.zeros(1, np.uint8)])
    lens = np.diff(off).astype(np.int64)
    first = np.where(lens > 0, data[np.minimum(off[:-1], len(data) - 1)], 0).astype(np.uint64)
    return lens, first


def mask_of(t, flt):
    keep = np.ones(t.num_rows, dtype=bool)
    for col, op, val in flt:
        arr = _flat(t[col])
        keep &= _valid(arr) & OPS[op](_ints(arr), np.int64(val))
    return keep


def triple(arr, kind, keep):
    v = _valid(arr) & keep
    n = int(v.sum())
    if kind == "f64":
        bits = np.asarray(arr.fill_null(0).to_numpy(zero_copy_only=False)).view(np.uint64)[v]
        return [n, int((bits >> np.uint64(32)).sum(dtype=np.uint64)), int((bits & np.uint64(M64 >> 32)).sum(dtype=np.uint64))]
    if kind in ("text", "blob"):
        lens, first = _bin(arr)
        return [n, int(lens[v].sum()), int(first[v].sum(dtype=np.uint64))]
    if kind == "bool":
        raise SystemExit("bool columns have no checksum rule yet")
    vals = _ints(arr)[v].view(np.uint64)
    return [n, int(vals.sum(dtype=np.uint64)) & M64, 0]


def expected(ds, table):
    kinds = {c["name"]: c["kind"] for c in ds["columns"]}
    out = {}
    for cell, (cols, flt) in cells(ds).items():
        keep = mask_of(table, flt)
        out[cell] = {"rows": int(keep.sum()),
                     "cols": {c: triple(_flat(table[c]), kinds[c], keep) for c in cols}}
    return out
