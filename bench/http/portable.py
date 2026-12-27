#!/usr/bin/env python3
"""Steps of workload.json: Hirsel's HTTP service and its Go twin under one open-loop generator.

  portable.py peers              build the Go programs into bin/, for a machine without Go
  portable.py prepare OUT HIRSEL build or copy every program into OUT
  portable.py ROW ENGINE OUT     measure one row; the last output line is its JSON

The server gets one processor and the generator the others of a different physical core.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONNECTIONS = 64
WARMUP_S = 5
SOAK_S = 900
MAX_SOAK_GROWTH = 0.05
MAX_CLIENT_CPU = 0.8


def go_build(out):
    for name in ("load", "server"):
        subprocess.run(
            ["go", "build", "-trimpath", "-o", str(out / name), "./" + name],
            cwd=HERE / "go", check=True, env={**os.environ, "CGO_ENABLED": "0"},
        )


def prepare(out, hirsel):
    out.mkdir(parents=True, exist_ok=True)
    built = HERE / "bin"
    if built.is_dir():
        for name in ("load", "server"):
            shutil.copy2(built / name, out / name)
    else:
        go_build(out)
    subprocess.run(
        [hirsel, "build", ".", "--release", "--set", "build.workers=1", "-o", str(out / "hirsel")],
        cwd=HERE, check=True, stdout=sys.stderr,
    )


def processors():
    """One processor for the server and the rest of the machine's other cores for the client."""
    allowed = sorted(os.sched_getaffinity(0))

    def core(cpu):
        path = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        return path.read_text().strip()

    server = allowed[0]
    client = [c for c in allowed if core(c) != core(server)][:4]
    if not client:
        raise SystemExit("the server and the load generator need two physical cores")
    return server, client


class Server:
    def __init__(self, engine, out, flags):
        self.dir = tempfile.TemporaryDirectory(prefix="http-row-", dir=out)
        self.cpu, self.client = processors()
        argv = [str(out / "hirsel")] if engine == "hirsel" else [
            str(out / "server"), str(Path(self.dir.name) / "counter")]
        self.err = open(Path(self.dir.name) / "stderr", "wb")
        self.child = subprocess.Popen(
            argv + flags, cwd=self.dir.name, stdout=subprocess.PIPE, stderr=self.err, text=True,
            env={**os.environ, "GOMAXPROCS": "1"},
            preexec_fn=lambda: os.sched_setaffinity(0, {self.cpu}),
        )
        line = self.child.stdout.readline().split()
        if len(line) != 2 or line[0] != "LISTEN":
            raise SystemExit(f"{engine} never listened: "
                             + (Path(self.dir.name) / "stderr").read_text()[-600:])
        self.address = line[1]
        self.load = str(out / "load")

    def drive(self, route, rate, seconds):
        argv = [self.load, "-address", self.address, "-route", route, "-rate", str(rate),
                "-seconds", str(seconds), "-warmup", str(WARMUP_S),
                "-connections", str(CONNECTIONS), "-procs", str(len(self.client))]
        ran = subprocess.run(argv, capture_output=True, text=True,
                             preexec_fn=lambda: os.sched_setaffinity(0, set(self.client)))
        try:
            r = json.loads(ran.stdout)
        except ValueError:
            raise SystemExit(f"the generator failed: {ran.stderr[-600:]}")
        if r["ClientCPU"] > MAX_CLIENT_CPU * len(self.client):
            raise SystemExit(f"the generator saturated at {r['ClientCPU']:.2f} CPUs at {rate}/s")
        return r

    def rss(self):
        for line in Path(f"/proc/{self.child.pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
        raise SystemExit("the server has no resident set")

    def close(self):
        self.child.send_signal(signal.SIGTERM)
        try:
            self.child.wait(20)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()
        self.err.close()
        self.dir.cleanup()


def served(r):
    return r["Failed"] == 0 and r["Dropped"] == 0 and r["OnTime"] * 100 >= r["Offered"] * 99


def knee(server, route, low, seconds=5):
    """The highest offered rate served whole, on time and within three times the low-rate p99,
    to within 10%."""
    first = server.drive(route, low, seconds)
    if not served(first):
        raise SystemExit(f"{route} does not serve {low}/s: {first['FirstFailure']}")
    limit = 3 * first["P99NS"]

    def clean(rate):
        r = server.drive(route, rate, seconds)
        return served(r) and r["P99NS"] <= limit

    good, bad = low, None
    while bad is None:
        if clean(good * 2):
            good *= 2
        else:
            bad = good * 2
    while bad > good * 1.1:
        middle = (good + bad) // 2
        if clean(middle):
            good = middle
        else:
            bad = middle
    return good


def checked(r):
    if not served(r):
        raise SystemExit(f"{r['Failed']} failed, {r['Dropped']} dropped, {r['OnTime']} of "
                         f"{r['Offered']} on time: {r['FirstFailure']}")
    return r


def measure(row, engine, out):
    flags = ["--bulk"] if row == "bulk-100k" else ["--group-commit"] if row == "counter-group" else []
    server = Server(engine, out, flags)
    try:
        if row == "soak-15m":
            route, rate = "plaintext", 2000
            load = subprocess.Popen(
                [server.load, "-address", server.address, "-route", route, "-rate", str(rate),
                 "-seconds", str(SOAK_S), "-warmup", str(WARMUP_S),
                 "-connections", str(CONNECTIONS), "-procs", str(len(server.client))],
                stdout=subprocess.PIPE, text=True,
                preexec_fn=lambda: os.sched_setaffinity(0, set(server.client)))
            readings = []
            time.sleep(WARMUP_S)
            while load.poll() is None:
                readings.append(server.rss())
                time.sleep(1)
            r = checked(json.loads(load.stdout.read()))
            tenth = len(readings) // 10
            before = sorted(readings[:tenth])[tenth // 2]
            grown = max(0, min(readings[-tenth:]) - before) / before
            if grown > MAX_SOAK_GROWTH:
                raise SystemExit(f"the resident set grew {grown:.1%} over the soak")
            result = {"seconds": r["Seconds"], "rss_growth": round(grown, 6), "p99_ns": r["P99NS"]}
        else:
            route, low = {
                "plaintext": ("plaintext", 2000),
                "bulk-100k": ("bulk", 250),
                "counter-fsync": ("store/fsync-per-tx", 25),
                "counter-group": ("store/group-commit", 100),
            }[row]
            top = knee(server, route, low)
            r = checked(server.drive(route, max(1, top // 2), 10))
            result = {"knee_rps": top, "p50_ns": r["P50NS"], "p99_ns": r["P99NS"]}
    finally:
        server.close()
    print(json.dumps({"ok": True, **result}))


def main(argv):
    if argv == ["peers"]:
        (HERE / "bin").mkdir(exist_ok=True)
        go_build(HERE / "bin")
    elif len(argv) == 3 and argv[0] == "prepare":
        prepare(Path(argv[1]).resolve(), argv[2])
    elif len(argv) == 3 and argv[1] in ("hirsel", "go"):
        measure(argv[0], argv[1], Path(argv[2]).resolve())
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
