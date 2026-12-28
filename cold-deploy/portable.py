#!/usr/bin/env python3
"""Time how long an App takes to serve its first actor, and print the figures as one JSON line.

portable.py setup HIRSEL SETUP                     build the Hub and actor recipes
portable.py run HIRSEL SETUP hirsel  deploy once, commit data, restart and read it back"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import threading
import time
from urllib.request import Request, urlopen
from uuid import uuid4

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "actor-churn"))
import portable as churn  # noqa: E402
from bench import hirsel_subject as subject  # noqa: E402

os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")  # the runner does not pass it on
subject.USER_SERVICES = True  # the runner's children cannot gain root

CHILDREN = 10000


def end_slice(name):
    """Stop every unit in a slice, and kill what is left of it when systemd does not finish in time."""
    try:
        sp.run(subject.systemctl("stop", name), check=False, timeout=100)
    except sp.TimeoutExpired:
        sp.run(subject.systemctl("kill", "--signal=SIGKILL", name), check=False, timeout=15)
        sp.run(subject.systemctl("stop", name), check=False, timeout=30)


def guard(name):
    """Start a process in its own session that ends the slice once this one is gone, even after SIGKILL.

    It waits on a pipe that only this process holds open."""
    return sp.Popen([sys.executable, "-B", __file__, "guard", name], stdin=sp.PIPE, stdout=sp.DEVNULL,
                    stderr=sp.DEVNULL, start_new_session=True)


class Host:
    """One `hirsel host run` over `work`, in a slice of its own that every process it starts shares."""

    def __init__(self, hirsel, work, state, env, edge, listen):
        name = uuid4().hex
        self.slice, self.unit, self.listen = f"colddeploy{name}.slice", f"cold-deploy-{name}.service", listen
        self.ready, self.status = None, None
        self.counts, self.process = None, None
        self.guard = guard(self.slice)
        try:
            self.start(hirsel, work, state, env, edge)
        except BaseException:
            self.stop()
            raise

    def start(self, hirsel, work, state, env, edge):
        sp.run(subject.systemctl("start", self.slice), check=True)
        group = sp.check_output(subject.systemctl("show", self.slice, "-p", "ControlGroup", "--value"), text=True)
        self.group = Path("/sys/fs/cgroup") / group.strip().lstrip("/")
        self.counts = sp.Popen(subject.count_group(self.group.relative_to("/sys/fs/cgroup")), stderr=sp.PIPE, text=True)
        self.begin = time.monotonic_ns()
        self.process = sp.Popen(
            subject.host_service(self.unit, env, ["taskset", "-c", ",".join(map(str, sorted(os.sched_getaffinity(0)))),
                                                     *subject.launcher_argv(hirsel, state, 1000, edge)], group=self.slice, run_limit="20m"),
            env=env, stdout=(work / "host.log").open("ab"), stderr=sp.STDOUT)
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        while self.ready is None and self.process.poll() is None:
            try:
                with urlopen(f"http://{self.listen}/hirsel/status", timeout=1) as response:
                    status = json.loads(response.read())
                if status["phase"] == "ready":
                    self.status, self.ready = status, time.monotonic_ns()
            except (OSError, ValueError):
                time.sleep(0.005)

    def started(self):
        self.begin = time.monotonic_ns()

    def serve(self):
        """Wait for the Hub, create one actor through it, and find that actor again."""
        subject.until("the Hub's first ready status", lambda: self.ready, process=self.process)
        first = time.monotonic_ns()
        answers = []
        for _ in range(2):
            request = Request(f"http://{self.listen}/actor", data=b"", method="POST",
                              headers={"Host": "hub.churn.test", "x-actor-key": "smoke-actor-1"})
            with urlopen(request, timeout=30) as response:
                answers.append(json.loads(response.read()))
            if len(answers) == 1:
                done = time.monotonic_ns()
        if [a["status"] for a in answers] != ["created", "exists"] or answers[0]["url"] != answers[1]["url"]:
            raise SystemExit(f"the Hub answered {answers}")
        self.counts.send_signal(signal.SIGINT)
        counts = subject.counted(self.counts.communicate(timeout=10)[1])
        return {"startup_ns": self.ready - self.begin, "first_use_ns": done - first, "elapsed_ns": done - self.begin,
                "group_peak_bytes": int((self.group / "memory.peak").read_text()),
                **{f"{event.replace('-', '_')}_per_run": count for event, count in counts.items()},
                "app": self.status["digest"], "served": True}

    def stop(self):
        end_slice(self.slice)
        self.guard.stdin.close()
        self.guard.wait(timeout=150)
        if self.process is not None:
            self.process.wait(timeout=60)
        if self.counts is not None and self.counts.poll() is None:
            self.counts.send_signal(signal.SIGINT)
            self.counts.communicate(timeout=10)


def main():
    os.environ.setdefault("HIRSEL_MAX_JOBS", "8")
    if sys.argv[1] == "guard":
        sys.stdin.buffer.read()
        end_slice(sys.argv[2])
        return
    subject.stop_on_signal()
    command, hirsel, setup, *rest = sys.argv[1:]
    setup = Path(setup).resolve()
    hirsel = Path(hirsel).resolve()  # a host refuses to run from a toolchain behind a link
    if command == "setup":
        churn.install("node", "nodejs.org")
        shutil.rmtree(setup / "prep", ignore_errors=True)
        prep = subject.prepare(hirsel, setup / "prep", CHILDREN // 10, children=CHILDREN)
        (setup / "prep.json").write_text(json.dumps(prep))
        return
    if rest != ["hirsel"]:
        raise SystemExit("expected hirsel")
    os.sched_setaffinity(0, churn.cores()[:8])
    prep = json.loads((setup / "prep.json").read_text())
    # `hirsel login --local` refuses a state directory below one that others may write.
    private = Path.home() / ".cache"
    private.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="cold-deploy-", dir=private))
    try:
        (work / "compile-cache").mkdir()
        os.environ["HIRSEL_CACHE_DIR"] = str(work / "compile-cache")
        state, env = subject.init_state(hirsel, work)
        edge, listen = subject.free_address().split(":")[1], subject.free_address()
        probe_env = dict(env, HIRSEL_SDK=prep["sdk"], HIRSEL_EDGE=f"127.0.0.1:{edge}")
        probe = [churn.peer("node") / "bin/node", REPO / "actor-churn/driver/recovery.mjs",
                 "hirsel", f"http://{listen}"]
        host = Host(hirsel, work, state, env, edge, listen)
        try:
            subject.deploy(hirsel, work, prep, listen, process=host.process, started=host.started)
            result = host.serve()
            sp.run([*probe, "write", work / "written.json"], env=probe_env, check=True, timeout=60)
        finally:
            host.stop()
        host = Host(hirsel, work, state, env, edge, listen)
        try:
            subject.until("restarted Hub", lambda: host.ready, process=host.process)
            if host.status["digest"] != result["app"]:
                raise RuntimeError("restarted a different App")
            sp.run([*probe, "read", work / "read.json"], env=probe_env, check=True, timeout=60)
            result["restart_ready_ns"] = host.ready - host.begin
        finally:
            host.stop()
        written = json.loads((work / "written.json").read_text())
        churn.verified_rows(work / "written.json", work / "read.json")
        result.update(planned=32, opened=32, sent=32, unsent=0, acknowledged=len(written), errors=0,
                      late=sum(r["ack_ns"] > 1_000_000_000 for r in written), admission_errors=0,
                      first_durable_ack_ns=written[0]["ack_ns"], first_durable_ack_ok=True, state_verified=True, recovery_ok=True,
                      schedule=f"packed-{CHILDREN}-create-restart-32", durability="local-fsync",
                      placement="packed", runtime="hirsel", topology="loopback",
                      resources="cpus=" + ",".join(map(str, sorted(os.sched_getaffinity(0)))))
    except RuntimeError as error:
        log = work / "host.log"
        said = log.read_text(errors="replace")[-800:] if log.exists() else "nothing"
        raise SystemExit(f"{error}\nthe host said: {said}") from None
    finally:
        log = work / "host.log"
        if log.exists():
            shutil.copy(log, Path.cwd() / "host.log")
        shutil.rmtree(work, ignore_errors=True)
    print(json.dumps(result))
    if not churn.qualified(result):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
