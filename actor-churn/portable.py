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
import socket
import threading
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


def cores():
    allowed = os.sched_getaffinity(0)
    hybrid = Path("/sys/devices/cpu_core/cpus")
    if hybrid.exists():
        allowed &= bench.cpu_set(hybrid.read_text().strip())
    if len(allowed) < 3:
        raise SystemExit("need separate subject and load generator cores")
    return sorted(allowed)


def cpu_ns(group):
    stat = dict(line.split() for line in (group / "cpu.stat").read_text().splitlines())
    return int(stat["user_usec"]) * 1000, int(stat["system_usec"]) * 1000


def quantile(values, q):
    return sorted(values)[min(len(values) - 1, int(q * len(values)))]


def verified_rows(written, recovered):
    def values(path, field):
        return {(r["key"], r["row"]): r[field] for r in json.loads(path.read_text())}
    rows = values(written, "acknowledged")
    if len(rows) != 32 or rows != values(recovered, "recovered"):
        raise RuntimeError("expected 32 distinct acknowledged rows to read back")
    return json.dumps([[key, row, rows[key, row]] for key, row in sorted(rows)])


def probe_rows(node, platform, target, phase, output, env):
    probe = sp.run([node, HERE / "driver/recovery.mjs", platform, target, phase, output],
                   env=env, timeout=60, stdout=sys.stderr, stderr=sp.PIPE, text=True)
    if probe.returncode:
        # The runner keeps only the last part of stderr. Keep the error ahead of the Node stack.
        reason = probe.stderr.split("\n    at ", 1)[0].strip()
        raise SystemExit(f"{platform} recovery {phase} exited {probe.returncode}: {reason}")


def measure(subject, prep, node, loadgen_cpus):
    out = Path.cwd()
    env = bench.driver_env(prep, subject)
    platform = subject.a.platform
    rows = out / "rows.json"
    written = out / "written.json"
    for phase in ("write", "read"):  # the read exits 1 when a row differs from its acknowledged write
        probe_rows(node, platform, subject.target, phase, written if phase == "write" else rows, env)
    contents = verified_rows(written, rows)
    with (HERE / "portable-schedule.json").open("rb") as source, (out / "plan.jsonl").open("wb") as plan:
        sp.run([bench.REPO / "target/churn-plan", str(ACTORS)], stdin=source, stdout=plan, check=True)
    group = Path("/sys/fs/cgroup") / bench.systemd(subject.unit, "show", "-p", "ControlGroup", "--value").lstrip("/")
    name = str(group.relative_to("/sys/fs/cgroup"))
    hold = SCHEDULE["ramp_ms"] + SCHEDULE["settle_ms"]
    load = bench.load1()
    start_ms = int(time.time() * 1000) + 3000
    stop = threading.Event()
    sampler = threading.Thread(target=bench.sample_memory, args=(subject.unit, start_ms, out / "mem.jsonl", stop))
    driver = sp.Popen(["taskset", "-c", loadgen_cpus, node, HERE / "driver/loadgen.mjs", "--plan", out / "plan.jsonl",
                       "--platform", platform, "--target", subject.target, "--run-id", "cell", "--out", out,
                       "--start-at", str(start_ms)], env=env, stdout=sys.stderr)
    sampler.start()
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
        stop.set()
        sampler.join()
        if driver.poll() is None:
            driver.kill()
            driver.wait()
    counts = bench.hirsel_subject.counted(counted.stderr)
    report = delivery(out, hold)
    samples = [pss for t, pss, _ in map(json.loads, (out / "mem.jsonl").read_text().splitlines())
               if hold <= t < hold + SCHEDULE["hold_ms"] and pss is not None]
    revision = subject.a.hirsel.parent / "revision"
    report.update(box=socket.gethostname(), load1=load,
                  pss_mean_bytes=sum(samples) / len(samples) if samples else None,
                  commit=revision.read_text().strip() if prep and revision.exists() else None,
                  kit=prep["hirsel_sha256"] if prep else None)
    done = report["acknowledged"]
    report.update(elapsed_ns=elapsed, kernel_ns=system, off_cpu_ns=max(0, elapsed - user - system),
                  peak_bytes=int((group / "memory.peak").read_text()),
                  rows_sha256=hashlib.sha256(contents.encode()).hexdigest(),
                  state_verified=True, durability="local-fsync",
                  schedule=bench.hirsel_subject.sha256_file(out / "plan.jsonl"),
                  resources=f"subject={subject.a.subject_cpus} driver={loadgen_cpus}",
                  topology="loopback", placement="packed" if prep else "dedicated",
                  runtime="hirsel" if prep else f"workerd {bench.PINS['workerd']['version']}")
    if done:
        report.update({f"{event.replace('-', '_')}_per_write": count / done for event, count in counts.items()})
        report["cpu_ns_per_write"] = (user + system) / done
    return report


def delivery(out, hold):
    plan = [json.loads(line) for line in (out / "plan.jsonl").read_text().splitlines()[1:]]
    writes = {(actor, k): (sent, ack, error) for actor, k, sent, ack, error in
              map(json.loads, (out / "writes.jsonl").read_text().splitlines())}
    opens = [json.loads(line) for line in (out / "opens.jsonl").read_text().splitlines()]
    opened = {actor for actor, _, _, end, error in opens if end is not None and error is None}
    refused = sum(error is not None for _, _, _, _, error in opens)
    clocks = {f"{kind}_{clock}": [] for kind in ("create", "warm") for clock in ("planned", "send")}
    planned = admitted = sent = errors = acked = late = creates = 0
    first_error = None
    for actor, _, _, ops in plan:
        for k, (t, _) in enumerate(ops):
            if not hold <= t < hold + SCHEDULE["hold_ms"]:
                continue
            planned += 1
            creates += k == 0
            admitted += actor in opened
            if (actor, k) not in writes or writes[actor, k][0] is None:
                continue
            sent += 1
            start, ack, error = writes[actor, k]
            if error is not None:
                errors += 1
                if first_error is None:
                    first_error = dict(actor=actor, write=k, error=error)
            elif ack is not None:
                acked += 1
                late += ack - t > SCHEDULE["slow_ms"]
                kind = "warm" if k else "create"
                clocks[kind + "_planned"].append(ack - t)
                clocks[kind + "_send"].append(ack - start)
    return dict(planned=planned, opened=admitted, sent=sent, unsent=planned - sent,
                acknowledged=acked, errors=errors, late=late, admission_errors=refused + len({a[0] for a in plan} - opened),
                actors_planned=len(plan), actors_opened=len(opened), unacked=sent - errors - acked,
                first_write_error=first_error,
                first_durable_ack_ok=creates > 0 and len(clocks["create_planned"]) == creates,
                **{f"{name}_p{q}_ns": round(quantile(xs, q / 100) * 1e6)
                   for name, xs in clocks.items() if xs for q in (50, 95, 99)})


def qualified(r):
    return (0 < r["planned"] == r["opened"] and not r["admission_errors"]
            and r["sent"] + r["unsent"] == r["planned"]
            and r["acknowledged"] + r["errors"] <= r["sent"]
            and r["planned"] - r["acknowledged"] + r["late"] <= r["planned"] // 100
            and r["first_durable_ack_ok"] and r["state_verified"])


def main():
    bench.hirsel_subject.stop_on_signal()
    os.environ.setdefault("HIRSEL_MAX_JOBS", "8")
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
    cpus = cores()
    os.sched_setaffinity(0, cpus)
    split = max(1, len(cpus) - 2)
    listed = lambda part: ",".join(map(str, part or cpus))
    a = Namespace(platform=engine, hirsel=hirsel, actors=ACTORS, subject_cpus=listed(cpus[:split][-8:]),
                  hirsel_max_places=5 * ACTORS, hirsel_idle_ms=2000, hirsel_admission_ms=None)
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
    result["qualified"] = qualified(result)
    print(json.dumps(result))
    if not result["qualified"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
