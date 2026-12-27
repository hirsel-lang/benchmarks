#!/usr/bin/env python3
"""Time how long an App takes to serve its first actor, and print the figures as one JSON line.

portable.py setup HIRSEL SETUP                     build the Hub and actor recipes
portable.py run HIRSEL SETUP hirsel|warm-restart   deploy to an empty host with an empty compile cache,
                                                   or restart a host that already serves the same App"""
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
sys.path.insert(0, str(REPO / "actor-churn/apps/hirsel"))
import subject  # noqa: E402

os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")  # the runner does not pass it on
subject.USER_SERVICES = True  # the runner's children cannot gain root

CHILDREN = 10000


class Host:
    """One `hirsel host run` over `work`, in a slice of its own that every process it starts shares."""

    def __init__(self, hirsel, work, state, env, edge, listen):
        name = uuid4().hex
        self.slice, self.unit, self.listen = f"colddeploy{name}.slice", f"cold-deploy-{name}.service", listen
        self.ready, self.status = None, None
        sp.run(subject.systemctl("start", self.slice), check=True)
        group = sp.check_output(subject.systemctl("show", self.slice, "-p", "ControlGroup", "--value"), text=True)
        self.group = Path("/sys/fs/cgroup") / group.strip().lstrip("/")
        self.counts = sp.Popen(subject.count_group(self.group.relative_to("/sys/fs/cgroup")), stderr=sp.PIPE, text=True)
        self.begin = time.monotonic_ns()
        self.process = sp.Popen(
            subject.host_service(self.unit, env, subject.launcher_argv(hirsel, state, 1000, edge), group=self.slice),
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
        counts = subject.counted(self.counts.communicate()[1])
        return {"startup_ns": self.ready - self.begin, "first_use_ns": done - first, "elapsed_ns": done - self.begin,
                "group_peak_bytes": int((self.group / "memory.peak").read_text()),
                **{f"{event.replace('-', '_')}_per_run": count for event, count in counts.items()},
                "app": self.status["digest"], "served": True}

    def stop(self):
        sp.run(subject.systemctl("stop", self.unit), check=False)
        self.process.wait(timeout=60)
        if self.counts.poll() is None:
            self.counts.send_signal(signal.SIGINT)
            self.counts.wait()
        sp.run(subject.systemctl("stop", self.slice), check=False)


def main():
    command, hirsel, setup, *rest = sys.argv[1:]
    setup = Path(setup).resolve()
    hirsel = Path(hirsel).resolve()  # a host refuses to run from a toolchain behind a link
    if command == "setup":
        shutil.rmtree(setup / "prep", ignore_errors=True)
        prep = subject.prepare(hirsel, setup / "prep", CHILDREN // 10, children=CHILDREN)
        (setup / "prep.json").write_text(json.dumps(prep))
        return
    engine, = rest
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
        host = Host(hirsel, work, state, env, edge, listen)
        try:
            subject.deploy(hirsel, work, prep, listen, process=host.process, started=host.started)
            if engine == "hirsel":
                result = host.serve()
        finally:
            host.stop()
        if engine == "warm-restart":
            host = Host(hirsel, work, state, env, edge, listen)
            try:
                result = host.serve()
            finally:
                host.stop()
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


main()
