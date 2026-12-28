#!/usr/bin/env python3
"""Prepare and drive the Hirsel churn subject (actor-churn/METHOD.md §4).

  subject.py up --hirsel DIST/hirsel --work DIR --actors N [--placement packed|dedicated] [--listen ADDR]
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen
from uuid import uuid4

HERE = Path(__file__).resolve().parent
SECRET = "churn_pin"
SUFFIX = "actors.churn.test"


COUNTERS = ("instructions", "cycles", "branch-misses", "cache-misses")


def count_group(group, *command):
    """A perf command that counts the user-mode COUNTERS of every process below `group`."""
    # -G would pair each name with one event, and a hybrid CPU has two events for each counter.
    cpus = ",".join(map(str, sorted(os.sched_getaffinity(0))))
    return ["taskset", "-c", cpus, "perf", "stat", "-x,", "-C", cpus, "-e", ",".join(f"{e}:u" for e in COUNTERS),
            "--for-each-cgroup", str(group), *command]


def counted(text):
    """The COUNTERS that `perf stat -x,` wrote, summed over the kinds of core."""
    totals = dict.fromkeys(COUNTERS, 0)
    for field in (line.split(",") for line in text.splitlines()):
        if len(field) > 2 and field[0].isdigit():
            if "cpu_atom" in field[2] and int(field[0]):
                raise SystemExit("unexpected efficiency core count")
            totals[next(e for e in COUNTERS if e in field[2])] += int(field[0])
    if not all(totals.values()):
        raise SystemExit(f"perf did not count every event:\n{text}")
    return totals


# Whether the operator's own systemd runs the host, for a caller that cannot use sudo.
USER_SERVICES = False
# A user manager delegates the service's group without the mark that Hirsel looks for on it.
MARK = """import os, sys
group = open("/proc/self/cgroup").read().strip().split("::", 1)[1]
os.setxattr("/sys/fs/cgroup" + os.path.dirname(group), "user.delegate", b"1")
os.execvp(sys.argv[1], sys.argv[1:])"""


def systemctl(*args):
    return [*(["systemctl", "--user"] if USER_SERVICES else ["sudo", "-n", "systemctl"]), *args]


def stop_on_signal():
    """Raise on the first SIGTERM or SIGHUP, so that the caller's cleanup stops its host unit.
    Later ones are ignored, here and in the commands that the cleanup runs."""
    def stop(number, frame):
        for ignored in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(ignored, signal.SIG_IGN)
        signal.default_int_handler(number, frame)

    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, stop)


def host_service(unit, env, argv, *, retain_failure=False, group=None, run_limit="2h"):
    """`run_limit` stops the unit with every process in it when the harness was killed before its cleanup."""
    settings = ["HOME", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                "HIRSEL_CACHE_DIR", "HIRSEL_MAX_JOBS"]
    return [
        *(["systemd-run", "--user"] if USER_SERVICES else
          ["sudo", "-n", "systemd-run", f"--uid={os.getuid()}", f"--gid={os.getgid()}"]),
        "--quiet", "--pipe", "--wait",
        *([] if retain_failure else ["--collect"]), *([f"--slice={group}"] if group else []),
        f"--unit={unit}",
        "--same-dir", "--property=Delegate=yes", "--property=DelegateSubgroup=hirsel-launcher",
        "--property=LimitNOFILE=65536", "--property=KillMode=mixed", f"--property=RuntimeMaxSec={run_limit}",
        *(f"--setenv={key}={env[key]}" for key in settings if key in env), "--",
        *([sys.executable, "-c", MARK] if USER_SERVICES else []), *map(str, argv),
    ]


def sha256_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(hirsel, env, *args, code=0, stdin=None, cwd=None):
    p = subprocess.run([str(hirsel), *map(str, args)], env=env, input=stdin,
                       capture_output=True, cwd=cwd)
    if p.returncode != code:
        raise RuntimeError(
            f"hirsel {' '.join(map(str, args))} exited {p.returncode}, expected {code}\n"
            f"{p.stdout.decode(errors='replace')}\n{p.stderr.decode(errors='replace')}"
        )
    return p.stdout.decode()


def free_address():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return f"127.0.0.1:{s.getsockname()[1]}"


def until(what, check, limit=120.0, process=None):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"launcher exited {process.returncode} while waiting for {what}")
        try:
            v = check()
            if v:
                return v
        except Exception:  # noqa: BLE001 - startup races
            pass
        time.sleep(0.1)
    raise RuntimeError(f"timed out: {what}")


def composition(actor, children, placement):
    room = "Process" if placement == "dedicated" else "Packed"
    return f"""pub fn compose() -> app.App {{
    let hub = app.place("hub", "src/hub")
    let actors = app.place("actors", "src/{actor}")
    app.new("churn", [
        app.host(hub, app.Process),
        app.memory(hub, 1073741824),
        http.publish(http.site("hub.churn.test", hub)),
        app.create(hub, actors, {children}),
        app.manage(hub, actors, [
            app.List, app.Remove, app.Upgrade, app.Grant, app.End,
            app.Status, app.Control, app.Link, app.Refer,
        ]),
        app.rooms(actors, [app.{room}]),
        http.publish(http.suffix_site(app.suffix("actors"), actors)),
        app.surface(actors, "churn", app.Wire, "/churn", [app.Fixed("https://hub.churn.test")], true),
        app.memory(actors, {4294967296 if placement == "packed" else 134217728}),
    ])
}}
"""


def room(source, placement):
    """The Hub source whose children run in the room of `placement`."""
    packed = "const ROOM: places.Room = Packed\n"
    assert source.count(packed) == 1, "the Hub names its children's room once"
    return source.replace(packed, packed.replace("Packed", "Process")) if placement == "dedicated" else source


def build(hirsel, env, work, name):
    """Build a recipe from the package's own program grants, inside the workspace `work`."""
    recipe = run(hirsel, env, "build", f"src/{name}", "--frozen", "--emit", "recipe", "--release",
                 "--code-store", "code", cwd=work).strip()
    if not re.fullmatch(r"[0-9a-f]{64}", recipe):
        raise RuntimeError(f"invalid {name} recipe: {recipe}")
    return recipe


def operator_env(work):
    return dict(
        os.environ,
        XDG_CONFIG_HOME=str(work / "config"),
        XDG_STATE_HOME=str(work / "operator"),
        TMPDIR=str(work),
    )


def prepare(hirsel, prep_dir, actors, placement="packed", children=None):
    """Build Hub + actor recipes, check the App release, and generate TS SDK + protocol."""
    os.umask(0o077)
    hirsel = Path(hirsel).resolve()
    prep_dir = Path(prep_dir).resolve()
    prep_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = prep_dir / "tmp"
    tmp.mkdir(mode=0o700, exist_ok=True)
    cfg = prep_dir / "config"
    cfg.mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ, TMPDIR=str(tmp), XDG_CONFIG_HOME=str(cfg))
    actor_dir = "actor-dedicated" if placement == "dedicated" else "actor"
    for name in ("hub", actor_dir, "rows"):
        shutil.copytree(HERE / name, prep_dir / "src" / name, dirs_exist_ok=True)
    hub_main = prep_dir / "src/hub/main.hirsel"
    hub_main.write_text(room(hub_main.read_text(), placement))
    (prep_dir / "hirsel.hdata").write_text(
        f'pkg_v1.Workspace(members: ["src/hub", "src/{actor_dir}", "src/rows"])\n'
    )
    run(hirsel, env, "lock", ".", "--offline", cwd=prep_dir)
    with ThreadPoolExecutor() as pool:
        builds = [pool.submit(build, hirsel, env, prep_dir, name)
                  for name in ("hub", actor_dir)]
    hub, actor = [b.result() for b in builds]
    sdk_dir = prep_dir / "sdk"
    sdk_dir.mkdir(mode=0o700, exist_ok=True)
    run(hirsel, env, "sdk", "ts", f"src/{actor_dir}", "--output", "sdk/main", cwd=prep_dir)
    proto_dir = prep_dir / "ts-protocol"
    run(hirsel, env, "sdk", "ts-protocol", "--output", proto_dir.name, cwd=prep_dir)
    frame_js = proto_dir / "frame.js"
    # The driver opens managed sessions, which have their own wire revision.
    state_js = sdk_dir / "client/state.js"
    m = re.search(r"export const managedProtocol\s*=\s*['\"]([^'\"]+)['\"]", state_js.read_text())
    if frame_js.read_bytes() != (sdk_dir / "client/protocol/frame.js").read_bytes():
        raise RuntimeError("SDK and standalone Runner protocol disagree")
    if not m:
        raise RuntimeError(f"could not find managedProtocol in {state_js}")
    subprotocol = m.group(1)
    manifest = prep_dir / "app.hirsel"
    manifest.write_text(composition(actor_dir, children or actors * 10, placement))
    release = [
        "deploy", manifest.name, "--code-store", "code",
        "--recipe", f"hub={hub}", "--recipe", f"actors={actor}",
        "--set", "deploy.trusted.hub=true", "--set", "deploy.tenant.hub=churn",
        "--set", f"deploy.suffix.actors=*.{SUFFIX}",
    ]
    plan = json.loads(run(hirsel, env, *release, "--plan", "--offline", "--json", cwd=prep_dir))
    if not plan["result"]["recipe_resolved"]:
        raise RuntimeError(f"unresolved App recipes: {plan['result']['recipe_unresolved']}")
    return {
        "hirsel": str(hirsel),
        "hirsel_sha256": sha256_file(hirsel),
        "cwd": str(prep_dir),
        "release": release,
        "sdk": str(sdk_dir),
        "ts_protocol": str(proto_dir),
        "hub_recipe": hub,
        "actor_recipe": actor,
        "subprotocol": subprotocol,
        "frame_js_sha256": sha256_file(frame_js),
        "placement": placement,
    }


def init_state(hirsel, work):
    os.umask(0o077)
    work = Path(work).resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    for d in ("host", "config", "operator"):
        (work / d).mkdir(mode=0o700, exist_ok=True)
    state = work / "host"
    env = operator_env(work)
    rec = run(hirsel, env, "secret", "recovery-public", stdin=os.urandom(32)).strip()
    run(hirsel, env, "secret", "init", "--state", state, "--recovery-recipient", rec)
    return state, env


def metadata_bytes(max_places):
    return max_places * 4096


def launcher_argv(hirsel, state, max_places, edge, idle_ms=None, admission_ms=None):
    argv = [
        str(hirsel), "host", "run", "--state", str(state),
        "--ports", str(edge), "--set", "host.edge.tls=proxy",
        "--set", f"host.metadata_bytes={metadata_bytes(max_places)}",
    ]
    if idle_ms is not None:
        argv += ["--set", f"host.idle_ms={idle_ms}"]
    if admission_ms is not None:
        argv += ["--set", f"host.operator.admission_ms={admission_ms}"]
    return argv


def wait_ready(listen, process=None, limit=120.0):
    return until(
        f"hub ready at {listen}",
        lambda: json.loads(urlopen(f"http://{listen}/hirsel/status", timeout=2).read()).get("phase") == "ready",
        limit=limit,
        process=process,
    )


def deploy(hirsel, work, prep, listen, process=None, admission_limit=3600.0, started=lambda: None):
    state = Path(work).resolve() / "host"
    env = operator_env(Path(work).resolve())
    last_login_err = [""]

    def try_login():
        res = subprocess.run(
            [str(hirsel), "login", str(state), "--local"], env=env, capture_output=True, text=True
        )
        if res.returncode == 0:
            return True
        last_login_err[0] = (res.stderr or res.stdout).strip()
        if "untrusted directory" in last_login_err[0]:
            raise RuntimeError(f"hirsel login --local refused: {last_login_err[0]}")
        return False

    try:
        until("hirsel login --local", try_login, limit=300.0, process=process)
    except RuntimeError as e:
        raise RuntimeError(f"{e} (last: {last_login_err[0]})") from None
    run(hirsel, env, "secret", "set", SECRET, stdin=os.urandom(32))
    argv = [str(hirsel), *prep["release"], "--set", f"deploy.listen.hub={listen}", "--wait", "--json"]
    deadline = time.monotonic() + admission_limit
    approved = set()
    started()
    while True:
        p = subprocess.run(argv, env=env, capture_output=True, timeout=deadline - time.monotonic(),
                           cwd=prep["cwd"])
        if not p.stdout.strip():
            raise RuntimeError(f"hirsel deploy exited {p.returncode}: {p.stderr.decode(errors='replace')}")
        out = json.loads(p.stdout)
        kind = out["outcome"]["kind"]
        if p.returncode == 0 and kind in ("Completed", "AlreadyAt"):
            break
        # The host may still be building when the client's deadline passes.
        if "the same command resumes" in ((out.get("error") or {}).get("message") or ""):
            continue
        if p.returncode != 75 or kind != "AwaitDecision":
            raise RuntimeError(f"hirsel deploy failed: {out.get('error')}")
        held, = [m for m in out["result"]["members"] if m["state"] == "held"]
        approval = (held["operation"], held["decision"], held["revision"])
        if held["member"] != "hub" or not all(approval) or approval in approved:
            raise RuntimeError(f"unexpected held deployment: {held}")
        approved.add(approval)
        run(hirsel, env, "op", "decide", held["operation"], "--approve", held["decision"],
            "--revision", held["revision"], "--json")
    wait_ready(listen, process=process, limit=120.0)
    return p.returncode


def up(a):
    stop_on_signal()
    started = time.monotonic()
    os.umask(0o077)
    hirsel = Path(a.hirsel).resolve()
    work = Path(a.work).resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    prep = prepare(hirsel, work / "prep", a.actors, placement=a.placement, children=a.children)
    state, env = init_state(hirsel, work)
    log = open(work / "launcher.log", "ab")
    max_places = a.max_places or 2 * a.actors + 8
    edge = free_address().split(":")[1]
    cmd = launcher_argv(hirsel, state, max_places, edge, idle_ms=a.idle_ms, admission_ms=a.admission_ms)
    unit = f"churn-up-{uuid4().hex}.service"
    proc = subprocess.Popen(host_service(unit, env, cmd, run_limit="infinity"), env=env, stdout=log, stderr=log,
                            start_new_session=True)
    listen = a.listen or free_address()
    try:
        deploy_exit = deploy(hirsel, work, prep, listen, process=proc)
    except BaseException:
        subprocess.run(systemctl("stop", unit), check=False)
        proc.wait(timeout=15)
        raise
    info = {
        "hub": f"http://{listen}",
        "edge": f"127.0.0.1:{edge}",
        "launcher_unit": unit,
        "launcher_pid": int(subprocess.check_output(["systemctl", "show", unit, "-p", "MainPID", "--value"])),
        "hub_recipe": prep["hub_recipe"],
        "actor_recipe": prep["actor_recipe"],
        "sdk": prep["sdk"],
        "subprotocol": prep["subprotocol"],
        "frame_js_sha256": prep["frame_js_sha256"],
        "placement": a.placement,
        "max_places": max_places,
        "idle_ms": a.idle_ms,
        "admission_ms": a.admission_ms,
        "up_s": round(time.monotonic() - started, 1),
        "deploy_exit": deploy_exit,
    }
    (work / "subject.json").write_text(json.dumps(info))
    print(json.dumps(info))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up")
    u.add_argument("--hirsel", required=True)
    u.add_argument("--work", required=True)
    u.add_argument("--actors", type=int, required=True)
    u.add_argument("--placement", choices=["packed", "dedicated"], default="packed")
    u.add_argument("--children", type=int)
    u.add_argument("--max-places", type=int)
    u.add_argument("--idle-ms", type=int)
    u.add_argument("--admission-ms", type=int)
    u.add_argument("--listen")
    up(ap.parse_args())


if __name__ == "__main__":
    main()
