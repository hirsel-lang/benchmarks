"""Run the parquet-bench matrix and write one results document.

    python3 tools/run.py [--build DIR] [--datasets taxi hits lineitem]
                         [--peers hirsel rust polars duckdb pyarrow]
                         [--ops full proj pred ramwrite streamwrite]
                         [--comps zstd plain] [--workers 1 2 4 8 16]
                         [--warm 1] [--iters 7] [--timeout 900]
                         [--smoke] [--out FILE]

Each cell is one fresh process pinned with taskset to the CPU set for its
worker count. It runs WARM untimed and ITERS timed iterations in process and
reports every iteration's nanoseconds; peak RSS comes from wait4. Reads record
their METHOD.md §4 sums; every written file is read back by the PyArrow oracle
and by Hirsel's `read full`, and both sums are recorded. The native judge
(`target/judge parquet < FILE`) decides parity against the MANIFEST oracle and
recomputes every statistic. Hirsel also runs phase cells: `rmem` (decode
without I/O), `fetch` (I/O only) and `wmem` (encode without I/O).

The peers of a cell run back to back, and each row records the load average it started
under. Without --smoke the run is a publishable baseline and is refused on turbo2-sam or
when a binary changed since its build.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(HERE)
DEFAULT_BUILD = os.environ.get("PARQUET_BENCH_BUILD", os.path.expanduser("~/.cache/parquet-bench-build"))
VENV_PY = os.path.join(HERE, ".venv", "bin", "python")
M64 = 1 << 64
READS = ("full", "proj", "pred")
WRITES = ("ramwrite", "streamwrite")
PEERS = ("hirsel", "rust", "polars", "duckdb", "pyarrow")
REFUSED_HOSTS = ("turbo2-sam",)
LOAD_GATE = 0.25
# bb03: one SMT sibling per physical core first, then whole cores of the second CCD.
BB03_CPUS = {1: "2", 2: "2,8", 4: "0,2,8,10", 8: "0,2,8,10,16-19", 16: "0,2,8,10,16-27"}
FILTER_OPS = {">=": "Ge", ">": "Gt", "<": "Lt", "<=": "Le", "==": "Eq"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def out_of(argv, **kw):
    try:
        return subprocess.run(argv, capture_output=True, text=True, **kw).stdout.strip()
    except OSError as e:
        return f"unavailable: {e}"


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def loadavg():
    return [float(x) for x in open("/proc/loadavg").read().split()[:3]]


# ------------------------------------------------------------------ CPUs

def expand(mask):
    cpus = []
    for part in mask.split(","):
        a, _, b = part.partition("-")
        cpus += range(int(a), int(b or a) + 1)
    return cpus


def cpu_mask(host, w):
    if host.startswith(("bb03", "bazelbox-03")):
        return BB03_CPUS[w]
    allowed = sorted(os.sched_getaffinity(0))
    if w > len(allowed):
        raise SystemExit(f"w={w} exceeds the {len(allowed)} CPUs this process may use")
    return ",".join(map(str, allowed[:w]))


def governors(cpus):
    seen = {}
    for c in cpus:
        try:
            g = open(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_governor").read().strip()
        except OSError:
            g = "unavailable"
        seen.setdefault(g, []).append(c)
    return seen


# --------------------------------------------------------------- process

def run_pinned(argv, cwd, mask, env, timeout):
    """Run argv under taskset; return (rc, stdout, stderr, peak RSS MiB, timed_out)."""
    o, e = os.path.join(cwd, "stdout.txt"), os.path.join(cwd, "stderr.txt")
    with open(o, "w") as fo, open(e, "w") as fe:
        p = subprocess.Popen(["taskset", "-c", mask] + argv, cwd=cwd, env=env, stdout=fo, stderr=fe)
        deadline, timed_out = time.monotonic() + timeout, False
        while True:
            pid, status, ru = os.wait4(p.pid, os.WNOHANG)
            if pid:
                break
            if time.monotonic() > deadline:
                p.kill()
                pid, status, ru = os.wait4(p.pid, 0)
                timed_out = True
                break
            time.sleep(0.02)
        p.returncode = os.waitstatus_to_exitcode(status)
    return p.returncode, open(o).read(), open(e).read(), ru.ru_maxrss / 1024, timed_out


def stats(ns):
    xs = sorted(x / 1e6 for x in ns)
    def q(p):
        k = (len(xs) - 1) * p
        lo = int(k)
        hi = min(lo + 1, len(xs) - 1)
        return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)
    return {"median_ms": q(0.5), "p25_ms": q(0.25), "p75_ms": q(0.75), "iqr_ms": q(0.75) - q(0.25),
            "p95_ms": q(0.95), "max_ms": xs[-1]}


def norm(sums):
    """Canonical sums: `a` reduced mod 2^64 (engines may report it signed or wide)."""
    return {"rows": int(sums["rows"]),
            "cols": {k: [int(v[0]), int(v[1]) % M64, int(v[2])] for k, v in sums["cols"].items()}}


# ---------------------------------------------------------------- engines

class Bench:
    def __init__(self, a, build, manifest):
        self.a, self.build, self.manifest = a, build, manifest
        self.host = socket.gethostname()
        self.work = os.path.join(a.build, "work")

    def ds(self, name):
        return next(d for d in self.manifest["datasets"] if d["name"] == name)

    def prepared(self, name, comp):
        return os.path.join(HERE, "data", f"{name}-{comp}.parquet")

    def env(self, w):
        return dict(os.environ, POLARS_MAX_THREADS=str(w), RAYON_NUM_THREADS=str(w),
                    OMP_NUM_THREADS=str(w), PYTHONHASHSEED="0")

    def cell_dir(self, *parts):
        d = os.path.join(self.work, *parts)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        return d

    def hirsel_mode(self, ds, op, comp, w, warm, iters, src, cell):
        c = ds["cells"][cell]
        kinds = {x["name"]: x["kind"] for x in ds["columns"]}
        lines = [f"{op} {comp} {w} {warm} {iters} {src} {ds['group_rows']}",
                 "cols " + ("*" if c["columns"] == "*" else " ".join(c["columns"]))]
        for n, o, v in c.get("filter") or []:
            lines.append(f"filter {n} {FILTER_OPS[o]} {'U' if kinds[n].startswith('uint') else 'S'} {v}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def hirsel_parse(out):
        warm, ns, last = [], [], ""
        for line in out.splitlines():
            if line.startswith("warm_ns="):
                warm.append(int(line[8:]))
            elif line.startswith("ns="):
                ns.append(int(line[3:]))
            elif line.strip():
                last = line.strip()
        res = {"warm_ns": warm, "ns": ns}
        toks = last.split()
        if toks and toks[0].startswith("rows="):
            cols = {}
            for t in toks[1:]:
                k, v = t.rsplit("=", 1)
                cols[k] = [int(x) for x in v.split(",")]
            res["sums"] = {"rows": int(toks[0][5:]), "cols": cols}
        elif toks:
            k, _, v = toks[0].partition("=")
            res[k] = int(v)
        return res

    def hirsel(self, d, ds, op, comp, w, warm, iters, cell=None, src=None):
        """One Hirsel process in d. `op` is a driver op; reads take `cell`."""
        if src is None:
            src = f"in-{comp}.parquet"
            os.link(self.prepared(ds["name"], comp), os.path.join(d, src))
        exe = self.build["hirsel"]["binaries"][f"w{w}"]["path"]
        open(os.path.join(d, "mode.txt"), "w").write(
            self.hirsel_mode(ds, op, comp, w, warm, iters, src, cell or "full"))
        rc, out, err, rss, to = run_pinned([exe], d, cpu_mask(self.host, w), self.env(w), self.a.timeout)
        fault = os.path.join(d, "fault.txt")
        if rc or to:
            why = open(fault).read().strip() if os.path.exists(fault) else err.strip()[-400:]
            return None, rss, ("timeout" if to else f"rc={rc} {why}")
        return self.hirsel_parse(out), rss, None

    def peer(self, d, peer, ds, op, comp, w, warm, iters):
        """One cell of a non-Hirsel peer; reads use the comp's prepared file,
        writes transcode the zstd prepared file into out.parquet."""
        src = self.prepared(ds["name"], comp if op in READS else "zstd")
        out = os.path.join(d, "out.parquet")
        tail = [ds["name"], op, comp, str(w), str(warm), str(iters), src, out]
        if peer == "rust":
            argv = [self.build["rust"]["path"]] + tail + [os.path.join(HERE, "datasets", "MANIFEST.json")]
        else:
            argv = [VENV_PY, "-I", os.path.join(HERE, "engines", "python", "peers.py"), peer] + tail
        rc, so, err, rss, to = run_pinned(argv, d, cpu_mask(self.host, w), self.env(w), self.a.timeout)
        if rc or to:
            return None, rss, ("timeout" if to else f"rc={rc} {err.strip()[-400:]}")
        return json.loads(so.strip().splitlines()[-1]), rss, None

    def cross_read(self, d, ds, w, peer):
        """Both oracles' `full` sums of d/out.parquet, plus its row-group count."""
        out = os.path.join(d, "out.parquet")
        code = """
import sys, json
sys.path.insert(0, sys.argv[1])
import oracle, pyarrow.parquet as pq
ds = next(x for x in json.load(open(sys.argv[2]))["datasets"] if x["name"] == sys.argv[3])
t = pq.read_table(sys.argv[4])
out = pq.ParquetFile(sys.argv[4])
result = {"sums": oracle.expected(ds, t)["full"], "groups": out.num_row_groups}
if sys.argv[5]:
    source = pq.ParquetFile(sys.argv[5])
    result["ordered_columns"] = source.schema_arrow.names == t.column_names
    def matches(i):
        original = source.read_row_group(i)
        if out.metadata.row_group(i).num_rows != original.num_rows:
            return False
        group = t.slice(i * ds["group_rows"], original.num_rows)
        return all(a.equals(b.cast(a.type)) for a, b in zip(original.columns, group.columns))
    result["ordered_groups"] = (result["ordered_columns"] and source.num_row_groups == out.num_row_groups
                                and all(matches(i) for i in range(out.num_row_groups)))
print(json.dumps(result))
"""
        p = subprocess.run([VENV_PY, "-I", "-c", code, os.path.join(HERE, "tools"),
                            os.path.join(HERE, "datasets", "MANIFEST.json"), ds["name"], out,
                            self.prepared(ds["name"], "zstd") if peer in ("hirsel", "rust") else ""],
                           capture_output=True, text=True)
        res = {"bytes": os.path.getsize(out)}
        if p.returncode:
            res["pyarrow_error"] = p.stderr.strip()[-400:]
        else:
            got = json.loads(p.stdout)
            res["pyarrow_sums"] = norm(got.pop("sums"))
            res.update(got)
        r = self.cell_dir(*os.path.relpath(d, self.work).split(os.sep)[:-1], "xread")
        os.link(out, os.path.join(r, "out.parquet"))
        h, _, err = self.hirsel(r, ds, "read", "zstd", w, 0, 1, cell="full", src="out.parquet")
        if err:
            res["hirsel_error"] = err
        else:
            res["hirsel_sums"] = norm(h["sums"])
        shutil.rmtree(r)
        return res


# ---------------------------------------------------------------- identity

def identity(a, build, host, masks):
    pkgs = out_of([VENV_PY, "-I", "-c", "import json, polars, duckdb, pyarrow, numpy, sys; print(json.dumps("
                   "{'python': sys.version.split()[0], 'polars': polars.__version__, 'duckdb': duckdb.__version__,"
                   " 'pyarrow': pyarrow.__version__, 'numpy': numpy.__version__}))"])
    bins = {}
    for k, b in build.get("hirsel", {}).get("binaries", {}).items():
        bins[f"hirsel-{k}"] = {"path": b["path"], "sha256": sha256(b["path"]), "built_sha256": b["sha256"]}
    if "rust" in build:
        bins["rust"] = {"path": build["rust"]["path"], "sha256": sha256(build["rust"]["path"]),
                        "built_sha256": build["rust"]["sha256"]}
    all_cpus = sorted({c for m in masks.values() for c in expand(m)})
    return {
        "host": host,
        "kernel": out_of(["uname", "-srvm"]),
        "lscpu": out_of(["lscpu"]),
        "topology": out_of(["lscpu", "-p=CPU,CORE,SOCKET,NODE,CACHE"]),
        "cpu_masks": {str(w): m for w, m in masks.items()},
        "governors": governors(all_cpus),
        "smt_active": out_of(["cat", "/sys/devices/system/cpu/smt/active"]),
        "loadavg_start": loadavg(),
        "bench_commit": out_of(["git", "-C", REPO, "rev-parse", "HEAD"]),
        "bench_dirty": bool(out_of(["git", "-C", REPO, "status", "--porcelain", "--", "parquet-bench"])),
        "build": build,
        "binaries": bins,
        "python_packages": json.loads(pkgs) if pkgs.startswith("{") else pkgs,
        "started": now(),
    }


def refusals(ident):
    why = []
    if ident["host"] in REFUSED_HOSTS:
        why.append(f"host {ident['host']} is not a benchmark host")
    la = ident.get("loadavg_start")
    if not isinstance(la, list) or not la or not isinstance(la[0], (int, float)) or la[0] < 0 or la[0] >= LOAD_GATE:
        why.append(f"host loadavg_start[0] {la[0] if isinstance(la, list) and la else 'missing'} >= {LOAD_GATE}")
    for k, b in ident["binaries"].items():
        if b["sha256"] != b["built_sha256"]:
            why.append(f"{k} changed since BUILD.json")
    return why


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", default=DEFAULT_BUILD)
    ap.add_argument("--datasets", nargs="+", default=["taxi", "hits", "lineitem"])
    ap.add_argument("--peers", nargs="+", default=list(PEERS))
    ap.add_argument("--ops", nargs="+", default=list(READS + WRITES))
    ap.add_argument("--comps", nargs="+", default=["zstd", "plain"])
    ap.add_argument("--workers", nargs="+", type=int, default=[1, 2, 4, 8, 16])
    ap.add_argument("--warm", type=int, default=1)
    ap.add_argument("--iters", type=int, default=7)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--smoke", action="store_true", help="non-publishable: skip the host and binary checks")
    ap.add_argument("--out")
    a = ap.parse_args()
    a.build = os.path.abspath(a.build)
    build = json.load(open(os.path.join(a.build, "BUILD.json")))
    manifest = json.load(open(os.path.join(HERE, "datasets", "MANIFEST.json")))
    host = socket.gethostname()
    masks = {w: cpu_mask(host, w) for w in a.workers}

    ident = identity(a, build, host, masks)
    why = refusals(ident)
    if why and not a.smoke:
        raise SystemExit("refused (pass --smoke for a non-publishable run):\n  " + "\n  ".join(why))
    if not a.smoke and (a.warm < 1 or a.iters < 7):
        raise SystemExit("refused: a publishable run needs --warm >= 1 and --iters >= 7")

    ident["datasets"] = {}
    for name in a.datasets:
        ds = next(d for d in manifest["datasets"] if d["name"] == name)
        for comp in a.comps:
            p = os.path.join(HERE, "data", f"{name}-{comp}.parquet")
            got = sha256(p)
            if got != ds["prepared"][comp]["sha256"]:
                raise SystemExit(f"{p}: sha256 {got} != MANIFEST {ds['prepared'][comp]['sha256']} (run tools/fetch.py)")
            ident["datasets"][f"{name}-{comp}"] = got

    b = Bench(a, build, manifest)
    cells, phases = [], []

    def record(kind, row, res, rss, err, t0):
        row.update({"mask": masks[row["w"]], "rss_mib": round(rss, 1), "load1": t0, "ok": False})
        if err:
            row["error"] = err
        else:
            row["warm_ns"], row["ns"] = res["warm_ns"], res["ns"]
            row["stats"] = stats(res["ns"])
            row["ok"] = len(res["ns"]) == a.iters and len(res["warm_ns"]) == a.warm
        kind.append(row)
        s = row.get("stats", {})
        print(f"{row['dataset']:8} {row['comp']:5} {row['op']:11} {row.get('phase', row['peer']):8} w{row['w']:<2} "
              f"{'ok ' if row['ok'] else 'BAD'} {s.get('median_ms', 0):9.1f} ms {row['rss_mib']:8.1f} MiB "
              f"{row.get('error', '')}", flush=True)

    for name in a.datasets:
        ds = b.ds(name)
        for comp in a.comps:
            for op in a.ops:
                for w in a.workers:
                    for peer in a.peers:
                        d = b.cell_dir(name, f"{peer}-{op}-{comp}-w{w}")
                        l1 = loadavg()[0]
                        if peer == "hirsel":
                            src = None
                            if op in WRITES:
                                src = "src.parquet"
                                os.link(b.prepared(name, "zstd"), os.path.join(d, src))
                            res, rss, err = b.hirsel(d, ds, "read" if op in READS else op, comp, w,
                                                     a.warm, a.iters, cell=op if op in READS else None, src=src)
                        else:
                            res, rss, err = b.peer(d, peer, ds, op, comp, w, a.warm, a.iters)
                        row = {"dataset": name, "comp": comp, "op": op, "peer": peer, "w": w}
                        if not err and op in READS:
                            if "sums" not in res:
                                err = "no sums reported"
                            else:
                                row["sums"] = norm(res["sums"])
                        if not err and op in WRITES:
                            if not os.path.exists(os.path.join(d, "out.parquet")):
                                err = "no out.parquet"
                            else:
                                row["written"] = b.cross_read(d, ds, w, peer)
                        record(cells, row, res, rss, err, l1)
                        shutil.rmtree(d)
                    if "hirsel" in a.peers and op in ("full", "ramwrite"):
                        for ph in (("rmem", "fetch") if op == "full" else ("wmem",)):
                            d = b.cell_dir(name, f"hirsel-{ph}-{comp}-w{w}")
                            src = None
                            if ph == "wmem":
                                src = "src.parquet"
                                os.link(b.prepared(name, "zstd"), os.path.join(d, src))
                            l1 = loadavg()[0]
                            res, rss, err = b.hirsel(d, ds, ph, comp, w, a.warm, a.iters,
                                                     cell="full" if ph != "wmem" else None, src=src)
                            row = {"dataset": name, "comp": comp, "op": op, "phase": ph, "peer": "hirsel", "w": w}
                            if not err:
                                row.update({k: res[k] for k in ("fetched", "wrote") if k in res})
                                if "sums" in res:
                                    row["sums"] = norm(res["sums"])
                            record(phases, row, res, rss, err, l1)
                            shutil.rmtree(d)

    ident["loadavg_end"] = loadavg()
    ident["finished"] = now()
    for row in (*cells, *phases):
        l1 = row.get("load1")
        if l1 is None or l1 < 0 or l1 >= LOAD_GATE:
            why.append(
                f"{row['dataset']}/{row['comp']}/{row['op']}/{row.get('phase', row['peer'])}/w{row['w']}: "
                f"load1 {l1} >= {LOAD_GATE}"
            )
    doc = {"schema": "parquet-bench/results/v1", "publishable": not a.smoke and not why,
           "refusals": why, "config": {"warm": a.warm, "iters": a.iters, "workers": a.workers,
                                       "datasets": a.datasets, "peers": a.peers, "ops": a.ops, "comps": a.comps,
                                       "timeout_s": a.timeout},
           "identity": ident, "cells": cells, "phases": phases}
    out = a.out or (os.path.join(HERE, "results", f"{host}-{ident['started'].replace(':', '')}.json")
                    if doc["publishable"] else os.path.join(a.build, "results", f"smoke-{ident['started'].replace(':', '')}.json"))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w") as f:
        json.dump(doc, f, indent=1)
    print(f"wrote {out}")



PAGE_ROWS = ("levels", "indices", "gather")
TESTING_REV = "dd09f3582a7aa86ad6cc6d8445972c845b7b9698"


def spec_decode(data, width, count):
    if not 0 <= width <= 32:
        raise ValueError("width")
    at, out = 0, []
    while len(out) < count:
        header = 0
        for shift in range(0, 64, 7):
            if at == len(data):
                raise ValueError("truncated header")
            byte = data[at]
            at += 1
            header |= (byte & 127) << shift
            if byte < 128:
                break
        units = header >> 1
        if not 0 < units <= 0x7fffffff:
            raise ValueError("run length")
        packed = header & 1
        size = units * width if packed else (width + 7) // 8
        if at + size > len(data):
            raise ValueError("truncated body")
        if packed:
            for i in range(min(units * 8, count - len(out))):
                value = 0
                for j in range(width):
                    bit = i * width + j
                    value |= ((data[at + bit // 8] >> (bit % 8)) & 1) << j
                out.append(value)
        else:
            value = int.from_bytes(data[at:at + size], "little")
            if value >= 1 << width:
                raise ValueError("RLE value")
            out.extend([value] * min(units, count - len(out)))
        at += size
    return out


def logical_stream(layout, outputs):
    levels = iter(outputs["levels"])
    ids = struct.iter_unpack("<I", outputs["indices"])
    logical = bytearray()
    for rows, has_levels, dictionary in layout:
        for _ in range(rows):
            live = next(levels) if has_levels else 1
            logical.append(live)
            if live and dictionary is not None:
                word = dictionary[next(ids)[0]]
                logical.extend(struct.pack("<I", len(word)) + word)
    if next(levels, None) is not None or next(ids, None) is not None:
        raise ValueError("unconsumed page output")
    return logical


def page_corpus(peer, data_dir, work):
    inputs = {op: bytearray() for op in PAGE_ROWS}
    expected = {op: bytearray() for op in PAGE_ROWS}
    slices, sources, layout = [], {}, []
    nulls = expanded = 0

    def append(op, key, width, payload, values, dictionary=b""):
        record = struct.pack("<4I", width, len(values), len(payload), len(dictionary) // 4)
        inputs[op].extend(record + payload + dictionary)
        expected[op].extend(values if op == "levels" else struct.pack(f"<{len(values)}I", *values))
        slices.append(dict(row=op, page=key, width=width, count=len(values),
                           sha256=hashlib.sha256(payload).hexdigest(),
                           dictionary_sha256=hashlib.sha256(dictionary).hexdigest() if dictionary else None))

    def indices(key, width, payload, count, size, dictionary, words, arrow=None):
        nonlocal expanded
        ids = spec_decode(payload, width, count)
        append("indices", key, width, payload, ids)
        slices[-1]["dictionary_sha256"] = hashlib.sha256(dictionary).hexdigest()
        values = [words[i] for i in ids]
        packed = b"".join(struct.pack("<I", len(v)) + v for v in values)
        if arrow is not None and packed != arrow:
            raise ValueError(f"{key}: expanded dictionary differs from arrow-rs")
        expanded += len(ids)
        if size == 4:
            append("gather", key, width, payload, [int.from_bytes(v, "little") for v in values], dictionary)

    for line in (Path(HERE) / "datasets/pages.sha256").read_text().splitlines():
        digest, name = line.split()
        path = data_dir / name
        if sha256(path) != digest:
            raise ValueError(f"{name}: wrong parquet-testing bytes")
        sources[name] = digest
        pages = subprocess.check_output([peer, "extract", path], text=True)
        tables = {}
        for record in pages.splitlines():
            kind, loc, *fields = record.split("\t")
            key = f"{name}/{loc}"
            if kind == "dict":
                size, entries, raw = int(fields[0]), int(fields[1]), bytes.fromhex(fields[2])
                words, pos = [], 0
                for _ in range(entries):
                    length = size or struct.unpack_from("<I", raw, pos)[0]
                    pos += 0 if size else 4
                    words.append(raw[pos:pos + length])
                    pos += length
                if pos != len(raw):
                    raise ValueError(f"{key}: dictionary length")
                tables[loc] = size, raw, words
                continue
            rows, levels, width, payload, arrow = fields
            rows, levels = int(rows), bytes.fromhex(levels)
            present = spec_decode(levels, 1, rows) if levels else [1] * rows
            if levels:
                append("levels", key, 1, levels, present)
            nulls += present.count(0)
            dictionary = None
            if payload:
                table = tables[loc.rsplit("/", 1)[0]]
                indices(key, int(width), bytes.fromhex(payload), sum(present), *table, bytes.fromhex(arrow))
                dictionary = table[2]
            layout.append((rows, bool(levels), dictionary))

    for width in range(1, 33):
        data = bytearray()
        for run in (3, [0, 1, 1], 9, [1, 0, 1, 1, 0]):
            if isinstance(run, int):
                data.append(2 * run)
                data.extend((1 if run == 3 else 0).to_bytes((width + 7) // 8, "little"))
            else:
                data.append(3)
                group = run + [run[0]] * (8 - len(run))
                data.extend(sum(x << (width * i) for i, x in enumerate(group)).to_bytes(width, "little"))
        key = f"hybrid_laws/mixed-{width}"
        if width == 1:
            present = spec_decode(data, 1, 25)
            append("levels", key, 1, data, present)
            nulls += present.count(0)
            layout.append((25, True, None))
        words = [struct.pack("<I", x) for x in (0x12345678, 0xfedcba98)]
        indices(key, width, data, 25, 4, b"".join(words), words)
        layout.append((25, False, words))

    for op in PAGE_ROWS:
        (work / f"{op}.bin").write_bytes(inputs[op])
    info = dict(parquet_testing=TESTING_REV, sources=sources, slices=slices, nulls=nulls, expanded=expanded,
                counts={op: sum(s["count"] for s in slices if s["row"] == op) for op in PAGE_ROWS},
                corpus={op: hashlib.sha256(buf).hexdigest() for op, buf in inputs.items()},
                output={op: hashlib.sha256(buf).hexdigest() for op, buf in expected.items()})
    return info, expected, layout


def run_pages():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pages", action="store_true")
    ap.add_argument("--build", type=Path, default=DEFAULT_BUILD)
    ap.add_argument("--data", type=Path, default="hirsel-parquet/suite/parquet-testing/data")
    ap.add_argument("--before", type=Path)
    ap.add_argument("--cpu", type=int, required=True)
    ap.add_argument("--rounds", type=int, default=500)
    ap.add_argument("--samples", type=int, default=9)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args()
    if socket.gethostname() in REFUSED_HOSTS or min(a.samples, a.rounds) < 1:
        ap.error("invalid timing host or sample count")
    build = json.loads((a.build / "BUILD.json").read_text())
    work = a.build.resolve() / "pages"
    work.mkdir(parents=True, exist_ok=True)
    binaries = {"hirsel": build["hirsel"]["binaries"]["w1"], "arrow": build["pages"]}
    if a.before:
        binaries["before"] = dict(path=str(a.before.resolve()), sha256=sha256(a.before))
    for binary in binaries.values():
        if sha256(binary["path"]) != binary["sha256"]:
            raise ValueError("page binary changed")
    peer = binaries["arrow"]["path"]
    info, expected, layout = page_corpus(peer, a.data, work)
    info.update(build=build, host=socket.gethostname(), cpu=a.cpu, threads=1, mode="release",
                lscpu=out_of(["lscpu"]), rounds=a.rounds, binaries=binaries, start=now(), load=loadavg())
    pin = ["taskset", "-c", str(a.cpu)]

    def invoke(engine, op, rounds, filename):
        exe = binaries[engine]["path"]
        if engine == "arrow":
            argv = [exe, op, filename, str(rounds)]
        else:
            (work / "decoded.bin").unlink(missing_ok=True)
            (work / "fault.txt").unlink(missing_ok=True)
            (work / "mode.txt").write_text(f"{op} plain 1 {int(rounds > 0)} 1 {filename} {rounds}\ncols *\n")
            argv = [exe]
        return subprocess.run(pin + argv, cwd=work, capture_output=True, timeout=300)

    logical = logical_stream(layout, expected)
    info["logical_sha256"] = {"spec_decode": hashlib.sha256(logical).hexdigest()}
    for engine in binaries:
        outputs = {}
        for op in PAGE_ROWS:
            result = invoke(engine, op, 0, f"{op}.bin")
            result.check_returncode()
            actual = result.stdout if engine == "arrow" else (work / "decoded.bin").read_bytes()
            if actual != expected[op]:
                raise ValueError(f"{engine} {op}: ordered output mismatch")
            outputs[op] = actual
        decoded = logical_stream(layout, outputs)
        if decoded != logical:
            raise ValueError(f"{engine}: null positions or expanded dictionary values differ")
        info["logical_sha256"][engine] = hashlib.sha256(decoded).hexdigest()
    info["verified"] = list(binaries)
    info["fold"] = {}
    sums = json.loads((Path(HERE) / "datasets/pages.fold.json").read_text())
    for name in info["sources"]:
        cols = " ".join(field.split("=")[0] for field in sums[name].split()[1:])
        if (a.data / name).resolve() != work / name:
            shutil.copyfile(a.data / name, work / name)
        (work / "mode.txt").write_text(f"fold plain 1 0 1 {name} 0\ncols {cols}\n")
        result = subprocess.check_output(pin + [binaries["hirsel"]["path"]], cwd=work, text=True)
        if result.strip() != sums[name]:
            raise ValueError(f"{name}: fold_column_groups_parallel mismatch: {result}")
        info["fold"][name] = result.strip()
    info["negative"] = {}
    for case, op, width, n, data, dictionary in (
        ("truncated-levels", "levels", 1, 8, b"\x03", b""),
        ("truncated-indices", "indices", 3, 8, b"\x03\x01", b""),
        ("invalid-rle", "gather", 2, 1, b"\x02\x02", bytes(8)),
        ("invalid-packed", "gather", 2, 8, b"\x03\x00\x80", bytes(8)),
    ):
        try:
            for value in spec_decode(data, width, n):
                if dictionary and value >= len(dictionary) // 4:
                    raise ValueError("dictionary index")
        except ValueError as error:
            info["negative"][case] = {"spec_decode": str(error)}
        else:
            raise ValueError(f"grammar accepted {case}")
        (work / "bad.bin").write_bytes(struct.pack("<4I", width, n, len(data), len(dictionary) // 4) + data + dictionary)
        for engine in binaries:
            result = invoke(engine, op, 0, "bad.bin")
            detail = result.stderr.decode() if engine == "arrow" else (work / "fault.txt").read_text()
            info["negative"][case][engine] = detail
            truncated = case.startswith("truncated")
            reason = ("short batch" if truncated else "dictionary index out of bounds") if engine == "arrow" else (
                "Truncated" if truncated else "Corrupt dictionary index")
            if result.returncode <= 0 or reason not in detail:
                raise ValueError(f"{engine} did not reject {case} as {reason}: {detail}")
    info["ns"] = {}
    if not a.verify_only:
        for op in PAGE_ROWS:
            samples = {engine: [] for engine in binaries}
            for k in range(a.samples):
                order = list(binaries)
                for engine in order[k % len(order):] + order[:k % len(order)]:
                    result = invoke(engine, op, a.rounds, f"{op}.bin")
                    result.check_returncode()
                    samples[engine].append(int(result.stdout))
            info["ns"][op] = samples
            print(op, {engine: stats(ns)["median_ms"] for engine, ns in samples.items()}, flush=True)
    info.update(end=now(), final_load=loadavg())
    a.out.write_text(json.dumps(info, indent=1) + "\n")


if __name__ == "__main__":
    if "--pages" in sys.argv:
        run_pages()
    else:
        main()
