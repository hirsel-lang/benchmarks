#!/usr/bin/env python3
"""Run one release-pinned actor-churn cell or record its refusal."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import resource
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE / "apps" / "hirsel"))
sys.path.insert(0, str(REPO / "tools"))
import subject as hirsel_subject
import sync_trace

PINS = json.loads((HERE / "pins.json").read_text())
EXECUTOR = "kiln-executor.service"
LOCK = Path("/workspace/tmp/box.lock")
MEM_PERIOD_S = 5
PROTOCOL = {
    "hirsel": "Hirsel Runner WebSocket via generated TypeScript SDK",
    "workerd": "RFC 6455 WebSocket with JSON text messages",
    "rivet": "RivetKit 3.1.2 BARE actor connection over WebSocket",
}
ACK = {
    "hirsel": "Runner transact_recovered acknowledgement after Store journal commit",
    "workerd": "Durable Object SQLite write behind the output gate",
    "rivet": "Actor action response after the SQLite operation returns from the engine",
}
S3_REFUSAL = {
    "workerd": "workerd local Durable Object storage supports localDisk or inMemory",
    "rivet": "the pinned RivetKit standalone actor SQLite path uses the local native depot",
    "hirsel": "the actor-churn Hirsel arm has no S3-backed Place cell",
}


def cmd(*args, **kwargs):
    return subprocess.run(list(map(str, args)), text=True, capture_output=True, check=True, **kwargs).stdout.strip()


def check(run, name, value, limit, passed):
    run["gate"]["checks"].append({"name": name, "value": value, "limit": limit, "pass": passed})


def load1():
    return os.getloadavg()[0]


def cpu_set(spec):
    cpus = set()
    for part in spec.split(","):
        left, _, right = part.partition("-")
        first, last = int(left), int(right or left)
        if not 0 <= first <= last < os.cpu_count():
            raise ValueError(f"invalid CPU range {part!r}")
        cpus.update(range(first, last + 1))
    return cpus


def host_nodes(store, a):
    source, fs = cmd("findmnt", "-no", "SOURCE,FSTYPE", "--target", store).split()[:2]
    disk = cmd("lsblk", "-no", "PKNAME", source) if source.startswith("/dev/") else ""
    model = cmd("lsblk", "-dno", "MODEL", f"/dev/{disk}") if disk else ""
    cpu = next(l.split(":", 1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines()
               if l.startswith("model name"))
    mem = next(int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines()
               if l.startswith("MemTotal:"))
    return [{"role": role, "cpu_model": cpu, "cpus": os.cpu_count(), "cpuset": cpus,
             "memory_bytes": mem * 1024, "kernel": platform.release(),
             "storage": model or source, "filesystem": fs}
            for role, cpus in (("subject", a.subject_cpus), ("loadgen", a.loadgen_cpus))]


def systemd(unit, action, *options):
    if unit.endswith(".service"):
        return cmd(*hirsel_subject.systemctl(action, *options, unit), timeout=30)
    return cmd("systemctl", "--user", action, *options, unit, timeout=30)


def scope_pids(unit):
    cg = systemd(unit, "show", "-p", "ControlGroup", "--value")
    if not cg or cg == "/":
        return []
    root = Path("/sys/fs/cgroup") / cg.lstrip("/")
    pids = []
    try:
        for procs in root.rglob("cgroup.procs"):
            try:
                pids.extend(int(pid) for pid in procs.read_text().split())
            except OSError:
                continue
    except OSError:
        # systemd can remove an empty scope between reading ControlGroup and cgroup.procs.
        return []
    return pids


def sample_memory(unit, start_ms, out, stop):
    with out.open("w") as f:
        next_sample = time.monotonic() + MEM_PERIOD_S
        while not stop.wait(max(0, next_sample - time.monotonic())):
            next_sample = time.monotonic() + MEM_PERIOD_S
            try:
                pss = rss = 0
                t = round(time.time() * 1000 - start_ms)
                for pid in scope_pids(unit):
                    try:
                        stats = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
                    except ProcessLookupError:
                        continue
                    except FileNotFoundError:
                        continue
                    pss += next(int(l.split()[1]) for l in stats if l.startswith("Pss:")) * 1024
                    rss += next(int(l.split()[1]) for l in stats if l.startswith("Rss:")) * 1024
                entry = [t, pss or None, rss or None]
            except (OSError, StopIteration, subprocess.SubprocessError) as e:
                entry = [t, None, None, str(e)]
            f.write(json.dumps(entry) + "\n")
            f.flush()


class Subject:
    def __init__(self, a, work, out, name, trace=False, hirsel_prep=None):
        self.a = a
        self.work = work
        self.hirsel_prep = hirsel_prep
        suffix = "service" if a.platform == "hirsel" else "scope"
        self.unit = f"churn-{name}-{uuid4().hex}.{suffix}"
        self.process = None
        self.log = out / f"{name}.log"
        self.trace = out / "sync.log" if trace else None
        self.port = 0
        self.fresh = True
        port_file = work / "port"
        if a.platform == "hirsel" and port_file.is_file():
            self.fresh = False
            self.port = int(port_file.read_text().strip())
        else:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                self.port = sock.getsockname()[1]
        self.target = f"http://127.0.0.1:{self.port}"
        self.edge = None
        app = HERE / "apps" / a.platform
        env = dict(os.environ)
        if a.platform == "hirsel":
            os.umask(0o077)
            work.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.fresh:
                port_file.write_text(f"{self.port}\n")
                state, env = hirsel_subject.init_state(a.hirsel, work)
            else:
                state = work / "host"
                env = hirsel_subject.operator_env(work)
            max_places = a.hirsel_max_places or (2 * a.actors + 8)
            # The host's public listener, which serves the exposed actors. The Hub has its own port.
            self.edge = hirsel_subject.free_address()
            argv = hirsel_subject.launcher_argv(
                a.hirsel, state, max_places, self.edge.split(":")[1],
                idle_ms=a.hirsel_idle_ms, admission_ms=a.hirsel_admission_ms,
            )
        elif a.platform == "workerd":
            directory = work / "do"
            directory.mkdir(parents=True, exist_ok=True)
            binary = app / "node_modules/@cloudflare/workerd-linux-64/bin/workerd"
            argv = [binary, "serve", app / "config.capnp", "--directory-path", f"do={directory}",
                    "--socket-addr", f"http=127.0.0.1:{self.port}"]
        else:
            home = work / "home"
            home.mkdir(parents=True, exist_ok=True)
            env = {k: v for k, v in env.items() if not k.startswith("RIVET_")}
            # RivetKit's local engine resolves its data directory under this per-cell home.
            env.update({"HOME": str(home), "RIVET_RUN_ENGINE_HOST": "127.0.0.1",
                        "RIVET_RUN_ENGINE_PORT": str(self.port), "RIVET_LOG_LEVEL": "warn"})
            argv = [a.node, app / "server.mjs"]
        if self.trace:
            argv = sync_trace.strace_argv(self.trace, argv, seccomp_bpf=True)
        pinned = ["taskset", "-c", a.subject_cpus, *map(str, argv)]
        if a.platform == "hirsel":
            self.argv = hirsel_subject.host_service(self.unit, env, pinned, retain_failure=trace)
        else:
            self.argv = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={self.unit}", *pinned]
        self.env = env

    def __enter__(self):
        with self.log.open("w") as log:
            self.process = subprocess.Popen(self.argv, env=self.env, stdout=log, stderr=log)
        try:
            if self.a.platform == "hirsel":
                listen = f"127.0.0.1:{self.port}"
                if self.fresh:
                    hirsel_subject.deploy(
                        self.a.hirsel, self.work,
                        self.hirsel_prep,
                        listen, process=self.process,
                    )
                else:
                    hirsel_subject.wait_ready(listen, process=self.process)
                return self
            until = time.monotonic() + 35
            while self.process.poll() is None and time.monotonic() < until:
                try:
                    with socket.create_connection(("127.0.0.1", self.port), timeout=0.25):
                        return self
                except OSError:
                    time.sleep(0.1)
            raise RuntimeError(f"subject did not start; see {self.log.name}")
        except BaseException:
            self.__exit__()
            raise

    def _wait_drained(self, limit=5.0):
        deadline = time.monotonic() + limit
        while scope_pids(self.unit) and time.monotonic() < deadline:
            time.sleep(0.05)
        if scope_pids(self.unit):
            return False
        if self.a.platform == "hirsel":
            lock_path = self.work / "host" / "launcher.lock"
            if lock_path.is_file():
                while time.monotonic() < deadline:
                    try:
                        with lock_path.open("r+") as f:
                            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            fcntl.flock(f, fcntl.LOCK_UN)
                        return True
                    except BlockingIOError:
                        time.sleep(0.05)
                return False
        return True

    def kill(self):
        if not scope_pids(self.unit):
            raise RuntimeError("subject cgroup is empty before SIGKILL")
        systemd(self.unit, "kill", "--signal=SIGKILL", "--kill-whom=all")
        returncode = self.process.wait(timeout=15)
        if self.unit.endswith(".service"):
            # systemd-run --wait returns 255 for a signalled service. Check the
            # service's wait status before releasing the failed transient unit.
            status = systemd(self.unit, "show", "-p", "ExecMainCode,ExecMainStatus")
            fields = dict(line.split("=", 1) for line in status.splitlines())
            if (int(fields["ExecMainCode"]), int(fields["ExecMainStatus"])) != (os.CLD_KILLED, signal.SIGKILL):
                raise RuntimeError(f"expected SIGKILL for {self.unit}, got {status}")
        elif returncode not in (-signal.SIGKILL, 128 + signal.SIGKILL):
            raise RuntimeError(f"scope launcher returned {returncode} after SIGKILL")
        if not self._wait_drained():
            raise RuntimeError("subject cgroup is still populated after SIGKILL")

    def __exit__(self, *_):
        if self.process is not None and self.process.poll() is None:
            # RivetKit can outlive its engine while trying to reconnect locally.
            # The scope owns only this cell, and all evidence has already been saved.
            if scope_pids(self.unit):
                systemd(self.unit, "kill", "--signal=SIGKILL", "--kill-whom=all")
            self.process.wait(timeout=15)
            if not self._wait_drained():
                raise RuntimeError(f"subject cgroup is still populated; see {self.log.name}")
        if self.trace and self.unit.endswith(".service"):
            if systemd(self.unit, "show", "-p", "ActiveState", "--value") == "failed":
                systemd(self.unit, "reset-failed")


def driver_env(hirsel_prep, subject):
    env = dict(os.environ)
    if hirsel_prep is not None:
        env["HIRSEL_SDK"] = hirsel_prep["sdk"]
        env["HIRSEL_EDGE"] = subject.edge
    return env


def recovery(a, work, out, run, hirsel_prep=None):
    def stage(subject, phase):
        evidence = out / f"recovery-{phase}.json"
        with (out / f"recovery-{phase}.log").open("w") as log:
            subprocess.run(
                [a.node, HERE / "driver/recovery.mjs", a.platform, subject.target, phase, evidence],
                env=driver_env(hirsel_prep, subject),
                stdout=log, stderr=subprocess.STDOUT, timeout=60, check=True,
            )
        return json.loads(evidence.read_text())

    with Subject(a, work, out, "before-kill", trace=True, hirsel_prep=hirsel_prep) as subject:
        acknowledged = stage(subject, "write")
        subject.kill()
    with Subject(a, work, out, "after-kill", hirsel_prep=hirsel_prep) as subject:
        recovered = stage(subject, "read")
    counts = sync_trace.parse_strace(out / "sync.log")
    syncs = counts["total"]
    wanted = {(r["key"], r["row"]): r["acknowledged"] for r in acknowledged}
    actual = {(r["key"], r["row"]): r["recovered"] for r in recovered}
    max_per_commit = getattr(a, "max_syncs_per_commit", sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT)
    budget = sync_trace.check_sync_budget(
        syncs,
        len(wanted),
        min_per_commit=sync_trace.DEFAULT_MIN_SYNCS_PER_COMMIT,
        max_per_commit=max_per_commit,
        require_sync=True,
    )
    passed = len(wanted) == 32 and actual == wanted and budget["ok"]
    evidence = {"signal": "SIGKILL", "scope_empty": True, "acknowledged_rows": len(wanted),
                "matching_rows": sum(actual.get(k) == v for k, v in wanted.items()),
                "sync_syscalls": syncs, "sync_breakdown": counts,
                "sync_budget": budget, "pass": passed}
    (out / "recovery.json").write_text(json.dumps(evidence, indent=2) + "\n")
    check(run, "local_recovery", evidence,
          f"32 matching rows and syncs/commit in [1.00, {max_per_commit:.2f}]", passed)
    if passed:
        run["durability"]["kill_drill"] = "recovery.json"
    return passed


def cell(a, work, out, run, deadline, hirsel_prep=None):
    w = json.loads((HERE / "schedule.json").read_text())
    with (HERE / "schedule.json").open("rb") as source, (out / "plan.jsonl").open("wb") as plan:
        subprocess.run([REPO / "target/churn-plan", str(a.actors)], stdin=source, stdout=plan, check=True)
    with Subject(a, work / "cell", out, "subject", hirsel_prep=hirsel_prep) as subject:
        # The recovery drill and startup may have raised the one-minute average.
        def busy(load):
            return load >= 1 or (a.start_load1 < 1 and round(load, 2) >= a.start_load1)

        while busy(load1()) and deadline - time.monotonic() > 575:
            time.sleep(5)
        l1 = load1()
        check(run, "host_load1_at_start", round(l1, 2), 2, l1 < 2)
        check(run, "bazelbox_load1_at_start", round(l1, 2), 1, l1 < 1)
        if a.start_load1 < 1:
            check(run, "requested_load1_at_start", round(l1, 2), a.start_load1, round(l1, 2) < a.start_load1)
        if busy(l1) or deadline - time.monotonic() < 555:
            run["refusals"].append("start gate or remaining lease time prevented the timed workload")
            return
        start_ms = int(time.time() * 1000) + 5000
        stop = threading.Event()
        sampler = threading.Thread(target=sample_memory,
                                   args=(subject.unit, start_ms, out / "mem.jsonl", stop))
        sampler.start()
        drivers = []
        try:
            for i in range(a.loadgen_shards):
                unit = f"churn-loadgen-{uuid4().hex}.scope"
                argv = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                        "taskset", "-c", a.loadgen_cpus, a.node, HERE / "driver/loadgen.mjs",
                        "--plan", out / "plan.jsonl", "--platform", a.platform, "--target",
                        subject.target, "--run-id", "cell", "--out", out, "--start-at", str(start_ms)]
                suffix = "" if a.loadgen_shards == 1 else f".{i}"
                if a.loadgen_shards > 1:
                    argv += ["--shard", f"{i}/{a.loadgen_shards}"]
                with (out / f"loadgen{suffix}.log").open("w") as log:
                    driver = subprocess.Popen(argv, env=driver_env(hirsel_prep, subject), stdout=log, stderr=subprocess.STDOUT)
                drivers.append((unit, driver))

            if a.measure_device:
                group = Path("/sys/fs/cgroup") / systemd(subject.unit, "show", "-p", "ControlGroup",
                                                        "--value").lstrip("/")
                # Wait until each scope has exec'd Node before looking up its cgroup.
                groups = []
                for _, driver in drivers:
                    while driver.poll() is None and time.time() * 1000 < start_ms:
                        if Path(f"/proc/{driver.pid}/exe").resolve().name == "node":
                            cgroup = Path(f"/proc/{driver.pid}/cgroup").read_text().strip().split("::", 1)[1]
                            groups.append((cgroup.lstrip("/") or ".", str(driver.pid)))
                            break
                        time.sleep(0.02)
                if len(groups) != len(drivers):
                    raise RuntimeError("could not find every driver cgroup before the churn plan started")
                start = start_ms + w["ramp_ms"] + w["settle_ms"]
                device = (Path("/sys/block") / a.measure_device).resolve(strict=True)
                command = [REPO / "target/counters", device.relative_to("/sys/devices"),
                           str(start), str(w["hold_ms"]), str(os.sysconf("SC_CLK_TCK")),
                           group.relative_to("/sys/fs/cgroup"), *(v for pair in groups for v in pair)]
                with subprocess.Popen(command, stdout=subprocess.PIPE) as counters:
                    try:
                        wait_for_drivers(subject, drivers, deadline)
                        raw, _ = counters.communicate(timeout=max(1, deadline - time.monotonic()))
                    finally:
                        if counters.poll() is None:
                            counters.terminate()
                    if counters.returncode:
                        raise RuntimeError(f"counter sampler exited {counters.returncode}")
                    reading = json.loads(raw)
                reading["device"] = a.measure_device
                (out / "hold-counters.json").write_text(json.dumps(reading, indent=2) + "\n")
            else:
                wait_for_drivers(subject, drivers, deadline)
        finally:
            stop.set()
            sampler.join()
            for unit, driver in drivers:
                if driver.poll() is None:
                    systemd(unit, "stop")
                    driver.wait(timeout=15)


def wait_for_drivers(subject, drivers, deadline):
    while True:
        codes = [driver.poll() for _, driver in drivers]
        if subject.process.poll() is not None:
            raise RuntimeError(f"subject exited {subject.process.returncode}; see subject.log")
        if any(code for code in codes):
            raise RuntimeError(f"load generator exit statuses {codes}; see loadgen logs")
        if all(code == 0 for code in codes):
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("load generator reached the lease deadline")
        time.sleep(1)


def wait_for_executor():
    invocation = cmd("systemctl", "show", "-p", "InvocationID", "--value", EXECUTOR)
    result = subprocess.run(
        ["sudo", "-n", "journalctl", "--no-pager", "-o", "cat",
         f"_SYSTEMD_INVOCATION_ID={invocation}",
         "--grep=Worker registered with scheduler|Executing command", "--lines=1"],
        capture_output=True, text=True, timeout=10,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def executor_subprocesses(allow_inactive=False):
    cg = cmd("systemctl", "show", "-p", "ControlGroup", "--value", EXECUTOR)
    if not cg or cg == "/":
        if allow_inactive:
            return set()
        raise RuntimeError("executor cgroup is unavailable")
    root = Path("/sys/fs/cgroup") / cg.lstrip("/")
    pid = cmd("systemctl", "show", "-p", "MainPID", "--value", EXECUTOR)
    executing = set()
    for procs in root.rglob("cgroup.procs"):
        try:
            executing.update(procs.read_text().split())
        except OSError:
            continue
    executing.discard(pid)
    return executing


def leased_cell(a, work, out, run, hirsel_prep=None):
    if not socket.gethostname().split(".")[0].startswith("bazelbox-"):
        run["refusals"].append("timed single-host cells require a bazelbox lease")
        l1 = load1()
        check(run, "host_load1_observed", round(l1, 2), 2, l1 < 2)
        return
    if a.wait_idle_s > 0:
        idle_deadline = time.monotonic() + a.wait_idle_s
        while time.monotonic() < idle_deadline:
            if cmd("systemctl", "is-active", EXECUTOR) == "active" and not executor_subprocesses():
                break
            time.sleep(2)
    with LOCK.open("r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            run["refusals"].append("bazelbox lease is held by another lane")
            return
        cmd("systemctl", "is-active", EXECUTOR)
        # Type=simple may be active before NativeLink can receive the drain broadcast.
        ready_deadline = time.monotonic() + 150
        while not wait_for_executor():
            if time.monotonic() >= ready_deadline:
                run["refusals"].append("executor did not register before the drain")
                return
            time.sleep(1)
        if not a.graceful_drain:
            executing = executor_subprocesses()
            check(run, "executor_subprocesses_before_drain", len(executing), 0, not executing)
            if executing:
                l1 = load1()
                check(run, "host_load1_observed", round(l1, 2), 2, l1 < 2)
                return
        started = time.monotonic()
        try:
            cmd("sudo", "-n", "systemctl", "stop", EXECUTOR, timeout=360 if a.graceful_drain else 150)
            inactive = cmd("systemctl", "show", "-p", "ActiveState", "--value", EXECUTOR)
            check(run, "executor_drained", inactive, "inactive", inactive == "inactive")
            if inactive != "inactive":
                return
            remaining = executor_subprocesses(allow_inactive=True)
            check(run, "executor_subprocesses_after_drain", len(remaining), 0, not remaining)
            if remaining:
                return
            while load1() >= 1 and time.monotonic() < started + 520:
                time.sleep(5)
            l1 = load1()
            check(run, "bazelbox_load1_after_drain", round(l1, 2), 1, l1 < 1)
            if l1 < 1 and recovery(a, work / "recovery", out, run, hirsel_prep=hirsel_prep):
                cell(a, work, out, run, started + 1130, hirsel_prep=hirsel_prep)
        finally:
            cmd("sudo", "-n", "systemctl", "start", "--no-block", EXECUTOR, timeout=15)
            until = time.monotonic() + 50
            while time.monotonic() < until:
                active = cmd("systemctl", "show", "-p", "ActiveState", "--value", EXECUTOR)
                if active == "active":
                    break
                time.sleep(1)
            elapsed = round(time.monotonic() - started, 2)
            check(run, "drain_window_s", elapsed, 1200, elapsed <= 1200)
            check(run, "executor_restored", active, "active", active == "active")
            until = time.monotonic() + 150
            while active == "active" and time.monotonic() < until:
                if wait_for_executor():
                    check(run, "executor_reconnected", True, True, True)
                    break
                time.sleep(1)
            else:
                check(run, "executor_reconnected", False, True, False)


def ensure_open_files(run):
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    required = 65536
    if soft < required <= hard or (soft < required and hard == resource.RLIM_INFINITY):
        resource.setrlimit(resource.RLIMIT_NOFILE, (required, hard))
        soft = required
    check(run, "open_files_soft_limit", soft, required,
          soft >= required or soft == resource.RLIM_INFINITY)
    if soft < required and soft != resource.RLIM_INFINITY:
        raise RuntimeError("open-file limit is too low for the full actor matrix")


def predeploy_one(a, work, log_path, hirsel_prep):
    os.umask(0o077)
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (work / "port").write_text(f"{port}\n")
    state, env = hirsel_subject.init_state(a.hirsel, work)
    max_places = a.hirsel_max_places or (2 * a.actors + 8)
    argv = hirsel_subject.launcher_argv(
        a.hirsel, state, max_places, hirsel_subject.free_address().split(":")[1],
        idle_ms=a.hirsel_idle_ms,
        admission_ms=a.hirsel_predeploy_admission_ms or a.hirsel_admission_ms,
    )
    unit = f"churn-predeploy-{uuid4().hex}.service"
    full_argv = hirsel_subject.host_service(unit, env, ["taskset", "-c", a.subject_cpus, *argv])
    with log_path.open("w") as log:
        proc = subprocess.Popen(full_argv, env=env, stdout=log, stderr=log)
    try:
        hirsel_subject.deploy(
            a.hirsel, work, hirsel_prep,
            f"127.0.0.1:{port}", process=proc,
        )
    finally:
        if proc.poll() is None:
            if scope_pids(unit):
                systemd(unit, "kill", "--signal=SIGTERM", "--kill-whom=all")
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                if scope_pids(unit):
                    systemd(unit, "kill", "--signal=SIGKILL", "--kill-whom=all")
                proc.wait(timeout=15)
        if scope_pids(unit):
            raise RuntimeError(f"predeploy scope {unit} is still populated")


def predeploy_hirsel(a, work, out, hirsel_prep):
    """Assemble and deploy the Hub and Actor template before acquiring the bazelbox drain window.
    No actors are created during predeploy; both recovery/ and cell/ start with zero actors.
    The two states share nothing but the recipes, so they deploy at the same time."""
    with ThreadPoolExecutor(2) as pool:
        for done in [pool.submit(predeploy_one, a, work / name, out / f"predeploy-{name}.log", hirsel_prep)
                     for name in ("recovery", "cell")]:
            done.result()


def run_cell(a):
    os.umask(0o077)
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    store = a.store.resolve()
    work = store / out.name
    run = {
        "case": f"churn/single-host/{a.arm}/{a.placement}/n={a.actors}",
        "subject": PINS[a.platform],
        "peers": [PINS["node"]],
        "protocol": PROTOCOL[a.platform],
        "host": {"topology": "single-host", "nodes": host_nodes(store, a)},
        "gate": {"checks": []}, "refusals": [],
        "reproduce": {"command": shlex.join(["python3", "actor-churn/bench.py", *sys.argv[1:]])},
        "harness": {
            "repo": "https://github.com/hirsel-lang/benchmarks",
            "commit": cmd("git", "-C", REPO, "rev-parse", "HEAD"),
            "dirty": bool(cmd("git", "-C", REPO, "status", "--porcelain", "--", "actor-churn", "schema")),
        },
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "durability": {"arm": a.arm, "ack_contract": ACK[a.platform], "kill_drill": None},
    }
    if a.loadgen_shards > 1:
        run["loadgen_shards"] = a.loadgen_shards
        run["case"] += f"/loadgen-shards={a.loadgen_shards}"
    try:
        if a.arm == "object-store":
            run["refusals"].append(S3_REFUSAL[a.platform])
        elif a.platform == "hirsel":
            expected_node = "v" + PINS["node"]["version"]
            actual_node = cmd(a.node, "--version")
            check(run, "node_version", actual_node, expected_node, actual_node == expected_node)
            hirsel_path = a.hirsel.resolve()
            if not os.access(hirsel_path, os.X_OK):
                raise RuntimeError(f"hirsel binary is not executable: {hirsel_path}")
            if actual_node == expected_node:
                ensure_open_files(run)
                work.mkdir(mode=0o700, exist_ok=False)
                hirsel_prep = hirsel_subject.prepare(
                    hirsel_path, work / "prep", a.actors, placement=a.placement,
                )
                shutil.copy2(Path(hirsel_prep["ts_protocol"]) / "frame.js", out / "sdk-protocol-frame.js")
                pin = PINS["hirsel"]
                released = (a.hirsel_tag == pin["release"]["tag"] and
                            a.hirsel_source_commit == pin["release"]["source_commit"])
                tag = a.hirsel_tag or f"main-{a.hirsel_source_commit[:8]}"
                max_places = a.hirsel_max_places or (2 * a.actors + 8)
                settings = {
                    "placement": a.placement,
                    "host.metadata_bytes": hirsel_subject.metadata_bytes(max_places),
                    "hub_recipe": hirsel_prep["hub_recipe"],
                    "actor_recipe": hirsel_prep["actor_recipe"],
                    "sdk_ts_protocol_frame_js_sha256": hirsel_prep["frame_js_sha256"],
                }
                if a.hirsel_idle_ms is not None:
                    settings["host.idle_ms"] = a.hirsel_idle_ms
                if a.hirsel_admission_ms is not None:
                    settings["host.operator.admission_ms"] = a.hirsel_admission_ms
                if a.hirsel_predeploy_admission_ms is not None:
                    settings["predeploy.host.operator.admission_ms"] = a.hirsel_predeploy_admission_ms
                binary = {"url": f"file://{hirsel_path}", "sha256": hirsel_prep["hirsel_sha256"]}
                if released:
                    # The binary was extracted from the pinned archive; the runner verifies both hashes.
                    run["subject"] = dict(pin, artifacts=[*pin["artifacts"], binary], settings=settings)
                else:
                    run["subject"] = {
                        "name": "hirsel",
                        "version": tag,
                        "release": {
                            "tag": tag,
                            "source_commit": a.hirsel_source_commit,
                            "prerelease": True,
                        },
                        "artifacts": [binary],
                        "settings": settings,
                    }
                run["protocol"] = f"Hirsel Runner WebSocket ({hirsel_prep['subprotocol']}) via generated TypeScript SDK"
                run["durability"]["ack_contract"] = "Runner transact_recovered acknowledgement after Store journal commit"
                check(run, "hirsel_sdk_subprotocol", hirsel_prep["subprotocol"], "non-empty", bool(hirsel_prep["subprotocol"]))
                predeploy_hirsel(a, work, out, hirsel_prep)
                leased_cell(a, work, out, run, hirsel_prep=hirsel_prep)
        else:
            expected_node = "v" + PINS["node"]["version"]
            actual_node = cmd(a.node, "--version")
            check(run, "node_version", actual_node, expected_node, actual_node == expected_node)
            app = HERE / "apps" / a.platform
            package = PINS[a.platform]["name"]
            actual_peer = json.loads((app / "node_modules" / package / "package.json").read_text())["version"]
            expected_peer = PINS[a.platform]["version"]
            check(run, "peer_version", actual_peer, expected_peer, actual_peer == expected_peer)
            if actual_node == expected_node and actual_peer == expected_peer:
                ensure_open_files(run)
                work.mkdir(mode=0o700, exist_ok=False)
                leased_cell(a, work, out, run)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as e:
        run["refusals"].append(f"{type(e).__name__}: {e}")
    finally:
        first_writes_file = "writes.jsonl" if a.loadgen_shards == 1 else "writes.0.jsonl"
        if not (out / first_writes_file).is_file():
            run["protocol"] += "; no timed session evidence"
        (out / "run.json").write_text(json.dumps(run, indent=2) + "\n")
    raw = subprocess.check_output([REPO / "target/judge", "churn", out], cwd=out)
    receipt = json.loads(raw)
    (out / "receipt.json").write_bytes(raw)
    print(json.dumps({key: receipt[key] for key in ("case", "qualified", "refusals")}))
    return 0 if receipt["qualified"] else 3


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--topology", choices=["single-host", "terraform-azure"], required=True)
    ap.add_argument("--platform", choices=sorted(PINS.keys() & PROTOCOL.keys()))
    ap.add_argument("--actors", type=int)
    ap.add_argument("--arm", choices=["local-fsync", "object-store"], default="local-fsync")
    ap.add_argument("--placement", choices=["dedicated", "packed"], default="dedicated")
    ap.add_argument("--store", type=Path, help="existing directory on the disk under test")
    ap.add_argument("--out", type=Path, help="new directory for raw data and the receipt")
    ap.add_argument("--subject-cpus")
    ap.add_argument("--loadgen-cpus")
    ap.add_argument("--loadgen-shards", type=int, default=1, help="partition the plan across Node processes")
    ap.add_argument("--measure-device", help="block device for write-completion and CPU counters during the hold")
    ap.add_argument("--node", default="node", help="path to pinned Node")
    ap.add_argument("--start-load1", type=float, default=1.0, help="stricter load ceiling for timed start")
    ap.add_argument("--hirsel", type=Path, help="path to built Hirsel toolchain binary (source-bound run)")
    ap.add_argument("--hirsel-source-commit", help="exact 40-hex Hirsel source commit SHA")
    ap.add_argument("--hirsel-tag", help="tag/label for source-bound Hirsel receipt")
    ap.add_argument("--hirsel-idle-ms", type=int, help="host.idle_ms override for Hirsel launcher")
    ap.add_argument("--hirsel-max-places", type=int, help="Place count funded by host.metadata_bytes")
    ap.add_argument("--hirsel-admission-ms", type=int, help="host.operator.admission_ms override for Hirsel launcher")
    ap.add_argument("--hirsel-predeploy-admission-ms", type=int,
                    help="host.operator.admission_ms override for untimed Hirsel predeployment only")
    ap.add_argument("--wait-idle-s", type=int, default=0,
                    help="seconds to wait for kiln-executor to become idle before acquiring the box lock")
    ap.add_argument("--graceful-drain", action="store_true",
                    help="drain kiln-executor via NativeLink drain_on_shutdown (measuring.md) instead of refusing on active pool work")
    ap.add_argument("--max-syncs-per-commit", type=float, default=sync_trace.DEFAULT_MAX_SYNCS_PER_COMMIT,
                    help="upper-bound sync-per-commit budget during the SIGKILL recovery drill")
    a = ap.parse_args()
    if a.topology == "terraform-azure":
        azure = HERE / "infra/azure"
        subprocess.run(["terraform", "fmt", "-check", str(azure)], check=True)
        sys.exit(subprocess.run(["terraform", f"-chdir={azure}", "validate"]).returncode)
    if not all((a.platform, a.actors, a.store, a.out, a.subject_cpus, a.loadgen_cpus)):
        ap.error("single-host needs --platform, --actors, --store, --out, --subject-cpus and --loadgen-cpus")
    if not 0 < a.start_load1 <= 1:
        ap.error("--start-load1 must be in (0, 1]")
    if a.placement == "packed" and a.platform != "hirsel":
        ap.error("packed placement applies only to Hirsel")
    if (a.hirsel is not None) != (a.platform == "hirsel"):
        ap.error("--hirsel is required for, and applies only to, --platform hirsel")
    if a.hirsel is not None:
        if not a.hirsel_source_commit or not re.fullmatch(r"[0-9a-f]{40}", a.hirsel_source_commit):
            ap.error("--hirsel requires --hirsel-source-commit with a 40-hex SHA")
    if a.hirsel_predeploy_admission_ms is not None:
        if a.platform != "hirsel" or a.hirsel_predeploy_admission_ms <= 0:
            ap.error("--hirsel-predeploy-admission-ms requires Hirsel and a positive duration")
    if not 1000 <= a.actors <= 10000:
        ap.error("--actors must be between 1000 and 10000")
    subject, loadgen = cpu_set(a.subject_cpus), cpu_set(a.loadgen_cpus)
    if subject & loadgen or not (subject | loadgen) <= os.sched_getaffinity(0):
        ap.error("CPU sets must be disjoint and allowed by this process's affinity")
    if not 1 <= a.loadgen_shards <= len(loadgen):
        ap.error("choose between one load generator and one per load-generator CPU")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(run_cell(a))


if __name__ == "__main__":
    main()
