#!/usr/bin/env python3
"""Run a short churn cell for workload.json and print its figures as one JSON line.

portable.py setup HIRSEL SETUP       install the pinned peers and build the Hub and actor recipes
portable.py run HIRSEL SETUP ENGINE  start one platform, check its rows, then run portable-schedule.json"""
from argparse import Namespace
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from urllib.request import urlopen

import bench

os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")  # the runner does not pass it on
bench.hirsel_subject.USER_SERVICES = True  # the runner's children cannot gain root

HERE = Path(__file__).resolve().parent
# Five new actors a second, which a host that is also building can still serve.
ACTORS = 50
# Checked against pins.json when it was unpacked, and kept because a setup starts empty.
PEERS = Path.home() / ".cache/hirsel-bench-peers/actor-churn"
SCHEDULE = json.loads((HERE / "portable-schedule.json").read_text())
WORKERD = HERE / "apps/workerd/node_modules/@cloudflare/workerd-linux-64"


def peer(name):
    return PEERS / f"{name}-{bench.PINS[name]['version']}"


def install(name, match):
    """Unpack the pinned artifact whose URL contains `match`, without its top directory."""
    artifact, = [a for a in bench.PINS[name]["artifacts"] if match in a["url"]]
    target = peer(name)
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as d:
        archive = Path(d) / "archive"
        with urlopen(artifact["url"], timeout=120) as response, archive.open("wb") as f:
            shutil.copyfileobj(response, f)
        if bench.hirsel_subject.sha256_file(archive) != artifact["sha256"]:
            raise SystemExit(f"{artifact['url']} does not match pins.json")
        with tarfile.open(archive) as tar:
            tar.extractall(Path(d) / "tree", filter="data")
        top, = (Path(d) / "tree").iterdir()
        top.rename(target)


def cpu_ns(group):
    stat = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return int(stat["user_usec"]) * 1000, int(stat["system_usec"]) * 1000


def quantile(values, q):
    return sorted(values)[min(len(values) - 1, int(q * len(values)))]


def measure(subject, prep, node, loadgen_cpus):
    out = Path.cwd()
    env = bench.driver_env(prep, subject)
    platform = subject.a.platform
    rows = out / "rows.json"
    for phase in ("write", "read"):  # the read exits 1 when a row differs from its acknowledged write
        sp.run([node, HERE / "driver/recovery.mjs", platform, subject.target, phase, rows],
               env=env, check=True, timeout=60, stdout=sys.stderr)
    contents = json.dumps([[r["key"], r["row"], r["recovered"]] for r in json.loads(rows.read_text())])
    with (HERE / "portable-schedule.json").open("rb") as source, (out / "plan.jsonl").open("wb") as plan:
        sp.run([bench.REPO / "target/churn-plan", str(ACTORS)], stdin=source, stdout=plan, check=True)
    group = Path("/sys/fs/cgroup") / bench.systemd(subject.unit, "show", "-p", "ControlGroup", "--value").lstrip("/")
    name = str(group.relative_to("/sys/fs/cgroup"))
    hold = SCHEDULE["ramp_ms"] + SCHEDULE["settle_ms"]
    start_ms = int(time.time() * 1000) + 3000
    driver = sp.Popen(["taskset", "-c", loadgen_cpus, node, HERE / "driver/loadgen.mjs", "--plan", out / "plan.jsonl",
                       "--platform", platform, "--target", subject.target, "--run-id", "cell", "--out", out,
                       "--start-at", str(start_ms)], env=env, stdout=sys.stderr)
    try:
        time.sleep(max(0, (start_ms + hold) / 1000 - time.time()))
        begin, (user, system) = time.monotonic_ns(), cpu_ns(group)
        counted = sp.run(bench.hirsel_subject.count_group(name, "--", "sleep", str(SCHEDULE["hold_ms"] / 1000)),
                         check=True, capture_output=True, text=True)
        elapsed = time.monotonic_ns() - begin
        user, system = (after - before for after, before in zip(cpu_ns(group), (user, system)))
        if driver.wait(timeout=60):
            raise SystemExit(f"the load generator exited {driver.returncode}")
    finally:
        if driver.poll() is None:
            driver.kill()
            driver.wait()
    counts = bench.hirsel_subject.counted(counted.stderr)
    acked = {(actor, k): ack for actor, k, _, ack, error in
             map(json.loads, (out / "writes.jsonl").read_text().splitlines()) if ack is not None and error is None}
    planned = [(actor, k, t) for actor, _, _, writes in
               map(json.loads, (out / "plan.jsonl").read_text().splitlines()[1:])
               for k, (t, _) in enumerate(writes) if hold <= t]
    cold, warm = [], []
    for actor, k, t in planned:
        if (actor, k) in acked:
            (warm if k else cold).append(acked[actor, k] - t)
    done = len(cold) + len(warm)
    if done < 0.99 * len(planned):
        raise SystemExit(f"{subject.a.platform} acknowledged {done} of {len(planned)} planned writes")
    return {"cold_write_p50_ns": quantile(cold, .5) * 1e6, "cold_write_p99_ns": quantile(cold, .99) * 1e6,
            "warm_write_p50_ns": quantile(warm, .5) * 1e6, "warm_write_p99_ns": quantile(warm, .99) * 1e6,
            **{f"{event.replace('-', '_')}_per_write": count / done for event, count in counts.items()},
            "cpu_ns_per_write": (user + system) / done, "elapsed_ns": elapsed, "kernel_ns": system,
            # At least this long, no thread of the platform ran.
            "off_cpu_ns": max(0, elapsed - user - system),
            "peak_bytes": int((group / "memory.peak").read_text()),
            "planned_writes": len(planned), "unacknowledged_writes": len(planned) - done,
            "rows_sha256": hashlib.sha256(contents.encode()).hexdigest()}


def main():
    command, hirsel, setup, *rest = sys.argv[1:]
    setup = Path(setup).resolve()
    hirsel = Path(hirsel).resolve()  # a host refuses to run from a toolchain behind a link
    if command == "setup":
        install("node", "nodejs.org")
        install("workerd", "workerd-linux-64-")
        WORKERD.parent.mkdir(parents=True, exist_ok=True)
        if not WORKERD.exists():
            WORKERD.symlink_to(peer("workerd"))
        sp.run(["make", "-C", bench.REPO, "-f", "tools/Makefile", "churn-plan", f"HIRSEL={hirsel}"],
               check=True, stdout=sys.stderr)
        shutil.rmtree(setup / "prep", ignore_errors=True)
        prep = bench.hirsel_subject.prepare(hirsel, setup / "prep", ACTORS)
        (setup / "prep.json").write_text(json.dumps(prep))
        return
    engine, = rest
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))  # one actor holds several files and sockets
    cpus = sorted(os.sched_getaffinity(0))
    split = max(1, len(cpus) - 2)
    listed = lambda part: ",".join(map(str, part or cpus))
    a = Namespace(platform=engine, hirsel=hirsel, actors=ACTORS, subject_cpus=listed(cpus[:split][-8:]),
                  hirsel_max_places=5 * ACTORS, hirsel_idle_ms=None, hirsel_admission_ms=None)
    prep = json.loads((setup / "prep.json").read_text()) if engine == "hirsel" else None
    # `hirsel login --local` refuses a state directory below one that others may write.
    private = Path.home() / ".cache"
    private.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="actor-churn-", dir=private))
    try:
        with bench.Subject(a, work / "cell", Path.cwd(), "subject", hirsel_prep=prep) as subject:
            result = measure(subject, prep, peer("node") / "bin/node", listed(cpus[split:]))
    except RuntimeError as error:
        said = (Path.cwd() / "subject.log").read_text(errors="replace")[-800:]
        raise SystemExit(f"{error}\nthe platform said: {said}") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(json.dumps(result))


main()
