#!/usr/bin/env python3
"""store-bench YCSB A-F (METHOD.md §12): `run.py --suite ycsb` lands here.

  run.py --suite ycsb [--scale N] [--engines a,b,...] [--diag] [--idle S] [--seed S]
                      [--rates a=R,b=R,...] [--records N] [--cache-bytes N] [--cpus ...] [--memory-max ...]
                      [--out DIR]

One trace set and one schedule set serve every engine of a run (FR3):

  1. `ycsb gen` writes load.trace and {a..f}.trace (engines/ycsb/src/workload.rs, the port of
     YCSB's CoreWorkload with Zipfian 0.99) from --seed under DATA/ycsb/<stamp>/traces;
  2. target/latency schedule writes {a..f}.sched, the open-loop pass's Poisson send times at the
     workload's target rate (seed --seed + 100 + workload index);
  3. `ycsb model` replays them into the BTreeMap oracle (FR13);
  4. every engine replays them in its own systemd scope (CPU mask, MemoryMax, no swap; F8), one at a
     time, --idle seconds apart. PostgreSQL's server runs in a scope of its own, started just
     before its client and stopped after it, on the same CPUs.

Writes into --out (default results/linux-x86_64/ycsb/<stamp>-s<scale>-<timed|diag>/):
  host.json  host identity, pins, trace and schedule sha256s, rates, the load gate
  raw.jsonl  one line per engine: its JSON rows, the target/latency report of every pass, resources,
             and with --diag its sync-call counts
  logs/      each engine's stdout and stderr (and --diag strace output)

The per-op latency files stay under DATA (32 bytes per op); their reports go into raw.jsonl.
Then target/judge ycsb checks every engine against the model and writes SUMMARY.md.
"""
import atexit
import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run as base  # noqa: E402
TOOLS = base.SUITE.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
import sync_trace  # noqa: E402

BUILD = base.BUILD
DATA = base.DATA
ROOT = DATA / "ycsb"
SUITE = base.SUITE
PEERS = ["sqlite-wal", "rocksdb", "redb", "lmdb", "postgres"]
ENGINES = ["model", "hirsel", "hirsel-tiered", "hirsel-nosync"] + PEERS
# Tiered at Store's default page budgets. Past about 200 MB its load is refused, which fails the
# run, so it runs only when named (METHOD.md §12).
TIERED = {"hirsel-tiered": "1", "hirsel-tiered-default": "2"}
WORKLOADS = "abcdef"
STAGES = ["load", "a", "b", "c", "f", "d", "reload", "e"]
# YCSB's defaults: recordcount and operationcount (CoreWorkload) scaled to 1M; the open pass is
# a tenth of the closed pass.
RECORDS_FULL = 1_000_000
OPS_FULL = 1_000_000
OPEN_FULL = 100_000
SEED = 20261126
# Open-loop target rates (ops/s), one per workload, shared by every engine. Chosen below the
# slowest durable engine's closed-loop rate for the write-heavy mixes so latency reads service,
# not queue; a pass that still falls behind is flagged saturated (target/latency).
RATES = {"a": 1000, "b": 2000, "c": 5000, "d": 2000, "e": 500, "f": 1000}
PG = BUILD / "postgres"
PG_BIN = PG / "usr/lib/postgresql/18/bin"
PG_LIBS = f"{PG}/usr/lib/x86_64-linux-gnu:{PG}/lib/x86_64-linux-gnu"
PG_SERVERS = {}
PG_SETTINGS = ["listen_addresses=", "fsync=on", "synchronous_commit=on", "full_page_writes=on", "max_wal_size=8GB"]
SYNC_CALLS = sync_trace.SYNC_CALLS


def add_arguments(ap):
    ap.add_argument("--records", type=int, help="YCSB records, instead of 1M / --scale")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--rates", default="",
                    help="open-loop target rates, e.g. a=1000,e=500 (default METHOD.md §12)")
    ap.add_argument("--max-syncs-per-commit", type=float, default=sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT,
                    help="upper-bound sync-per-commit budget for --diag runs (default 1.25)")


def rates_of(args):
    rates = dict(RATES)
    for part in filter(None, args.rates.split(",")):
        w, r = part.split("=")
        rates[w] = float(r)
    return rates


def binaries(manifest):
    return {
        "ycsb": BUILD / "cargo-target/ycsb/release/store-bench-ycsb",
        "hirsel": BUILD / "bin/hirsel-ycsb",
        "toolchain": Path(os.environ.get("HIRSEL", manifest["hirsel"]["toolchain"])),
    }


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pg_env():
    """The image's own libraries, except its C library, which the host's stands in for."""
    return dict(os.environ, LD_LIBRARY_PATH=PG_LIBS, LC_ALL="C.UTF-8", TZ="UTC")


def pg_stop_all(*signalled):
    """The server has its own session, so neither a signal to this run nor its exit reaches it."""
    if signalled:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # timeout(1) sends it twice
    for name in list(PG_SERVERS):
        pg_stop(name)
    if signalled:
        os._exit(128 + signalled[0])  # sys.exit would be caught as one failed OLTP row


atexit.register(pg_stop_all)


def pg_start(args, run_dir):
    """PostgreSQL as this user in its own scope, data under run_dir, no network. The files are the
    pinned image's, unpacked by `make postgres`, so a host without Docker runs the same build."""
    if not (PG / "image-id").is_file():
        sys.exit(f"{PG}: missing; run make postgres first")
    pg = run_dir / "pg"
    shutil.rmtree(pg, ignore_errors=True)
    pg.mkdir(parents=True)
    name = f"store-bench-pg-{os.getpid()}"
    # A socket address holds 107 bytes, and a run directory can be longer.
    sock = Path("/tmp") / name
    shutil.rmtree(sock, ignore_errors=True)
    sock.mkdir(mode=0o700)
    r = base.sh([PG_BIN / "initdb", "-D", pg / "data", "-U", "postgres", "--auth=trust",
                 "--encoding=UTF8", "--locale=C.UTF-8"], env=pg_env())
    if r.returncode:
        sys.exit(f"initdb failed: {r.stderr.strip()}")
    # Only the server gets the image's libraries, not the systemd-run and taskset in front of it.
    cmd = ["env", f"LD_LIBRARY_PATH={PG_LIBS}", "LC_ALL=C.UTF-8", "TZ=UTC",
           str(PG_BIN / "postgres"), "-D", str(pg / "data"), "-k", str(sock)]
    for s in [*PG_SETTINGS, f"shared_buffers={args.cache_bytes >> 20}MB"]:
        cmd += ["-c", s]
    log = pg / "server.log"
    signal.signal(signal.SIGTERM, pg_stop_all)
    with log.open("w") as stream:
        server = subprocess.Popen(base.scoped(args, cmd, name), stdout=stream, stderr=stream,
                                  start_new_session=True)
    PG_SERVERS[name] = server
    deadline = time.monotonic() + 180
    while server.poll() is None and time.monotonic() < deadline:
        if base.sh([PG_BIN / "pg_isready", "-h", sock, "-U", "postgres"], env=pg_env()).returncode == 0:
            return name, sock, base.read(PG / "image-id")
        time.sleep(0.1)
    tail = log.read_text(errors="replace")[-500:]
    pg_stop(name)
    sys.exit(f"postgres did not become ready: {tail}")


def pg_pid(name):
    """The server's first process: systemd-run, taskset and env each become the next by exec."""
    return PG_SERVERS[name].pid


def pg_cost(name):
    """CPU time and peak memory of the server's own scope, whose work no engine process shows."""
    group = base.read(f"/proc/{pg_pid(name)}/cgroup").strip().split("::", 1)[-1]
    scope = Path("/sys/fs/cgroup" + group)
    stat = dict(line.split() for line in base.read(scope / "cpu.stat").splitlines())
    return {"cpu_usec": {k: int(stat[k]) for k in ("usage_usec", "user_usec", "system_usec") if k in stat},
            "memory_peak": int(base.read(scope / "memory.peak").strip() or 0)}


def pg_stop(name):
    server = PG_SERVERS.pop(name)
    if server.poll() is None:
        server.send_signal(signal.SIGINT)  # PostgreSQL's fast shutdown
        try:
            server.wait(30)
        except subprocess.TimeoutExpired:
            base.sh(["systemctl", "--user", "stop", f"{name}.scope"])
            server.wait()
    shutil.rmtree(Path("/tmp") / name, ignore_errors=True)


def pg_wal_stats(name):
    r = base.sh([PG_BIN / "psql", "-h", Path("/tmp") / name, "-U", "postgres",
                 "-At", "-c", "SELECT (SELECT wal_records FROM pg_stat_wal), sum(writes)::bigint, "
                 "sum(fsyncs)::bigint FROM pg_stat_io WHERE object = 'wal'"], env=pg_env())
    parts = r.stdout.strip().split("|")
    if len(parts) != 3:
        return None
    return {"wal_records": int(parts[0]), "wal_write": int(parts[1]), "wal_sync": int(parts[2])}


def strace_counts(path):
    """Sync calls, O_DSYNC/O_SYNC/O_DIRECT writes, RWF_DSYNC, and io_uring_enter from a `strace -f` log."""
    return sync_trace.parse_strace(path)


def durable_writes(traces, records):
    """Commits each durable engine makes: the load chunks of both loads, and every update,
    insert and read-modify-write of the six workloads."""
    n = 2 * -(-records // 10_000)
    for w in WORKLOADS:
        ops = Counter(Path(traces / f"{w}.trace").read_bytes()[0::40])
        n += ops[1] + ops[2] + ops[4]
    return n


def lat_reports(lat_dir, rates, out_stage_rows):
    reports = {}
    for st in STAGES:
        if st in ("load", "reload"):
            continue
        for p in ("closed", "open"):
            f = lat_dir / f"{st}-{p}.lat"
            if not f.exists():
                continue
            rep = json.loads(base.latency("report", rates[st] if p == "open" else 0, data=f.read_bytes()))
            if p == "closed":
                rep.pop("saturated")
                rep.pop("offered_rate")
                rep.pop("target_rate")
            reports[f"{st}-{p}"] = rep
    return reports


def run_engine(engine, args, bins, run_dir, traces, out, rates, rnd=0, position=0, durable_commits=None):
    logs = out / "logs" / f"round-{rnd + 1}" / engine
    logs.mkdir(parents=True, exist_ok=True)
    lat = run_dir / f"lat-{engine}"
    shutil.rmtree(lat, ignore_errors=True)
    pg = None
    if engine == "model":
        cmd = [str(bins["ycsb"]), "model", "--dir", str(traces)]
    elif engine.startswith("hirsel"):
        cmd = [str(bins["hirsel"]), run_dir.name, str(args.resident_limit),
               "0" if engine == "hirsel-nosync" else "1",
               TIERED.get(engine, "0")]
    else:
        data = run_dir / f"data-{engine}"
        shutil.rmtree(data, ignore_errors=True)
        cmd = [str(bins["ycsb"]), "run", "--engine", engine, "--dir", str(traces),
               "--data", str(data), "--lat", str(lat), "--cache-bytes", str(args.cache_bytes)]
        if engine == "postgres":
            pg = pg_start(args, run_dir)
            cmd += ["--pg-socket", str(pg[1])]
    if args.diag and engine != "model":
        cmd = sync_trace.strace_argv(logs / "strace.txt", cmd)
    unit = f"store-bench-ycsb-{engine}-{os.getpid()}"
    wrapped = base.scoped(args, base.counted(args, base.with_peak_rss(cmd, logs / "peak-rss-kib"),
                                             logs / "cycles.csv"), unit)
    env = dict(os.environ)
    env.pop("HIRSEL_UNTIED", None)
    wal_before = pg_wal_stats(pg[0]) if pg and args.diag else None
    load_before = base.loadavg()
    t0 = time.monotonic_ns()
    with open(logs / "stdout.jsonl", "w") as so, open(logs / "stderr.txt", "w") as se:
        proc = subprocess.Popen(wrapped, stdout=so, stderr=se, env=env)
        _, status, ru = os.wait4(proc.pid, 0)
    wall = time.monotonic_ns() - t0
    code = os.waitstatus_to_exitcode(status)
    rows = [json.loads(l) for l in (logs / "stdout.jsonl").read_text().splitlines()
            if l.startswith("{")]
    row = {"engine": engine, "suite": "ycsb", "scale": args.scale, "diag": args.diag,
           "round": rnd + 1, "position": position + 1,
           "command": cmd, "exit": code, "load_before": load_before,
           "load_after": base.loadavg(),
           "noisy": max(load_before, base.loadavg()) >= base.NOISY_LOAD, "wall_ns": wall,
           "user_ns": int(ru.ru_utime * 1e9), "system_ns": int(ru.ru_stime * 1e9),
           "maxrss_kib": base.peak_rss(logs / "peak-rss-kib"),
           "cycles": base.cycles(logs / "cycles.csv"), "rows": rows,
           "stderr_tail": (logs / "stderr.txt").read_text(errors="replace")[-2000:]}
    if engine != "model":
        row["latency"] = lat_reports(lat, rates, rows)
    if pg:
        if args.diag:
            row["pg_wal"] = {"before": wal_before, "after": pg_wal_stats(pg[0])}
        row["pg_image"] = pg[2]
        row["pg_server"] = pg_cost(pg[0])
        pg_stop(pg[0])
    if engine.startswith("hirsel") and code == 0:
        for st in STAGES:
            if st in ("load", "reload"):
                continue
            src = lat / f"{st}-open.lat"
            if src.exists():
                dst_name = (
                    f"round-{rnd + 1}-{st}-open.lat"
                    if engine == "hirsel"
                    else f"round-{rnd + 1}-{engine}-{st}-open.lat"
                )
                shutil.copyfile(src, out / dst_name)
        # FR13: scrub every store the driver left (the first is closed at the reload, the
        # second at exit). --release needs a place declaring `usertable`, which S2 does not
        # build, so it is not run (METHOD.md §12).
        row["verify"] = {}
        for store in sorted((run_dir / f"stores-{engine}").iterdir()):
            r = base.store_cli(bins, "verify", store)
            row["verify"][store.name] = {"exit": r.returncode, "stdout": r.stdout.strip()[-500:],
                                         "stderr": r.stderr.strip()[-500:]}
    if args.diag and engine != "model":
        row["syncs"] = strace_counts(logs / "strace.txt")
        (logs / "strace.txt").unlink()
        if durable_commits is not None:
            if engine == "postgres":
                wal = row.get("pg_wal") or {}
                before, after = wal.get("before"), wal.get("after")
                sync_total = (after["wal_sync"] - before["wal_sync"]) if (before and after) else 0
            else:
                sync_total = row["syncs"]["total"]
            row["sync_budget"] = sync_trace.check_sync_budget(
                sync_total,
                durable_commits,
                min_per_commit=sync_trace.DEFAULT_MIN_SYNCS_PER_COMMIT,
                max_per_commit=getattr(args, "max_syncs_per_commit", sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT),
                require_sync=(engine != "hirsel-nosync"),
            )
    if not args.keep:
        for d in (lat, run_dir / f"data-{engine}", run_dir / f"stores-{engine}", run_dir / "pg"):
            shutil.rmtree(d, ignore_errors=True)
    print(f"{engine:13s} exit={code} wall={wall / 1e9:8.2f}s load={load_before:.1f}->"
          f"{row['load_after']:.1f}", file=sys.stderr)
    return row


def main(args):
    manifest = json.loads(base.MANIFEST.read_text())
    bins = binaries(manifest)
    engines = [e for e in args.engines.split(",") if e] if args.engines else ENGINES
    for e in engines:
        if e not in ENGINES and e not in TIERED:
            sys.exit(f"unknown ycsb engine {e}; known: {', '.join(ENGINES)}, hirsel-tiered-default")
    for n in ("ycsb",) + (("hirsel",) if any(e.startswith("hirsel") for e in engines) else ()):
        if not bins[n].exists():
            sys.exit(f"{bins[n]}: missing; run make ycsb first")
    if len(set(engines)) != len(engines):
        sys.exit("YCSB engine names must be unique")
    engines = [e for e in engines if e != "model"]
    if not engines:
        sys.exit("YCSB needs at least one engine to check against the model")
    rates = rates_of(args)
    load = base.loadavg()
    if args.scale == 1 and not args.diag and load >= base.LOAD_GATE and not args.allow_noisy:
        sys.exit(f"load average {load:.2f} >= {base.LOAD_GATE}: timed full-scale windows wait for "
                 "a quiet slot (--allow-noisy runs them anyway, marked noisy)")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    kind = "diag" if args.diag else "timed"
    out = Path(args.out) if args.out else (
        SUITE / "results/linux-x86_64/ycsb" / f"{stamp}-s{args.scale}-{kind}")
    out.mkdir(parents=True, exist_ok=True)
    run_dir = ROOT / stamp
    traces = run_dir / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    records = args.records or RECORDS_FULL // args.scale
    ops = OPS_FULL // args.scale
    open_ops = OPEN_FULL // args.scale
    gen = base.sh([str(bins["ycsb"]), "gen", "--dir", str(traces), "--records", str(records),
                   "--ops", str(ops), "--open", str(open_ops), "--seed", str(args.seed)])
    if gen.returncode:
        sys.exit(f"ycsb gen failed: {gen.stderr}")
    schedules = {}
    for i, w in enumerate(WORKLOADS):
        t = base.schedule(open_ops, rates[w], args.seed + 100 + i, "poisson")
        t.tofile(traces / f"{w}.sched")
        schedules[f"{w}.sched"] = {"rate": rates[w], "seed": args.seed + 100 + i,
                                   "arrivals": "poisson", "sha256": sha256(traces / f"{w}.sched")}
    host = base.host_identity(args, manifest, bins["toolchain"])
    host.update({
        "suite": "ycsb", "stamp": stamp, "kind": kind, "scale": args.scale,
        "engines": ["model", *engines], "rounds": args.rounds, "idle_seconds": args.idle,
        "records": records, "closed_ops": ops, "open_ops": open_ops, "seed": args.seed,
        "rates": rates, "traces": json.loads((traces / "traces.json").read_text()),
        "schedules": schedules, "durable_commits": durable_writes(traces, records),
        "max_syncs_per_commit": getattr(args, "max_syncs_per_commit", sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT),
        "resident_limit": args.resident_limit, "load_gate": base.LOAD_GATE,
        "noisy_load": base.NOISY_LOAD, "ycsb_pin": manifest.get("ycsb"),
        "redis": shutil.which("redis-server") or None,
        "ycsb_crates": base.cargo_lock_versions(
            BUILD / "ycsb/Cargo.lock", {"redb", "heed", "lmdb-master-sys", "rocksdb",
                                        "librocksdb-sys", "rusqlite", "libsqlite3-sys",
                                        "postgres"}),
    })
    host.pop("peer_crates", None)
    host.pop("model_crates", None)
    if args.probe_iterations:
        host["host_probe"] = base.host_probe(args, {"probe": BUILD / "bin/fdatasync-probe"})
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    with open(out / "raw.jsonl", "w") as raw:
        model = run_engine("model", args, bins, run_dir, traces, out, rates)
        raw.write(json.dumps(model) + "\n")
        raw.flush()
        for rnd in range(args.rounds):
            offset = rnd % len(engines)
            for position, engine in enumerate(engines[offset:] + engines[:offset]):
                if rnd or position:
                    time.sleep(args.idle)
                row = run_engine(engine, args, bins, run_dir, traces, out, rates, rnd, position,
                                 durable_commits=host["durable_commits"])
                raw.write(json.dumps(row) + "\n")
                raw.flush()
    host["load_after"] = base.read("/proc/loadavg")
    (out / "host.json").write_text(json.dumps(host, indent=2) + "\n")
    if not args.keep:
        shutil.rmtree(run_dir, ignore_errors=True)
    rep = subprocess.run([SUITE.parent / "target/judge", "ycsb"], cwd=out, stdout=subprocess.PIPE)
    if rep.stdout:
        (out / "SUMMARY.md").write_bytes(rep.stdout)
        print(rep.stdout.splitlines()[2].decode())
    print(out)
    return rep.returncode
