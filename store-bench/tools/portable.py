#!/usr/bin/env python3
"""Run one engine of the redb-1a suite once for workload.json and print its phases as one JSON line.

portable.py setup HIRSEL SETUP       build every engine into SETUP with the bundled compiler
portable.py run HIRSEL SETUP ENGINE  measure in the empty working directory, with stores below SETUP"""
import json
import os
from pathlib import Path
import subprocess as sp
import sys

os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")  # the runner does not pass it on
HERE = Path(__file__).resolve().parent
RUST = "1.98.1"
# A tenth of redb's 5M pairs: at full size Hirsel's bulk load passes the suite's 2 GiB limit.
SCALE = 10
READERS = 8
RATES = {"bulk load": "bulk_load", "individual writes": "individual_writes",
         "small batch writes": "batch_writes", "random reads": "random_reads",
         "random range reads": "random_range_reads",
         "random reads (32 threads)": "random_reads_32_threads", "removals": "removals"}


def rate(phase):
    if phase["kind"] == "throughput":
        return phase["count"] * 1e9 / phase["ns"]
    raise SystemExit(f"{phase['phase']} is a {phase['kind']}, not a rate")


def main():
    command, hirsel, setup, *rest = sys.argv[1:]
    env = dict(os.environ, HIRSEL=hirsel, STORE_BENCH_BUILD=f"{setup}/build", STORE_BENCH_DATA=f"{setup}/data")
    if command == "setup":
        # The runner starts each setup empty; the peers' C++ takes minutes to build.
        cache = Path.home() / ".cache/hirsel-bench-peers/store-bench/cargo-target"
        cache.mkdir(parents=True, exist_ok=True)
        (Path(setup) / "build").mkdir(parents=True)
        (Path(setup) / "build/cargo-target").symlink_to(cache)
        env.setdefault("CARGO_BUILD_JOBS", "8")
        # The caller's PATH may start with another toolchain's own directory.
        cargo = sp.check_output(["rustup", "which", "--toolchain", RUST, "cargo"], text=True)
        env["PATH"] = f"{Path(cargo).parent}:{env['PATH']}"
        env.setdefault("NUM_JOBS", "8")
        redb = json.loads((HERE.parent / "datasets/MANIFEST.json").read_text())["peers"]["redb"]
        if not Path(redb["path"]).exists():
            sp.run(["git", "clone", "-q", "--no-checkout", redb["url"], redb["path"]], check=True)
            sp.run(["git", "-C", redb["path"], "checkout", "-q", "--detach", redb["commit"]], check=True)
        git = ["git", "-C", redb["path"]]
        head = sp.run([*git, "rev-parse", "HEAD"], check=True, stdout=sp.PIPE, text=True).stdout.strip()
        if head != redb["commit"] or sp.run([*git, "status", "--porcelain"], check=True, stdout=sp.PIPE).stdout:
            raise SystemExit(f"{redb['path']} is not a clean checkout of {redb['commit']}")
        for argv in (["make", "-C", HERE.parents[1], "-f", "tools/Makefile", "build"],
                     ["make", "-C", HERE.parent, "probe", "model", "peers", "hirsel", "RELOCK=1", f"SCALE={SCALE}"]):
            sp.run([*argv, f"HIRSEL={hirsel}"], env=env, check=True, stdout=sys.stderr)
        return
    engine, = rest
    out = Path.cwd() / "out"
    suite = sp.run([sys.executable, "-B", HERE / "run.py", "--suite", "redb-1a", "--rounds", "1", "--allow-noisy",
                    "--scale", str(SCALE), "--engines", f"model,{engine}", "--out", out], env=env, stdout=sys.stderr)
    if suite.returncode:
        raise SystemExit(f"run.py exited {suite.returncode}")
    rows = [json.loads(line) for line in (out / "raw.jsonl").read_text().splitlines()]
    row, = [r for r in rows if r["engine"] == engine]
    if row["exit"] != 0 or not row["final"]:
        raise SystemExit(f"{engine} exited {row['exit']}")
    if engine == "hirsel" and any(row["verify"][k]["exit"] for k in ("scrub", "release", "stats")):
        raise SystemExit("hirsel store verify failed")
    found = {p["phase"]: p for p in row["phases"]}
    result = {f"{name}_per_s": rate(found[phase]) for phase, name in RATES.items()}
    counts = row["cycles"] or {}
    for event in ("instructions", "cycles", "branch-misses", "cache-misses"):
        name = event.replace("-", "_")
        result[f"{name}_per_run"] = counts.get(event) or counts.get(f"{event}:u")
        if not result[f"{name}_per_run"]:
            raise SystemExit(f"{engine}: perf counted no {event}")
    one, many = found["random reads"], found[f"random reads ({READERS} threads)"]
    result.update(scaling_cores=READERS, parallel_ns=many["ns"],
                  # The same reads at the single reader's rate.
                  serial_ns=one["ns"] * many["count"] // one["count"])
    result.update(store_bytes=found["uncompacted size"]["bytes"],
                  peak_bytes=row["cgroup_memory_peak"] or row["maxrss_kib"] * 1024,
                  elapsed_ns=row["wall_ns"], kernel_ns=row["system_ns"],
                  # At least this long, no thread of the engine ran.
                  off_cpu_ns=max(0, row["wall_ns"] - row["user_ns"] - row["system_ns"]),
                  rows=row["final"]["count"], contents_sha256=row["final"]["fp1_sha256"])
    print(json.dumps(result))


main()
