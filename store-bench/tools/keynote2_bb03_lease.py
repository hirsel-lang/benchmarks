#!/usr/bin/env python3
"""Run one or more keynote2 cells under a drained bazelbox-03 lease with enforced memory policy."""

import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

import keynote2_policy as policy_mod


HOST = "bazelbox-03"
PEERS = ("bazelbox-02", "bazelbox-04", "bazelbox-05")
UNIT = "kiln-executor.service"
LOCK = Path("/workspace/tmp/box.lock")
TLS = Path("/etc/kiln-executor/tls")
ADMIN = "https://195.201.203.33:8444/admin/scheduler/MAIN_SCHEDULER"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def command(*args, timeout=15):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def admin(route, *options):
    return command("sudo", "-n", "curl", "-fsS", "--max-time", "8",
                   "--cacert", TLS / "ca.crt", "--cert", TLS / f"worker-{HOST}.crt",
                   "--key", TLS / f"worker-{HOST}.key", *options, ADMIN + route)


def unit(prop):
    return command("systemctl", "show", "-p", prop, "--value", UNIT)


def registered():
    if unit("ActiveState") != "active":
        return None
    result = subprocess.run(
        ["sudo", "-n", "journalctl", "--no-pager", "-o", "cat",
         f"_SYSTEMD_INVOCATION_ID={unit('InvocationID')}",
         "--grep=Worker registered with scheduler", "--lines=1"],
        capture_output=True, text=True, timeout=15)
    if result.returncode == 1 and not (result.stdout or result.stderr):
        return None
    result.check_returncode()
    match = re.search(rf"worker_id: (kiln-{HOST}-[a-f0-9-]+)", ANSI.sub("", result.stdout))
    if match:
        return match[1]


def accepting(worker):
    return not worker["is_draining"] and not worker["is_paused"]


def listing():
    return {worker["id"]: worker for worker in json.loads(admin("/workers"))}


def record(phase, **data):
    print(json.dumps({"utc": time.strftime("%FT%TZ", time.gmtime()), "phase": phase, **data}), flush=True)


def read_stat(device):
    """Completed writes, in-flight I/Os and sectors written of a block device."""
    fields = Path(f"/sys/block/{device}/stat").read_text().split()
    return int(fields[4]), int(fields[8]), int(fields[6])


def parse_store_quiet(spec):
    """DEVICE:QUIET_MS:CAP_MS, declared on the lease command line before the lease."""
    m = re.fullmatch(r"([a-z0-9]+):([1-9][0-9]*):([1-9][0-9]*)", spec)
    if not m or int(m[3]) < int(m[2]):
        raise SystemExit("--store-quiet requires DEVICE:QUIET_MS:CAP_MS with CAP_MS >= QUIET_MS")
    return {"device": m[1], "quiet_ms": int(m[2]), "cap_ms": int(m[3])}


QUIET_GUARD_MS = 5


def parse_store_baseline(spec):
    """DEVICE:WINDOW_MS:MAX_WRITES_PER_S, declared on the lease command line before the lease."""
    m = re.fullmatch(r"([a-z0-9]+):([1-9][0-9]*):([1-9][0-9]*)", spec)
    if not m:
        raise SystemExit("--store-baseline requires DEVICE:WINDOW_MS:MAX_WRITES_PER_S")
    return {"device": m[1], "window_ms": int(m[2]), "max_writes_per_s": int(m[3])}


BURST_GAP_NS = 50_000_000


def store_baseline(device, window_ms, max_writes_per_s):
    """Poll DEVICE every ~1 ms for WINDOW_MS and measure its background write rate.

    The Store shares its filesystem with system logging (ext4 commit=5 and writeback on bb03), so
    device silence is unattainable; the rate bounds how many foreign writes a cell window can hold.
    Changes closer than BURST_GAP_NS are one burst."""
    begin = time.monotonic_ns()
    first = last = read_stat(device)
    bursts, last_change = [], None
    while True:
        time.sleep(0.001)
        cur, at = read_stat(device), time.monotonic_ns()
        if cur[0] != last[0]:
            if last_change is None or at - last_change > BURST_GAP_NS:
                bursts.append(0)
            bursts[-1] += cur[0] - last[0]
            last_change = at
        last = cur
        if at - begin >= window_ms * 1_000_000:
            break
    writes = last[0] - first[0]
    rate = writes / ((at - begin) / 1e9)
    return {"device": device, "window_ms": window_ms, "max_writes_per_s": max_writes_per_s,
            "t0": begin, "t1": at, "writes": writes, "sectors": last[2] - first[2],
            "writes_per_s": rate, "burst_writes": bursts, "ok": rate <= max_writes_per_s}


def store_quiet(device, quiet_ms, cap_ms):
    """Poll every ~1 ms until DEVICE completed no write and had nothing in flight for QUIET_MS.

    Returns the quiet window in CLOCK_MONOTONIC ns, with t0 null if CAP_MS passed first. The poll
    that first sees a write follows it by up to one poll, and the independent 1 ms sampler may
    place it a sample later, so t0 starts QUIET_GUARD_MS after that poll (6222g straddled t0)."""
    guard_ns = QUIET_GUARD_MS * 1_000_000
    quiet_ns, cap_ns = quiet_ms * 1_000_000 + guard_ns, cap_ms * 1_000_000
    begin = time.monotonic_ns()
    last = read_stat(device)
    since = begin if last[1] == 0 else None
    polls = 1
    while True:
        at = time.monotonic_ns()
        if since is not None and at - since >= quiet_ns:
            break
        if at - begin >= cap_ns:
            since = None
            break
        time.sleep(0.001)
        cur, at = read_stat(device), time.monotonic_ns()
        polls += 1
        if cur[1] != 0:
            since = None
        elif cur[0] != last[0] or since is None:
            since = at
        last = cur
    return {"device": device, "quiet_ms": quiet_ms, "guard_ms": QUIET_GUARD_MS, "cap_ms": cap_ms,
            "t0": None if since is None else since + guard_ns, "t1": at,
            "waited_ns": at - begin, "polls": polls, "writes": last[0]}


def worker_state(worker):
    return {k: worker[k] for k in ("id", "running_actions", "is_draining", "is_paused")}


def verify_peers(workers):
    peers = []
    for host in PEERS:
        active = [worker_state(w) for w in workers.values()
                  if w["id"].startswith(f"kiln-{host}-") and accepting(w)]
        if not active:
            raise RuntimeError(f"{host} has no dispatchable scheduler registration")
        peers.extend(active)
    return peers


def wait(test, seconds, label):
    end = time.monotonic() + seconds
    while True:
        result = test()
        if result:
            return result
        if time.monotonic() >= end:
            raise TimeoutError(label)
        time.sleep(2)


def online(old=None, fresh=False):
    worker = registered()
    if worker is None or (fresh and worker == old):
        return None
    workers = listing()
    match = workers.get(worker)
    if match and accepting(match):
        return worker_state(match), verify_peers(workers)


def parse_args(argv):
    mode = policy_mod.QUALIFICATION
    memory_max = None
    parent_memory_max = None
    quiet = None
    baseline = None
    dry_run = False
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            i += 1
            break
        if tok in ("-h", "--help"):
            print(
                "usage: keynote2_bb03_lease.py [--profile qualification|diagnostic] "
                "[--memory-max SPEC] [--parent-memory-max SPEC] "
                "[--store-quiet DEVICE:QUIET_MS:CAP_MS] "
                "[--store-baseline DEVICE:WINDOW_MS:MAX_WRITES_PER_S] [--dry-run] [--] "
                "CMD [ARGS...] [-- CMD2 [ARGS...] ...]"
            )
            raise SystemExit(0)
        if tok in ("--profile", "--mode"):
            if i + 1 >= len(argv):
                raise SystemExit(f"{tok} requires qualification or diagnostic")
            mode = argv[i + 1]
            i += 2
            continue
        if tok.startswith(("--profile=", "--mode=")):
            mode = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--memory-max":
            if i + 1 >= len(argv):
                raise SystemExit("--memory-max requires a byte or GiB/MiB limit")
            memory_max = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--memory-max="):
            memory_max = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--parent-memory-max":
            if i + 1 >= len(argv):
                raise SystemExit("--parent-memory-max requires a byte or GiB/MiB limit")
            parent_memory_max = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--parent-memory-max="):
            parent_memory_max = tok.split("=", 1)[1]
            i += 1
            continue
        if tok == "--store-quiet" or tok.startswith("--store-quiet="):
            if tok == "--store-quiet":
                if i + 1 >= len(argv):
                    raise SystemExit("--store-quiet requires DEVICE:QUIET_MS:CAP_MS")
                quiet = parse_store_quiet(argv[i + 1])
                i += 2
            else:
                quiet = parse_store_quiet(tok.split("=", 1)[1])
                i += 1
            continue
        if tok == "--store-baseline" or tok.startswith("--store-baseline="):
            if tok == "--store-baseline":
                if i + 1 >= len(argv):
                    raise SystemExit("--store-baseline requires DEVICE:WINDOW_MS:MAX_WRITES_PER_S")
                baseline = parse_store_baseline(argv[i + 1])
                i += 2
            else:
                baseline = parse_store_baseline(tok.split("=", 1)[1])
                i += 1
            continue
        if tok == "--dry-run":
            dry_run = True
            i += 1
            continue
        if tok.startswith("-"):
            raise SystemExit(f"unknown lease option: {tok}")
        break

    rest = argv[i:]
    cells = [[]]
    for arg in rest:
        if arg == "--":
            cells.append([])
        else:
            cells[-1].append(arg)
    if not rest or not all(cells):
        raise SystemExit("use one or more complete commands separated by --")
    return {
        "mode": mode,
        "memory_max": memory_max,
        "parent_memory_max": parent_memory_max,
        "store_quiet": quiet,
        "store_baseline": baseline,
        "dry_run": dry_run,
        "cells": cells,
    }


def setup_parent_slice(slice_name, policy):
    subprocess.run(
        [
            "systemctl", "--user", "set-property", "--runtime", slice_name,
            f"MemoryMax={policy.parent_max_bytes}",
            f"MemorySwapMax={policy.swap_max_bytes}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )


def cleanup_unit(unit_name, *, revert=False):
    subprocess.run(
        ["systemctl", "--user", "stop", "--no-block", unit_name],
        capture_output=True,
        text=True,
        timeout=15,
    )
    subprocess.run(
        ["systemctl", "--user", "kill", "-s", "SIGKILL", unit_name],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if revert:
        subprocess.run(
            ["systemctl", "--user", "revert", unit_name],
            capture_output=True,
            text=True,
            timeout=15,
        )


def _cell_scope_limit(policy, cell_meta):
    if cell_meta["multi_process"]:
        return policy.parent_max_bytes
    requested = cell_meta.get("requested_memory_bytes")
    return min(policy.process_max_bytes, requested) if requested is not None else policy.process_max_bytes


def build_cell_command(cell, cell_meta, policy, cell_unit, remaining):
    cell_scope_bytes = _cell_scope_limit(policy, cell_meta)
    trampoline = policy_mod.build_scope_trampoline_cmd(
        cell,
        max_memory_bytes=cell_scope_bytes,
        max_swap_bytes=policy.swap_max_bytes,
        parent_slice=policy.parent_slice,
        parent_max_bytes=policy.parent_max_bytes,
        export_parent_cgroup=True,
        export_cell_scope=True,
    )
    return [
        "systemd-run", "--user", "--scope", "--quiet", "--collect",
        f"--slice={policy.parent_slice}",
        f"--unit={cell_unit}",
        "-p", f"MemoryMax={cell_scope_bytes}",
        "-p", f"MemorySwapMax={policy.swap_max_bytes}",
        "--",
        "timeout", "--foreground", "--signal=INT", str(remaining),
        *trampoline,
    ]


def run(cells, *, mode=policy_mod.QUALIFICATION, memory_max=None, parent_memory_max=None,
        policy=None, cell_meta=None, entrypoints=None, quiet=None, baseline=None):
    """After the drain and executor stop, before each cell, sync, then
    baseline: measure the device's background write rate and refuse above its declared ceiling;
    quiet: require the declared device quiet (store_quiet); reaching its cap refuses the cell.
    Neither has a fallback."""
    if policy is None:
        policy, cell_meta = policy_mod.prepare_lease_policy(
            cells,
            mode=mode,
            memory_max=memory_max,
            parent_memory_max=parent_memory_max,
            entrypoints=entrypoints,
        )
    else:
        cell_meta = [policy_mod.validate_cell_command(cell, policy, entrypoints=entrypoints) for cell in cells]

    def interrupted(sig, _frame):
        raise SystemExit(128 + sig)

    prev_handlers = {}
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        prev_handlers[sig] = signal.signal(sig, interrupted)

    drain_requested = False
    stop_requested = False
    worker = None
    route = None
    parent_slice = None

    try:
        original, peers = wait(online, 150, "executor failed registration before lease")
        worker = original["id"]
        record("before", worker=original, peers=peers, policy=policy.to_dict(), store_quiet=quiet,
               store_baseline=baseline)
        route = f"/set_drain_worker/{worker}"
        drain_requested = True
        admin(route + "/1", "-X", "POST")

        def drained():
            workers = listing()
            state = worker_state(workers[worker])
            record("drain", worker=state, peers=verify_peers(workers))
            return state["is_draining"] and state["running_actions"] == 0

        wait(drained, 900, "old worker failed to drain to zero")
        stop_at = time.monotonic()
        stop_wall = time.strftime("%FT%TZ", time.gmtime())
        stop_requested = True
        command("sudo", "-n", "systemctl", "stop", UNIT, timeout=30)
        if unit("ActiveState") != "inactive" or unit("Result") != "success":
            raise RuntimeError("executor did not stop cleanly")
        journal = ANSI.sub("", command("sudo", "-n", "journalctl", "--utc", "-u", UNIT, "--since",
                                       stop_wall, "--no-pager", "-o", "cat"))
        if re.search(r"stop-sigterm.*timed out|drain deadline|SIGKILL|result 'timeout'", journal, re.I):
            raise RuntimeError(f"unclean executor shutdown: {journal}")
        record("stopped", worker_running_actions=0, journal=journal.splitlines())

        parent_slice = f"keynote2_lease_{os.getpid()}_{time.monotonic_ns()}.slice"
        enforced_policy = policy.with_parent(parent_slice=parent_slice)
        setup_parent_slice(parent_slice, enforced_policy)
        record("parent_scope", policy=enforced_policy.to_dict())

        deadline = stop_at + 1000
        base_env = {k: v for k, v in os.environ.items() if k not in policy_mod.POLICY_ENV_KEYS}
        env = {**base_env, "KEYNOTE2_DRAIN_DEADLINE": str(deadline), **enforced_policy.to_env()}

        for idx, (cell, meta) in enumerate(zip(cells, cell_meta, strict=True)):
            wait(lambda: os.getloadavg()[0] < 1, max(0, deadline - time.monotonic() - 150),
                 "load1 stayed above the start limit")
            peers = verify_peers(listing())
            cell_env = env
            if quiet or baseline:
                # Last steps before the cell: the scheduler query above goes through sudo, which
                # logs, so the windows must follow it.
                os.sync()
            if baseline:
                rate = store_baseline(baseline["device"], baseline["window_ms"], baseline["max_writes_per_s"])
                record("store_baseline_before_cell", **rate)
                if not rate["ok"]:
                    raise RuntimeError(f"store baseline before cell: {rate['writes_per_s']:.1f} "
                                       f"{baseline['device']} writes/s over "
                                       f"{baseline['max_writes_per_s']}, cell refused")
                cell_env = {**cell_env, "KEYNOTE2_STORE_BASELINE_BEFORE_CELL": json.dumps(rate)}
            if quiet:
                window = store_quiet(quiet["device"], quiet["quiet_ms"], quiet["cap_ms"])
                record("store_quiet_before_cell", **window)
                if window["t0"] is None:
                    raise RuntimeError(f"store quiet before cell: no {quiet['quiet_ms']} ms "
                                       f"{quiet['device']} quiet within {quiet['cap_ms']} ms, cell refused")
                cell_env = {**cell_env, "KEYNOTE2_STORE_QUIET_BEFORE_CELL": json.dumps(window)}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("lease expired")
            cell_unit = f"keynote2-cell-{os.getpid()}-{idx}-{time.monotonic_ns()}"
            wrapped = build_cell_command(cell, meta, enforced_policy, cell_unit, remaining)
            record(
                "cell",
                load1=os.getloadavg()[0],
                argv=cell,
                policy=enforced_policy.to_dict(),
                scope_unit=cell_unit + ".scope",
                peers=peers,
            )
            with subprocess.Popen(wrapped, env=cell_env) as child:
                try:
                    rc = child.wait()
                    if rc:
                        raise subprocess.CalledProcessError(rc, cell)
                finally:
                    if child.poll() is None:
                        try:
                            comm = command("ps", "-o", "comm=", "-p", str(child.pid))
                            if comm in ("timeout", "systemd-run", "python3"):
                                child.send_signal(signal.SIGINT)
                        except Exception:
                            pass
                        cleanup_unit(cell_unit + ".scope")
                        try:
                            child.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait()
                    else:
                        cleanup_unit(cell_unit + ".scope")
    finally:
        # Defer termination signals while tearing down scopes and restoring the executor.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        try:
            if parent_slice is not None:
                cleanup_unit(parent_slice, revert=True)
            if stop_requested:
                command("sudo", "-n", "systemctl", "start", "--no-block", UNIT)
                restored, peers = wait(lambda: online(worker, fresh=True), 195,
                                       "executor failed registration on restore")
                record("restored", worker=restored, peers=peers)
            elif drain_requested and route is not None:
                admin(route + "/0", "-X", "POST")
                restored, peers = wait(lambda: online(worker, fresh=False), 195,
                                       "executor failed registration on restore")
                record("restored", worker=restored, peers=peers)
        finally:
            for sig, handler in prev_handlers.items():
                signal.signal(sig, handler)


def main(argv=None, *, entrypoints=None):
    parsed = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        policy, cell_meta = policy_mod.prepare_lease_policy(
            parsed["cells"],
            mode=parsed["mode"],
            memory_max=parsed["memory_max"],
            parent_memory_max=parsed["parent_memory_max"],
            entrypoints=entrypoints,
        )
    except policy_mod.PolicyViolation as err:
        raise SystemExit(f"policy refused: {err}") from err

    if parsed["dry_run"]:
        record("dry_run_ok", policy=policy.to_dict(), store_quiet=parsed["store_quiet"],
               store_baseline=parsed["store_baseline"], cells=parsed["cells"])
        return 0

    if socket.gethostname().split(".")[0] != HOST:
        raise SystemExit(f"lease requires {HOST}")

    with LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record("locked", policy=policy.to_dict())
        try:
            run(parsed["cells"], policy=policy, cell_meta=cell_meta, entrypoints=entrypoints,
                quiet=parsed["store_quiet"], baseline=parsed["store_baseline"])
        finally:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            finally:
                record("released")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
