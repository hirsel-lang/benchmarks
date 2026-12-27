#!/usr/bin/env python3
"""keynote2 diagnostics on the matched Hirsel arm (METHOD.md §16). Not timed cells.

  null  the null-Place SDK ceiling: the same Node client (1 process, 32 workers, shipped SDK)
        sends every transfer to null_transfer, a compute entry that touches no Store. Reports
        client CPU per call from the driver's own process.cpuUsage() window.
  perf  a system-wide `perf record -g` over the server and client CPU sets during one seeded
        closed-loop cell, for a CPU split by thread and symbol. Node runs with
        --perf-basic-prof so JIT frames resolve. --sampler hirsel-prof instead samples only the
        Place with `hirsel prof attach`, whose stacks reach the Place's unit roots.
        --sampler prof-run instead builds and launches the Place as one finite
        `hirsel prof run --tasks` task (the M9 Flight launch, runtime 9856
        handoff-verification.md), stops the guest with its hosted stop after the drained cell and
        waits for the profiler to write --out/flight.hprof. Gate times are CLOCK_MONOTONIC ns.

Both start their own Place in a fresh store and write JSON rows under --out.
"""
import argparse
import hashlib
import json
import os
import shlex
import signal
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import keynote2_policy as policy_mod
import keynote2_run as k2


def threads(pid):
    """CPU ticks (user, system) and name of each thread of `pid`."""
    out = {}
    for task in Path(f"/proc/{pid}/task").iterdir():
        try:
            stat = (task / "stat").read_text()
        except FileNotFoundError:
            continue
        name = stat[stat.index("(") + 1:stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2:].split()
        out[task.name] = (name, int(fields[11]), int(fields[12]))
    return out


def node_pid():
    """The benchmark's Node client: the node process running in the keynote2 tree."""
    for proc in Path("/proc").iterdir():
        try:
            # Node names its main thread MainThread, so match the executable, not comm.
            if (proc.name.isdigit() and Path(proc / "exe").resolve().name == "node"
                    and Path(proc / "cwd").resolve() == k2.K2.resolve()):
                return int(proc.name)
        except (FileNotFoundError, PermissionError):
            continue
    return None


def flight_argv(prof_cmd, arm, hl, prof_runtime, data, out, store):
    """The M9 Flight launch of the staged arm's client under `hirsel prof run --tasks`."""
    lib = Path(arm) / "stage/lib"
    return [*shlex.split(prof_cmd), "run", str(lib / "programs/client"), "--tasks",
            "--libraries", str(lib), "--source-core", "--source-std", "--release", "--backend", "llvm",
            "--runtime", str(prof_runtime),
            "--cc", str(Path(hl) / "tools/buck2/toolchains/llvm-files/bin/hirsel-clang"),
            "--entry", "local/store_bench_keynote2@1/main/main", "--dir", str(data),
            "--set", "build.root_limit=8589934592", "--set", f"place.n_place={k2.N_PLACE}",
            "--store", str(store),
            *(t for g in ("Clock", "Random", "Telemetry", "Tasks", "Process", "Stderr",
                          "Net=Listen 127.0.0.1/32 4110-4110") for t in ("--grant", g)),
            "-o", str(Path(out) / "place-flight"), "--out", str(Path(out) / "flight.hprof"),
            "--", f"--hirsel-n-place={k2.N_PLACE}", "--listen", "127.0.0.1:4110"]


def diskstats():
    return [line.split() for line in Path("/proc/diskstats").read_text().splitlines()]


class FlightPlace:
    """`hirsel prof run --tasks` in one scope: the CLI, its profiler helper and the guest image.

    The guest is the process in the scope whose executable is the -o image, never the CLI PID.
    stop() sends the guest one SIGTERM, its hosted stop, then waits for the CLI to report the
    profile written; only a CLI that outlives `finish_s` loses its scope.
    """

    def __init__(self, argv, cpus, memory, logs, *, policy, strict_limits, finish_s):
        self.slots = policy_mod.validate_prof_run_argv(argv)
        self.cli_argv = list(argv)
        self.name = "place-flight"
        self.finish_s = finish_s
        self.cli = k2.Proc(self.name, argv, {**os.environ, "HIRSEL_NO_RESIDENT": "1"}, cpus, memory,
                           logs, strict_limits=strict_limits, policy=policy)
        self.cgroup = self.cli.cgroup
        self.proc = SimpleNamespace(pid=None)  # the guest, once it runs
        self.gates = {}

    def gate(self, name):
        self.gates[name] = {"ns": time.monotonic_ns(), "diskstats": diskstats()}

    def alive(self):
        return self.cli.alive()

    def guest(self):
        image = self.slots["image"].resolve()
        try:
            procs = (self.cgroup / "cgroup.procs").read_text().split()
        except FileNotFoundError:  # the scope ended with the CLI
            return None
        for pid in procs:
            try:
                if int(pid) != self.cli.proc.pid and Path(f"/proc/{pid}/exe").resolve() == image:
                    return int(pid)
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
        return None

    def wait_ready(self, deadline_s):
        deadline = time.monotonic() + deadline_s
        while (pid := self.guest()) is None:
            if not self.alive() or time.monotonic() > deadline:
                raise RuntimeError(f"{self.name}: no guest {self.slots['image']} in {deadline_s} s")
            time.sleep(0.2)
        self.proc.pid = pid
        self.gate("guest")
        k2.wait_tcp(4110, deadline_s=max(1, deadline - time.monotonic()), alive=self.alive)
        self.gate("listening")

    def stop(self, grace=None):
        if self.cli.alive() and self.proc.pid and self.guest() == self.proc.pid:
            self.gate("stop")
            os.kill(self.proc.pid, signal.SIGTERM)
            try:
                self.cli.proc.wait(timeout=self.finish_s)
            except subprocess.TimeoutExpired:
                self.gate("finish_timeout")
        code = self.cli.stop(grace=5)
        self.gate("ended")
        return code


def start_flight(engine, place, ready_s):
    """The matched arm's start_hirsel, with the Flight Place in place of the stage binary."""
    engine.parts.append(place)
    engine.durable = place
    place.wait_ready(ready_s)
    engine.client_env = {"SB_CONNECTOR": "hirsel", "HIRSEL_SDK": str(k2.SDK),
                         "HIRSEL_URL": "ws://127.0.0.1:4110/hirsel", "HIRSEL_STORAGE": "matched"}
    engine.readback = {"store": str(place.slots["dir"]), "client_storage": "matched"}


def flight_row(place, code):
    image = place.slots["image"]
    return {"cmd": place.cli_argv, "code": code, "guest_pid": place.proc.pid,
            "image": str(image),
            "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest() if image.exists() else None,
            "hprof": str(place.slots["out"]), "hprof_exists": place.slots["out"].exists(),
            "gates": place.gates}


def cell_io(device):
    """The cell scope cgroup's io.stat line for DEVICE: an attribution cross-check, not a gate.
    None where the io controller is not enabled for the scope."""
    scope = os.environ.get(policy_mod.ENV_CELL_SCOPE_CGROUP)
    if not scope:
        return None
    devt = Path(f"/sys/block/{device}/dev").read_text().strip()
    try:
        lines = (Path(scope) / "io.stat").read_text().splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        key, *fields = line.split()
        if key == devt:
            return {k: int(v) for k, v in (f.split("=", 1) for f in fields)}
    return {}


def lease_window(name):
    raw = os.environ.get(name)
    return json.loads(raw) if raw else None


def deltas(before, after):
    tick = os.sysconf("SC_CLK_TCK")
    rows = []
    for tid, (name, user, system) in after.items():
        _, user0, system0 = before.get(tid, (name, user, system))
        rows.append({"tid": tid, "name": name, "user_s": (user - user0) / tick,
                     "system_s": (system - system0) / tick})
    return sorted(rows, key=lambda r: -(r["user_s"] + r["system_s"]))


def cell_row(engine, args, out, label, alpha, inflight, extra):
    env = {**k2.window_env(args.seconds, args.warmup, alpha, args.clients, inflight), **extra}
    out_json = engine.work / f"{label}.json"
    res = k2.client(engine, "run", env, out_json, args, args.cell_timeout, label)
    data = json.loads(out_json.read_text())
    r = data["result"]
    tps = r["tps"]
    cpu = r.get("client_cpu_percent")
    flight = {}
    if extra.get("SB_PROFILE_WINDOW") == "1":
        # The client emits this event after all outstanding transfers settle,
        # before opening the separate connection for its totals query.
        marks = [json.loads(line.removeprefix("profile-window "))
                 for line in (engine.logs / f"client-{label}.log").read_text().splitlines()
                 if line.startswith("profile-window ")]
        drained = [int(mark["observed_monotonic_ns"]) for mark in marks if mark["event"] == "drained"]
        if len(drained) != 1:
            raise RuntimeError("expected one transfer drain marker")
        quiet = [mark for mark in marks if mark["event"] == "store_quiet"]
        if extra.get("SB_STORE_QUIET_DEVICE"):
            # The Store drain edge (runtime 9856 drain-plan.md): declared before the cell, taken
            # after the client drain and before verification. A capped hold refuses the cell.
            declared = (extra["SB_STORE_QUIET_DEVICE"], int(extra["SB_STORE_QUIET_MS"]),
                        int(extra["SB_STORE_QUIET_CAP_MS"]))
            if len(quiet) != 1 or (quiet[0]["device"], quiet[0]["quiet_ms"], quiet[0]["cap_ms"]) != declared:
                raise RuntimeError("expected one store quiet marker with the declared settings")
            if quiet[0]["observed_monotonic_ns"] is None:
                raise RuntimeError("store quiet cap reached, cell refused")
            store_quiet = int(quiet[0]["observed_monotonic_ns"])
            if not drained[0] < int(quiet[0]["hold_begin_monotonic_ns"]) <= store_quiet:
                raise RuntimeError("store quiet mark not after the transfer drain")
        elif quiet:
            raise RuntimeError("undeclared store quiet marker")
        if r["warmup_failures"] or r["failed"] != 0:
            raise RuntimeError("failed warmup or measured transfer")
        bad = k2.oracle(data["verify"].get("totals"))
        if bad:
            raise RuntimeError(f"verification failed: {bad}")
        flight = {"transfer_acks": r["warmup_completed_total"] + r["completed_total"],
                  "transfer_drained_ns": drained[0]}
        if quiet:
            flight["store_quiet"] = {**quiet[0], "observed_monotonic_ns": store_quiet}
    return {**flight, "label": label, "alpha": alpha, "inflight": inflight, "tps": tps,
            "p50_ms": r.get("p50_ms"), "p99_ms": r.get("p99_ms"),
            "completed": r.get("completed_total"), "failed": r.get("failed"),
            "client_cpu_percent": cpu,
            "client_cpu_us_per_call": cpu / 100 / tps * 1e6 if cpu and tps else None,
            "server_cpu_s": res["server_cpu_s"], "wall_s": res["wall_s"],
            "server_leader_cpu_s": res.get("server_leader_cpu_s"), "result": r}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("null", "perf"))
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--cpus", default="0-7,24-31")
    ap.add_argument("--k2-client-cpus", dest="k2_client_cpus", default="12-19,36-43")
    ap.add_argument("--memory-max", default="2G")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--warmup", type=float, default=10)
    ap.add_argument("--clients", type=int, default=32)
    ap.add_argument("--alpha", type=float, default=0)
    ap.add_argument("--inflight", default="40")
    ap.add_argument("--perf-seconds", type=float, default=30)
    ap.add_argument("--perf-freq", default="999")
    # fp unwinds Node and the kernel. Hirsel code keeps no frame pointer, and perf's dwarf
    # unwinder returned no Place callchain for most samples, so Place unit roots come from
    # --sampler hirsel-prof.
    ap.add_argument("--call-graph", default="fp")
    ap.add_argument("--perf-data", type=Path, help="perf.data path (default --out/perf.data)")
    # hirsel-prof samples only the Place (`hirsel prof attach`, root for perf_event_paranoid),
    # which attributes frames through the detached DWARF that perf's unwinder cannot use.
    # prof-run builds and launches the Place itself under `hirsel prof run --tasks`, the only
    # sampler that records task history.
    ap.add_argument("--sampler", choices=("perf", "hirsel-prof", "prof-run"), default="perf")
    ap.add_argument("--prof-cmd", default="hirsel prof", help="the `hirsel prof` command to run")
    ap.add_argument("--debug", type=Path, help="the Place's detached DWARF, for hirsel-prof")
    ap.add_argument("--arm", type=Path, help="prof-run: the staged per-mode arm root (ARM)")
    ap.add_argument("--hl", type=Path, help="prof-run: the arm's matching source checkout (HL)")
    ap.add_argument("--prof-runtime", type=Path, help="prof-run: the profiling PIC runtime archive")
    ap.add_argument("--data", type=Path, help="prof-run: the fresh granted Place directory")
    ap.add_argument("--store", type=Path, default=Path.home() / ".cache/hirsel/store",
                    help="prof-run: the hirsel build store")
    ap.add_argument("--ready-seconds", type=float, default=900,
                    help="prof-run: build and listen deadline")
    ap.add_argument("--store-quiet-device", help="prof-run: hold before verification until this "
                    "block device is quiet; its mark is the Store drain edge (e.g. nvme0n1)")
    ap.add_argument("--store-quiet-ms", type=int, default=50)
    ap.add_argument("--store-quiet-cap-ms", type=int, default=2000)
    ap.add_argument("--finish-seconds", type=float, default=300,
                    help="prof-run: wait for the guest and profiler after the hosted stop")
    a = ap.parse_args()
    try:
        policy_mod.validate_prof_argv(shlex.split(a.prof_cmd))
        flight = None
        if a.sampler == "prof-run":
            if a.mode != "perf" or not all((a.arm, a.hl, a.prof_runtime, a.data)):
                raise policy_mod.PolicyViolation(
                    "--sampler prof-run needs mode perf, --arm, --hl, --prof-runtime and --data")
            out = a.out.resolve()
            if (out / "flight.hprof").exists() or (out / "place-flight").exists() or (
                    a.data.exists() and any(a.data.iterdir())):
                raise policy_mod.PolicyViolation("prof-run needs a fresh --out and an empty --data")
            flight = flight_argv(a.prof_cmd, a.arm.resolve(), a.hl.resolve(), a.prof_runtime.resolve(),
                                 a.data.resolve(), out, a.store.resolve())
            policy_mod.validate_prof_run_argv(flight)
        policy = policy_mod.resolve_cell_policy(
            mode=policy_mod.DIAGNOSTIC,
            memory_max=a.memory_max,
            multi_process=True,
        )
        policy_mod.validate_current_process_policy(policy)
    except policy_mod.PolicyViolation as err:
        ap.error(f"policy refused: {err}")
    a.out.mkdir(parents=True, exist_ok=True)
    work = a.out / "work"
    work.mkdir(exist_ok=True)
    args = SimpleNamespace(cpus=a.cpus, memory_max=a.memory_max, k2_client_cpus=a.k2_client_cpus,
                           seconds=a.seconds, warmup=a.warmup, clients=a.clients,
                           cell_timeout=a.seconds + a.warmup + 900, policy=policy)
    engine = k2.Engine(k2.MATCHED, args, work, a.out)
    rows = []
    place = None
    try:
        if flight:
            a.data.mkdir(parents=True, exist_ok=True)
            place = FlightPlace(flight, a.cpus, a.memory_max, a.out, policy=policy,
                                strict_limits=engine.strict_limits, finish_s=a.finish_seconds)
            start_flight(engine, place, a.ready_seconds)
        else:
            engine.start()
        if place:
            place.gate("seed")
            k2.seed(engine, args)
            io_before = cell_io(a.store_quiet_device) if a.store_quiet_device else None
            place.gate("cell")
            window = {"SB_PROFILE_WINDOW": "1"}
            if a.store_quiet_device:
                window.update(SB_STORE_QUIET_DEVICE=a.store_quiet_device,
                              SB_STORE_QUIET_MS=str(a.store_quiet_ms),
                              SB_STORE_QUIET_CAP_MS=str(a.store_quiet_cap_ms))
            rows.append(cell_row(engine, args, a.out, f"flight-{a.inflight}", a.alpha, a.inflight, window))
            place.gate("drained")
            if a.store_quiet_device:
                io_after = cell_io(a.store_quiet_device)
                rows[-1]["cell_io_stat"] = None if io_before is None or io_after is None else {
                    "device": a.store_quiet_device,
                    **{k: io_after.get(k, 0) - io_before.get(k, 0) for k in ("wbytes", "wios")}}
                rows[-1]["lease_store_baseline"] = lease_window("KEYNOTE2_STORE_BASELINE_BEFORE_CELL")
                rows[-1]["lease_store_quiet"] = lease_window("KEYNOTE2_STORE_QUIET_BEFORE_CELL")
            if not place.gates["cell"]["ns"] < rows[-1]["transfer_drained_ns"] <= place.gates["drained"]["ns"]:
                raise RuntimeError("client transfer drain outside server gates")
            quiet = rows[-1].get("store_quiet")
            if quiet and not quiet["observed_monotonic_ns"] <= place.gates["drained"]["ns"]:
                raise RuntimeError("store quiet mark outside server gates")
        elif a.mode == "null":
            for inflight in ("off", a.inflight):
                rows.append(cell_row(engine, args, a.out, f"null-{inflight}", a.alpha, inflight,
                                     {"HIRSEL_NULL": "1"}))
                print(json.dumps({k: v for k, v in rows[-1].items() if k != "result"}), flush=True)
        else:
            k2.seed(engine, args)
            data = a.perf_data or a.out / "perf.data"
            cpus = f"{a.cpus},{a.k2_client_cpus}"
            record = ["sudo", "-n", "perf", "record", "-a", "--call-graph", a.call_graph,
                      "-F", a.perf_freq, "-N", "-C", cpus,
                      "-o", str(data), "--", "sleep", str(a.perf_seconds)]
            done = {}

            def sample():
                time.sleep(a.warmup + 5)
                pids = {"place": engine.durable.proc.pid, "node": node_pid()}
                if a.sampler == "hirsel-prof":
                    record[:] = ["sudo", "-n", *shlex.split(a.prof_cmd), "attach", str(pids["place"]),
                                 "--duration", str(a.perf_seconds), "--kernel",
                                 "--debug", str(a.debug), "--out", str(data)]
                before = {k: threads(v) for k, v in pids.items() if v}
                started = time.monotonic()
                done["perf"] = subprocess.run(record, capture_output=True, text=True)
                done["threads"] = {k: deltas(before[k], threads(v)) for k, v in pids.items() if v}
                done["threads_s"] = time.monotonic() - started
                done["pids"] = pids

            t = threading.Thread(target=sample)
            t.start()
            rows.append(cell_row(engine, args, a.out, f"perf-{a.inflight}", a.alpha, a.inflight,
                                 {"NODE_OPTIONS": "--perf-basic-prof"}))
            t.join()
            rows[-1]["perf"] = {"cmd": record, "code": done["perf"].returncode,
                                "stderr": done["perf"].stderr[-2000:], "pids": done["pids"],
                                "seconds": a.perf_seconds, "threads_s": done["threads_s"]}
            rows[-1]["threads"] = done["threads"]
            print(json.dumps({k: v for k, v in rows[-1].items() if k != "result"}), flush=True)
    finally:
        engine.stop()
        if place:
            flight_out = flight_row(place, place.cli.proc.returncode)
            if rows:
                flight_out["transfer_acks"] = rows[-1]["transfer_acks"]
                flight_out["transfer_window_ns"] = [place.gates["cell"]["ns"], rows[-1]["transfer_drained_ns"]]
                for key in ("store_quiet", "cell_io_stat", "lease_store_baseline", "lease_store_quiet"):
                    if key in rows[-1]:
                        flight_out[key] = rows[-1][key]
                rows[-1]["flight"] = flight_out
            (a.out / "flight.json").write_text(json.dumps(flight_out, indent=1) + "\n")
            print(json.dumps({k: v for k, v in flight_out.items() if k != "gates"}), flush=True)
    (a.out / f"{a.mode}.json").write_text(json.dumps(rows, indent=1) + "\n")


if __name__ == "__main__":
    main()
