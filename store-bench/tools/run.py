#!/usr/bin/env python3
"""Run store-bench Tier 1a (redb parity) for every engine, one at a time (METHOD.md).

  run.py [--scale N] [--engines a,b,...] [--rounds R] [--diag] [--idle S]
         [--cpus LIST] [--memory-max 2G] [--cache-bytes N] [--resident-limit BYTES] [--digests]
         [--allow-noisy] [--keep] [--out DIR]
  run.py --suite ycsb [...]      YCSB A-F with open-loop latency (tools/ycsb_run.py, §12)
  run.py --suite vector [...]    Tier 3b ANN with exact ground truth (tools/vector_run.py, §14)
  run.py --suite keynote2 [...]  Tier 2a keynote-2 app backend, durable ack (tools/keynote2_run.py, §16)

Every engine run is one process launched in its own transient systemd scope
(`systemd-run --user --scope`) with a CPU mask, MemoryMax and no swap (F8), held at a gate until the
harness releases it, so a diagnostic tracer can attach first. Rounds rotate the engine order
(round r starts at engine r mod n) with --idle seconds between runs (F9). Each run's stdout
lines are stamped with CLOCK_MONOTONIC on arrival; those stamps are the phase windows the
diagnostic run (--diag, tools/iostat.py) cuts its sync and block counts at (F3).

Writes into --out (default results/linux-x86_64/redb-1a/<UTC stamp>-s<scale>/):
  host.json   host identity, pins and the load gate (F10)
  raw.jsonl   one line per engine run: phases, final count and FP1, resources, settings read
              back, and for Hirsel the config line and `hirsel store verify` results (F13, F14)
  logs/       each run's stamped stdout, stderr, and with --diag its bpftrace events

Then runs target/judge fingerprint over raw.jsonl (F4/F13) and target/judge redb.

The load gate: a timed run at --scale 1 refuses to start while the 1-minute load average
reaches 0.25, unless --allow-noisy, and every row records the load before and after it. A run
with load >= 0.25 is marked noisy (F9) and target/judge redb keeps it out of a publishable table.
"""
import argparse
import datetime
import hashlib
import importlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = HERE.parent
sys.path.insert(0, str(HERE))
import iostat  # noqa: E402

BUILD = Path(os.environ.get("STORE_BENCH_BUILD", "/tmp/store-bench-build"))
DATA = Path(os.environ.get("STORE_BENCH_DATA", "/workspace/tmp/store-bench-data"))
MANIFEST = SUITE / "datasets" / "MANIFEST.json"
PEERS = ["sqlite", "sqlite-wal", "redb", "lmdb", "rocksdb", "fjall"]
ENGINES = ["model", "hirsel", "hirsel-tiered"] + PEERS
LOAD_GATE = 0.25
NOISY_LOAD = 0.25
GIB = 1 << 30

# redb-bench's println! lines, in benchmark() order, mapped to its phase names.
PEER_MARKS = [
    (re.compile(r"Bulk loaded"), "bulk load"),
    (re.compile(r"with nosync"), "nosync writes"),
    (re.compile(r"individual items"), "individual writes"),
    (re.compile(r"batches of"), "small batch writes"),
    (re.compile(r"len\(\) in"), "len()"),
    (re.compile(r"Random range read"), "random range reads"),
    (re.compile(r"Random read \((\d+) threads\)"), "random reads ({} threads)"),
    (re.compile(r"Random read "), "random reads"),
    (re.compile(r"Retain removed"), "retain"),
    (re.compile(r"extract_if removed"), "extract_if"),
    (re.compile(r"Removed "), "removals"),
    (re.compile(r"Popped"), "pop"),
    (re.compile(r"Compacted in"), "compaction"),
    (re.compile(r"sorted items"), "sorted inserts"),
]


# Shared binary protocol at the host boundary. Only tiers that inspect or
# interleave worker records need NumPy.
LATENCY_RECORD = [(name, "<u8") for name in ("intended", "start", "end", "op")]


def latency(*args, data=b""):
    proc = subprocess.run([SUITE.parent / "target/latency", *map(str, args)],
                          input=data, capture_output=True)
    if proc.returncode:
        raise ValueError(proc.stderr.decode(errors="replace").strip() or "latency command failed")
    return proc.stdout


def schedule(ops, rate, seed, arrivals="poisson"):
    import numpy as np
    return np.frombuffer(latency("schedule", ops, rate, seed, arrivals), dtype="<u8")


def samples(path):
    import numpy as np
    records = np.frombuffer(path.read_bytes(), dtype=LATENCY_RECORD)
    if np.any(records["end"] < records["start"]) or np.any(records["start"] < records["intended"]):
        raise ValueError(f"{path}: invalid sample clock order")
    return records


def latency_report(records, rate, names=()):
    return json.loads(latency("report", rate, *names, data=records.tobytes()))


def fmt_ns(ns):
    return latency("ns", ns).decode().strip()


def sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dataset_files(dataset, cache, vector=False):
    section = "vector_datasets" if vector else "datasets"
    output = subprocess.check_output(["make", "--no-print-directory", "-f", "tools/Makefile", "fetch"],
                                     cwd=SUITE.parent, text=True,
                                     env=dict(os.environ, CACHE=str(cache.resolve()), DATASET=dataset,
                                              SECTION=section))
    files = {}
    for entry in output.splitlines():
        role, name = entry.split("\t")
        files.setdefault(role, []).append(cache / name)
    return files


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def cpu_set(text):
    result = set()
    for piece in text.split(","):
        if not piece.strip():
            continue
        low, _, high = piece.strip().partition("-")
        result.update(range(int(low), int(high or low) + 1))
    return result


def format_cpu_list(cpus):
    ordered = sorted(set(cpus))
    if not ordered:
        return ""
    ranges = []
    start = prev = ordered[0]
    for c in ordered[1:]:
        if c == prev + 1:
            prev = c
        else:
            ranges.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = c
    ranges.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(ranges)


def default_cpus(max_cpus=16, pcore_path=Path("/sys/devices/cpu_core/cpus"), allowed=None):
    """Select homogeneous P-cores on hybrid CPUs (never mixing P+E cores like 0-7,16-23),
    or uniform available CPUs on non-hybrid hosts."""
    avail = sorted(os.sched_getaffinity(0) if allowed is None else allowed)
    pcore_text = read(pcore_path)
    if pcore_text:
        pcores = sorted(cpu_set(pcore_text) & set(avail))
        if pcores:
            return format_cpu_list(pcores[:max_cpus])
    return format_cpu_list(avail[:max_cpus])


def scoped(args, cmd, unit=None):
    """`cmd` in its own transient scope under the CPU and memory limits every engine gets. The
    page cache counts against MemoryMax, and swap is off so an engine over its share stops
    instead of paging. The CPUs are an affinity mask, because a user manager is often not given
    the cpuset controller and then ignores AllowedCPUs without an error."""
    return ["systemd-run", "--user", "--scope", "--quiet", *([f"--unit={unit}"] if unit else []),
            "-p", f"MemoryMax={args.memory_max}", "-p", "MemorySwapMax=0", "--",
            "taskset", "-c", args.cpus, *cmd]


def with_peak_rss(cmd, path):
    """`cmd` under GNU time, which writes the peak RSS in KiB to `path`. `wait4` on a child the
    runner forked reports at least the runner's own RSS, because an exec keeps the old peak."""
    path.unlink(missing_ok=True)
    return ["/usr/bin/time", "--quiet", "-f", "%M", "-o", str(path), "--", *cmd]


def peak_rss(path):
    return int(read(path).strip() or 0)


def counted(args, cmd, path):
    """`cmd` under perf stat, which writes its cycles and instructions to `path`. The clock of a
    host whose frequency moves says less about a short run than its cycles. A diagnosis already
    traces the process, and a host may refuse the counters; both run `cmd` as it is."""
    path.unlink(missing_ok=True)
    count = [shutil.which("perf") or "", "stat", "-x,", "-e", "cycles,instructions,branch-misses,cache-misses", "-o"]
    if args.diag or not count[0] or sh([*count, "/dev/null", "--", "true"]).returncode:
        return cmd
    return [*count, str(path), "--", *cmd]


def cycles(path):
    """perf's counts by event, summed over core types. `:u` marks a host that lets an
    unprivileged process count only its own mode, without the kernel's work."""
    counts = {}
    for line in read(path).splitlines():
        field = line.split(",")
        event = re.search(r"(cycles|instructions|branch-misses|cache-misses)\W*(u?)$", field[2]) if len(field) > 2 else None
        if event and field[0].isdigit():
            name = event[1] + (":u" if event[2] else "")
            counts[name] = counts.get(name, 0) + int(field[0])
    return counts or None


def check_envelope(args):
    """Reads the limits back from inside a scope, since the kernel drops CPUs a host reserves."""
    probe = ("import json, os; from pathlib import Path; "
             "g = '/sys/fs/cgroup' + Path('/proc/self/cgroup').read_text().strip().split('::', 1)[1]; "
             "print(json.dumps([sorted(os.sched_getaffinity(0)), "
             "*(Path(g, k).read_text().strip() for k in ('memory.max', 'memory.swap.max'))]))")
    r = sh(scoped(args, [sys.executable, "-c", probe]))
    if r.returncode:
        sys.exit(f"cannot start a scope with these limits: {r.stderr.strip()}")
    cpus, memory, swap = json.loads(r.stdout)
    if set(cpus) != cpu_set(args.cpus):
        sys.exit(f"--cpus {args.cpus} is not available here; the scope got {cpus}")
    if memory == "max" or swap != "0":
        sys.exit(f"the scope got memory.max {memory} and memory.swap.max {swap}")


def first_line(cmd):
    try:
        r = sh(cmd)
        return (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else ""
    except FileNotFoundError:
        return ""


def read(path, default=""):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def loadavg():
    return float(read("/proc/loadavg", "0").split()[0])


def block_device(path):
    src = sh(["findmnt", "-no", "SOURCE,FSTYPE,OPTIONS", "--target", str(path)]).stdout.split()
    info = {"source": src[0] if src else "", "fstype": src[1] if len(src) > 1 else "",
            "options": src[2] if len(src) > 2 else ""}
    dev = Path(info["source"]).name
    disk = sh(["lsblk", "-no", "PKNAME", info["source"]]).stdout.strip() or dev
    info["disk"] = disk
    info["model"] = read(f"/sys/block/{disk}/device/model")
    info["write_cache"] = read(f"/sys/block/{disk}/queue/write_cache")
    info["fua"] = read(f"/sys/block/{disk}/queue/fua")
    info["scheduler"] = read(f"/sys/block/{disk}/queue/scheduler")
    return info


def cargo_lock_versions(lock, names):
    out = {}
    if not lock.exists():
        return out
    text = lock.read_text()
    for block in text.split("[[package]]"):
        m = re.search(r'name = "([^"]+)"\s+version = "([^"]+)"', block)
        if m and m.group(1) in names:
            out.setdefault(m.group(1), []).append(m.group(2))
    return out


def host_identity(args, manifest, hirsel):
    cpu = ""
    for line in read("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            cpu = line.split(":", 1)[1].strip()
            break
    mem = read("/proc/meminfo").splitlines()[0].split()[1] + " kB"
    suite_head = sh(["git", "-C", str(SUITE), "rev-parse", "HEAD"]).stdout.strip()
    suite_dirty = bool(sh(["git", "-C", str(SUITE), "status", "--porcelain", "--", ".", ":(exclude)results/**"]).stdout.strip())
    toolchain_src = BUILD / "hirsel"
    toolchain_head = sh(["git", "-C", str(toolchain_src), "rev-parse", "HEAD"]).stdout.strip()
    redb = manifest["peers"]["redb"]
    redb_head = sh(["git", "-C", redb["path"], "rev-parse", "HEAD"]).stdout.strip()
    hv = [l for l in sh([str(hirsel), "--version"]).stdout.strip().splitlines()
          if l.startswith(("hirsel ", "compiler ", "runtime x86_64"))] if hirsel.exists() else []
    return {
        "hostname": socket.gethostname(),
        "kernel": os.uname().release,
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "memory": mem,
        "governor": read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
        "data_dir": str(DATA),
        "data_fs": block_device(DATA),
        "cpuset": args.cpus,
        "memory_max": args.memory_max,
        "cache_bytes": args.cache_bytes,
        "load_before": read("/proc/loadavg"),
        "rustc": first_line(["rustc", "--version"]),
        "store_bench_commit": suite_head,
        "store_bench_dirty": suite_dirty,
        "hirsel_commit_pinned": manifest["hirsel"]["commit"],
        "hirsel_toolchain_source_head": toolchain_head,
        "hirsel_version": hv,
        "redb_commit_pinned": redb["commit"],
        "redb_clone_head": redb_head,
        "peer_crates": cargo_lock_versions(
            BUILD / f"redb-compare-s{args.scale}" / "Cargo.lock",
            {"redb", "heed", "lmdb-master-sys", "rocksdb", "librocksdb-sys", "fjall",
             "rusqlite", "libsqlite3-sys", "fastrand"}),
        "model_crates": cargo_lock_versions(SUITE / "engines/model/Cargo.lock", {"fastrand"}),
    }


def kit_identity(hirsel):
    """The kit a Hirsel binary came from: its own record, and the commit when it was built clean."""
    return {"kit_record_sha256": sha256(hirsel.parent / "record.json"),
            "kit_revision": read(hirsel.parent / "revision") or None}


def binaries(args, manifest):
    hirsel = Path(os.environ.get("HIRSEL", manifest["hirsel"]["toolchain"]))
    return {
        "peer": BUILD / "cargo-target" / f"s{args.scale}" / "release/store-bench-redb-compare",
        "model": BUILD / "cargo-target/model/release/store-bench-model",
        "hirsel": BUILD / "bin/hirsel-redb-parity",
        "verify_place": BUILD / "bin/hirsel-verify-place",
        "toolchain": hirsel,
        "probe": BUILD / "bin/fdatasync-probe",
    }


def command(engine, args, bins, data, logs):
    if engine == "model":
        return [str(bins["model"]), "--scale", str(args.scale)]
    if engine.startswith("hirsel"):
        # SCALE RESIDENT_LIMIT DIGESTS GATE READER_POOL TIERED (engines/hirsel/redb_parity/main.hirsel)
        return [str(bins["hirsel"]), str(args.scale), str(args.resident_limit),
                "1" if args.digests else "0", "1", str(args.reader_pool),
                "1" if engine == "hirsel-tiered" else "0"]
    return [str(bins["peer"]), "--engine", engine, "--dir", str(data),
            "--cache-bytes", str(args.cache_bytes), "--out", str(logs / f"{engine}.rows.jsonl")]


def host_probe(args, bins):
    """The host baseline row: 4 KiB write-then-sync latency on the data file system, in the
    engines' cpuset (tools/fdatasync_probe.c; the stand-in for fio, which is not installed)."""
    if not bins["probe"].exists():
        return None
    d = DATA / "probe"
    d.mkdir(parents=True, exist_ok=True)
    r = sh(scoped(args, [str(bins["probe"]), str(d), str(args.probe_iterations)]))
    shutil.rmtree(d, ignore_errors=True)
    rows = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{")]
    return {"exit": r.returncode, "iterations": args.probe_iterations, "rows": rows,
            "stderr": r.stderr.strip()[-500:]}


def du(path):
    total = 0
    for dirpath, _, names in os.walk(path):
        for n in names:
            try:
                total += (Path(dirpath) / n).stat().st_size
            except OSError:
                pass
    return total


def mark_of(engine, line):
    """The phase a stdout line ends, or None."""
    if engine.startswith("hirsel"):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return None
        if row.get("kind") in ("throughput", "latency"):
            return row["phase"]
        if row.get("kind") == "gate":
            return "uncompacted size"
        return None
    if engine == "model":
        return None
    for pattern, phase in PEER_MARKS:
        m = pattern.search(line)
        if m:
            return phase.format(*m.groups()) if m.groups() else phase
    return None


def io_windows(logs):
    report = subprocess.check_output(
        [SUITE.parent / "target/judge", "io-windows", "events.txt", "stdout.jsonl"], cwd=logs)
    return [json.loads(line) for line in report.splitlines()]


def run_one(engine, rnd, position, args, bins, out):
    logs = out / "logs" / f"r{rnd}-{engine}"
    logs.mkdir(parents=True, exist_ok=True)
    hirsel_root = DATA / "hirsel"
    data = DATA / f"{engine}-r{rnd}"
    if engine.startswith("hirsel"):
        hirsel_root.mkdir(parents=True, exist_ok=True)
        gate = hirsel_root / "gate"
        if gate.exists():
            gate.unlink()
        os.mkfifo(gate)
        # Held open for both ends: the engine opens it without waiting for a writer, and reads
        # end-of-file while this side is still measuring the directory.
        gate_fd = os.open(gate, os.O_RDWR)
    elif engine != "model":
        if data.exists():
            shutil.rmtree(data)
        data.mkdir(parents=True)
    cmd = command(engine, args, bins, data, logs)
    unit = f"store-bench-{engine}-r{rnd}-{os.getpid()}"
    wrapped = scoped(args, ["sh", "-c", 'read _ && exec "$@"', "sh",
                            *counted(args, with_peak_rss(cmd, logs / "peak-rss-kib"), logs / "cycles.csv")], unit)
    load_before = loadavg()
    stderr = open(logs / "stderr.txt", "w")
    env = dict(os.environ)
    if engine.startswith("hirsel") and args.untied:
        # Reader units run on a pool of untied workers the width of the cpuset (METHOD.md §6).
        env["HIRSEL_UNTIED"] = str(args.untied)
    else:
        env.pop("HIRSEL_UNTIED", None)
    proc = subprocess.Popen(wrapped, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=stderr, text=True, bufsize=1, env=env)
    # systemd-run --scope execs in place, so proc.pid is in the engine's cgroup.
    deadline = time.monotonic() + 10
    while True:
        cg = read(f"/proc/{proc.pid}/cgroup")
        if unit in cg or time.monotonic() > deadline:
            break
        time.sleep(0.01)
    cgroup = iostat.cgroup_of(proc.pid)
    tracer = (iostat.Tracer(cgroup, logs / "events.txt", iostat.stdout_probe(cgroup))
              if args.diag else None)
    peak_path = Path(cgroup) / "memory.peak"
    lines = []
    hirsel_dir = None
    started = time.monotonic_ns()
    proc.stdin.write("\n")
    proc.stdin.close()
    memory_peak = 0
    for line in proc.stdout:
        now = time.monotonic_ns()
        line = line.rstrip("\n")
        lines.append({"mono_ns": now, "line": line})
        try:
            memory_peak = max(memory_peak, int(read(peak_path, "0") or 0))
        except ValueError:
            pass
        phase = mark_of(engine, line)
        if phase:
            lines[-1]["phase"] = phase
        if engine.startswith("hirsel") and line.startswith("{"):
            row = json.loads(line)
            if row.get("kind") == "config":
                hirsel_dir = hirsel_root / row["dir"]
            if row.get("kind") == "gate":
                size = du(hirsel_dir)
                lines[-1]["uncompacted_bytes"] = size
                os.write(gate_fd, b"\x01")
    _, status, ru = os.wait4(proc.pid, 0)
    proc.returncode = os.waitstatus_to_exitcode(status)
    ended = time.monotonic_ns()
    if engine.startswith("hirsel"):
        os.close(gate_fd)
    stderr.close()
    if tracer:
        tracer.stop()
        iostat.stamp_lines(logs / "events.txt", lines)
    (logs / "stdout.jsonl").write_text(
        "".join(json.dumps(l) + "\n" for l in lines))
    row = {
        "engine": engine, "round": rnd, "position": position, "scale": args.scale,
        "diag": args.diag, "command": cmd, "exit": proc.returncode,
        "load_before": load_before, "load_after": loadavg(),
        "noisy": max(load_before, loadavg()) >= NOISY_LOAD,
        "wall_ns": ended - started,
        "user_ns": int(ru.ru_utime * 1e9), "system_ns": int(ru.ru_stime * 1e9),
        "maxrss_kib": peak_rss(logs / "peak-rss-kib"), "cycles": cycles(logs / "cycles.csv"),
"cgroup_memory_peak": memory_peak or None,
        "phases": [], "final": None, "reads": {},
    }
    if engine.startswith("hirsel"):
        for l in lines:
            if not l["line"].startswith("{"):
                continue
            r = json.loads(l["line"])
            if r["kind"] == "config":
                row["config"] = r
            elif r["kind"] in ("throughput", "latency", "refused"):
                row["phases"].append(r)
            elif r["kind"] == "gate":
                row["phases"].append({"phase": "uncompacted size", "kind": "size",
                                      "bytes": l["uncompacted_bytes"]})
            elif r["kind"] == "state" and r["phase"] == "final":
                row["final"] = {"count": r["count"], "fp1_sha256": r["fp1_sha256"]}
            elif r["kind"] == "state":
                row.setdefault("states", []).append(r)
            elif r["kind"] == "reads":
                row["reads"][r["phase"]] = sorted(r["reads"])
        row["phases"].append({"phase": "compacted size", "kind": "na"})
        if hirsel_dir is not None and proc.returncode == 0:
            row["store_dir"] = str(hirsel_dir)
            row["verify"] = verify_hirsel(hirsel_dir, bins)
            if not args.keep:
                shutil.rmtree(hirsel_dir)
    elif engine == "model":
        states = [json.loads(l["line"]) for l in lines if l["line"].startswith("{")]
        row["reads"] = {s["phase"]: sorted(s["reads"]) for s in states if "reads" in s}
        states = [s for s in states if "reads" not in s]
        row["states"] = [s for s in states if s["phase"] != "final"]
        fin = [s for s in states if s["phase"] == "final"]
        if fin:
            row["final"] = {"count": fin[0]["count"], "fp1_sha256": fin[0]["fp1_sha256"]}
    else:
        rows_path = logs / f"{engine}.rows.jsonl"
        if rows_path.exists():
            rows = [json.loads(l) for l in rows_path.read_text().splitlines() if l.strip()]
            row["phases"] = [r for r in rows if r["phase"] != "final"]
            fin = [r for r in rows if r["phase"] == "final"]
            if fin:
                row["final"] = {"count": fin[0]["count"], "fp1_sha256": fin[0]["fp1_sha256"]}
                row["reads"] = {p: sorted(r) for p, r in fin[0]["reads"].items()}
                row["settings_readback"] = fin[0]["settings_readback"]
                row["driver_vm_hwm_kib"] = fin[0]["vm_hwm_kib"]
        if not args.keep and data.exists():
            shutil.rmtree(data)
    if tracer:
        row["io"] = io_windows(logs)
    print(f"{engine:11s} r{rnd} exit={row['exit']} wall={row['wall_ns']/1e9:8.2f}s "
          f"final={row['final']} load={load_before:.1f}->{row['load_after']:.1f}",
          file=sys.stderr)
    return row


def store_cli(bins, verb, store_dir, *rest):
    """`hirsel store VERB` beside the store: the command refuses a path outside its directory."""
    return sh([str(bins["toolchain"]), "store", verb, store_dir.name, *rest], cwd=store_dir.parent)


def verify_hirsel(store_dir, bins):
    """FR13: `hirsel store verify` (scrub), `--release` (schema walk), and `stats` (row count)."""
    out = {}
    place = shutil.copy2(bins["verify_place"], store_dir.parent)
    for name, verb, rest in [("scrub", "verify", []),
                             ("release", "verify", ["--release", Path(place).name]),
                             ("stats", "stats", [])]:
        t0 = time.monotonic_ns()
        r = store_cli(bins, verb, store_dir, *rest)
        out[name] = {"exit": r.returncode, "ns": time.monotonic_ns() - t0,
                     "stdout": r.stdout.strip(), "stderr": r.stderr.strip()[-2000:]}
    m = re.search(r"table x: (\d+) rows", out["stats"]["stdout"])
    out["stats_rows"] = int(m.group(1)) if m else None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=["redb-1a", "ycsb", "oltp", "bm25", "vector", "keynote2"],
                    default="redb-1a")
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--engines", default="", help="default: every engine of the suite")
    ap.add_argument("--rounds", type=int, default=None,
                    help="passes per engine, default 3; fixed-count rows report every pass "
                         "(F9)")
    ap.add_argument("--diag", action="store_true", help="trace syncs and block I/O (not timed)")
    ap.add_argument("--idle", type=float, default=30.0, help="seconds idle between runs (F9)")
    ap.add_argument("--cpus", default=None,
                    help="homogeneous CPU mask (default: homogeneous P-cores on hybrid hosts, else up to 16 available CPUs)")
    ap.add_argument("--memory-max", help="default 2G (BM25 and vector 24G); swap is always off")
    ap.add_argument("--cache-bytes", type=int, default=GIB,
                    help="the cache every engine gets, in total over its connections (default "
                         "1 GiB); PostgreSQL gets it as shared_buffers and Hirsel as resident_limit")
    ap.add_argument("--resident-limit", type=int,
                    help="Hirsel resident_limit override, a disclosed non-default (FR14); the "
                         "default is --cache-bytes (METHOD.md §6)")
    ap.add_argument("--digests", action="store_true", help="Hirsel prints FP1 after every phase")
    ap.add_argument("--reader-pool", type=int, default=GIB // 2,
                    help="bytes shared by Hirsel's reader units in the multi-thread read phase; "
                         "N units get pool / N each and read one shared capture (METHOD.md §6)")
    ap.add_argument("--untied", type=int,
                    help="HIRSEL_UNTIED: untied worker threads that run Hirsel's reader units "
                         "(the cpuset width; METHOD.md §6); 0 leaves it unset")
    ap.add_argument("--allow-noisy", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep each engine's data directory")
    ap.add_argument("--probe-iterations", type=int, default=2000,
                    help="host fdatasync probe iterations per mode (0 skips the probe)")
    ap.add_argument("--out")
    suites = {}
    for suite in ("ycsb", "oltp", "bm25", "vector", "keynote2"):
        try:
            suites[suite] = importlib.import_module(f"{suite}_run")
        except ModuleNotFoundError as err:
            # The redb tiers run without NumPy; argparse refuses the options of a suite left out here.
            if err.name != "numpy" or ap.parse_known_args()[0].suite == suite:
                raise
            continue
        suites[suite].add_arguments(ap)
    args = ap.parse_args()
    if args.cpus is None:
        args.cpus = default_cpus()
    if args.untied is None:
        args.untied = len(cpu_set(args.cpus))
    if args.suite == "vector":
        return suites["vector"].main(args)
    if args.suite == "bm25":
        return suites["bm25"].main(args)
    args.memory_max = args.memory_max or "2G"
    args.resident_limit = args.cache_bytes if args.resident_limit is None else args.resident_limit
    args.rounds = 3 if args.rounds is None else args.rounds
    if args.rounds < 1 or args.scale < 1:
        ap.error("--rounds and --scale must be positive")
    if args.suite != "keynote2":
        check_envelope(args)
    if args.suite == "ycsb":
        return suites["ycsb"].main(args)
    if args.suite == "oltp":
        return suites["oltp"].main(args)
    if args.suite == "keynote2":
        return suites["keynote2"].main(args)
    engines = [e for e in args.engines.split(",") if e] or ENGINES
    for e in engines:
        if e not in ENGINES:
            sys.exit(f"unknown engine {e}; known: {', '.join(ENGINES)}")
    manifest = json.loads(MANIFEST.read_text())
    bins = binaries(args, manifest)
    required = set()
    for e in engines:
        need = (["model"] if e == "model" else ["hirsel", "verify_place", "toolchain"]
                if e.startswith("hirsel") else ["peer"])
        required.update(need)
        for n in need:
            if not bins[n].exists():
                sys.exit(f"{bins[n]}: missing; run make all first")
    load = loadavg()
    if args.scale == 1 and not args.diag and load >= LOAD_GATE and not args.allow_noisy:
        sys.exit(f"load average {load:.2f} >= {LOAD_GATE}: timed full-scale windows wait for a "
                 "quiet slot (--allow-noisy runs them anyway, marked noisy)")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    kind = "diag" if args.diag else "timed"
    out = Path(args.out) if args.out else (
        SUITE / "results/linux-x86_64/redb-1a" / f"{stamp}-s{args.scale}-{kind}")
    out.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    host = host_identity(args, manifest, bins["toolchain"])
    def build_hashes():
        return {name: hashlib.sha256(bins[name].read_bytes()).hexdigest() for name in sorted(required)}

    host["binary_sha256"] = build_hashes()
    host["build_verified"] = False
    host.update({"stamp": stamp, "kind": kind, "scale": args.scale, "rounds": args.rounds,
                 "engines": engines, "resident_limit": args.resident_limit,
                 "reader_pool": args.reader_pool, "hirsel_untied": args.untied,
                 "load_gate": LOAD_GATE, "noisy_load": NOISY_LOAD})
    if args.probe_iterations:
        host["host_probe"] = host_probe(args, bins)
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    with open(out / "raw.jsonl", "w") as raw:
        for rnd in range(args.rounds):
            order = engines[rnd % len(engines):] + engines[:rnd % len(engines)]
            for position, engine in enumerate(order):
                if position or rnd:
                    time.sleep(args.idle)
                row = run_one(engine, rnd, position, args, bins, out)
                raw.write(json.dumps(row) + "\n")
                raw.flush()
    if build_hashes() != host["binary_sha256"]:
        raise RuntimeError("engine binaries changed during the run")
    host["build_verified"] = True
    host["load_after"] = read("/proc/loadavg")
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    judge = HERE.parents[1] / "target/judge"
    with (out / "raw.jsonl").open("rb") as rows:
        fp = subprocess.run([judge, "fingerprint"], stdin=rows)
    report = subprocess.check_output([judge, "redb"], cwd=out)
    (out / "SUMMARY.md").write_bytes(report)
    print(out)
    return fp.returncode


if __name__ == "__main__":
    sys.exit(main())
