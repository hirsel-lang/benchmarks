"""Run the frozen SDK Wave 4 Node comparison under the qualification lease."""

import argparse
import csv
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import pwd
import random
import signal
import socket
import subprocess
import sys
import tempfile
import time

import keynote2_bb03_lease as lease
import keynote2_policy as policy


MEMORY = 2 * 1024**3
CLIENTS = 32
WARMUP = 6400
MEASURED = 11200
ACKS = CLIENTS * MEASURED
PEER_ITEMS = CLIENTS * (WARMUP + MEASURED)
PAIR_COUNT = 8
REVISIONS = {"before": "7b487e94", "after": "f0e241cd"}
EVENTS = {"cpu_core/cycles/u": "cycles", "cpu_core/instructions/u": "ins"}

# Independent sha256sum pins for the Compiler/SDK kit and Node 25.2.1.
FILE_DIGESTS = {
    "node": "ff2d367cbba86845f4634df2197955188549a129f486b88e955fac037ab29950",
    "peer.mjs": "40459c6152b301882d05bb50fea07f4229b102b0dfb236d47bd65f7a76271ab6",
    "client.mjs": "b2f521437c6a056860b97c8ec3a4c889de6dc5a2fb7423dd05a633d3c843d81d",
    "package.json": "1239d4d885dcad42201a27ed9324f8f0f760b78700d8db9ced39a511cffe7eae",
    "score.py": "e49996d0ea060d9be6f45fefd46f474b02996ae450fd3dd8b019280311f8a32c",
}
TREE_DIGESTS = {
    "before": "8db45829a753babfc28c83c50934b71531477a40c1aa757253abb581d4bb5e62",
    "after": "00e350cdb3733b5ca9be06a7f10c5ba9c775a03c9cea555cc9e901c37eb01b3c",
    "control": "0a2c7081c95e46eae868ba51da5d2a91e9d23abe0cc709a451609a5f0dabd2ab",
    "backend": "700236e0de5b1f639efa046c2061768910174d745f32dcf68155f8365629c0c0",
}


def file_digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"SDK4 fixture needs a regular file: {path}")
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def tree_digest(root, name):
    directory = root / name
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"SDK4 fixture needs a directory: {directory}")
    entries = sorted(directory.rglob("*"), key=lambda path: path.relative_to(root).as_posix())
    digest = hashlib.sha256()
    # Hash LC_ALL=C sorted sha256sum lines, with paths relative to the kit root.
    for path in entries:
        if path.is_symlink():
            raise ValueError(f"SDK4 fixture contains a symlink: {path}")
        if not path.is_dir():
            digest.update(f"{file_digest(path)}  {path.relative_to(root).as_posix()}\n".encode())
    return digest.hexdigest()


def check_fixture(kit):
    for name, expected in FILE_DIGESTS.items():
        if file_digest(kit / name) != expected:
            raise ValueError(f"SDK4 fixture digest mismatch: {name}")
    for name, expected in TREE_DIGESTS.items():
        if tree_digest(kit, name) != expected:
            raise ValueError(f"SDK4 fixture digest mismatch: {name}")
    if not os.access(kit / "node", os.X_OK):
        raise ValueError("SDK4 fixture Node must be executable")


def schedule():
    shapes = list(itertools.product((1, 40), (1, 4), ("recovered-fifo", "send-once")))
    for pair in range(PAIR_COUNT):
        order = shapes.copy()
        random.Random(67361 + pair // 2).shuffle(order)
        for position, (depth, width, arm) in enumerate(order):
            revisions = ("before", "after") if (position + pair) % 2 == 0 else ("after", "before")
            for revision in revisions:
                yield pair, revision, arm, depth, width


def read_pmu(path):
    counts = {}
    with path.open(newline="") as source:
        for row in csv.reader(source):
            if len(row) < 3 or row[2] not in EVENTS:
                continue
            metric = EVENTS[row[2]]
            if (len(row) < 5 or metric in counts or not row[0].isdigit()
                    or int(row[0]) <= 0 or float(row[4]) != 100):
                raise ValueError(f"unavailable, duplicate or multiplexed SDK4 counter: {row}")
            counts[metric] = int(row[0]) / ACKS
    if counts.keys() != set(EVENTS.values()):
        raise ValueError(f"missing SDK4 client counters in {path}")
    return counts


def receipt(key, kit, client, peer, pmu):
    pair, revision, arm, depth, width = key
    effective_width = min(depth, width)
    frames = PEER_ITEMS // effective_width
    expected_peer = dict(clients=CLIENTS, outCallItems=PEER_ITEMS, inBatchRows=PEER_ITEMS,
                         inBatchFrames=frames, widths={str(effective_width): frames})
    if peer != expected_peer:
        raise ValueError(f"SDK4 peer receipt mismatch for {key}: {peer}")
    if any(client.get(field) != expected for field, expected in
           dict(base=str(kit / revision), arm=arm, depth=depth, width=width,
                N=ACKS, overflow=0).items()):
        raise ValueError(f"SDK4 client receipt mismatch for {key}: {client}")
    if (not all(math.isfinite(client[name]) and client[name] > 0 for name in ("us", "p99", "p999"))
            or client["p999"] < client["p99"]):
        raise ValueError(f"invalid SDK4 client metrics for {key}: {client}")
    return {**client, "peer": peer, "ins": pmu["ins"], "cycles": pmu["cycles"],
            "pair": pair, "rev": revision}


def remaining(deadline, reserve=0):
    seconds = deadline - time.monotonic()
    if seconds <= reserve:
        raise TimeoutError("insufficient qualification lease time for SDK4")
    return seconds


def lease_context():
    active = policy.active_policy_from_env()
    cell = os.getenv(policy.ENV_CELL_SCOPE_CGROUP)
    if (socket.gethostname().split(".")[0] != lease.HOST or active is None
            or active.mode != policy.QUALIFICATION or active.process_max_bytes != MEMORY
            or not active.parent_slice or active.parent_cgroup is None or not cell):
        raise policy.PolicyViolation("SDK4 requires the bb03 2G qualification lease")
    if os.geteuid() != pwd.getpwnam("ops").pw_uid:
        raise policy.PolicyViolation("SDK4 must run as ops so the client can use the perf FIFOs")
    cell = Path(cell)
    policy.verify_cgroup_policy(
        cell, max_memory_bytes=active.parent_max_bytes, max_swap_bytes=0,
        parent_slice=active.parent_slice, parent_cgroup=active.parent_cgroup,
        parent_max_bytes=active.parent_max_bytes,
    )
    try:
        deadline = float(os.environ["KEYNOTE2_DRAIN_DEADLINE"])
    except (KeyError, ValueError) as err:
        raise policy.PolicyViolation("SDK4 requires a finite qualification lease deadline") from err
    if not math.isfinite(deadline):
        raise policy.PolicyViolation("SDK4 requires a finite qualification lease deadline")
    remaining(deadline, reserve=35)
    return active, cell, deadline


def check_scope(active, scope):
    cgroup = policy.process_cgroup()
    if cgroup != active.parent_cgroup / scope:
        raise policy.PolicyViolation("SDK4 is outside its shared qualification scope")
    limits = policy.verify_cgroup_policy(
        cgroup, max_memory_bytes=MEMORY, max_swap_bytes=0, parent_slice=active.parent_slice,
        parent_cgroup=active.parent_cgroup, parent_max_bytes=active.parent_max_bytes,
    )
    quota, period = (cgroup / "cpu.max").read_text().split()
    if (limits["effective_memory_max"] != MEMORY or limits["effective_swap_max"] != 0
            or policy.read_cgroup_limit_bytes(cgroup / "memory.max") != MEMORY
            or policy.read_cgroup_limit_bytes(cgroup / "memory.swap.max") != 0
            or quota == "max" or int(quota) != 2 * int(period)):
        raise policy.PolicyViolation("SDK4 needs a shared 2 GiB, zero-swap, 200% CPU scope")
    if os.sched_getaffinity(0) != {0, 2}:
        raise policy.PolicyViolation("SDK4 scope must run on CPUs 0 and 2")
    return cgroup, {**limits, "cpu_quota_us": int(quota), "cpu_period_us": int(period),
                    "affinity": {"harness": [0, 2], "peer": [2], "client": [0]}}


def wait_for_port(peer, stdout, deadline):
    while True:
        remaining(deadline)
        if peer.poll() is not None:
            raise RuntimeError(f"SDK4 peer exited before listening: {stdout}")
        with stdout.open() as source:
            first = source.readline()
        if first.endswith("\n"):
            port = int(first)
            if not 0 < port < 65536:
                raise ValueError(f"invalid SDK4 peer port: {port}")
            return port
        time.sleep(min(0.05, remaining(deadline)))


# Verify the actual client after sudo/setpriv, before exec and with PMU disabled.
CHECK_CLIENT = """
import os, sys
from pathlib import Path
expected, *command = sys.argv[1:]
if Path('/proc/self/cgroup').read_text().splitlines() != ['0::' + expected]:
    sys.exit('SDK4 client left the shared qualification scope')
if os.sched_getaffinity(0) != {0}:
    sys.exit('SDK4 client must run on CPU 0')
os.execv(command[0], command)
"""


def run_row(key, kit, out, scope, ctl, ack, deadline):
    remaining(deadline, reserve=35)
    pair, revision, arm, depth, width = key
    name = f"heldout-{pair}-{revision}-{arm}-{depth}-{width}"
    base = kit / revision
    env = dict(PATH=os.defpath, H=str(kit), SDK_BASE=str(base),
               HIRSEL_SDK=str(base / ("sdk-send-once" if arm == "send-once" else "sdk-fair")),
               HIRSEL_STORAGE="matched", MAX_INFLIGHT_PER_WORKER=str(depth),
               CTL=str(ctl), ACK=str(ack))
    args = ["--arm", arm, "--depth", str(depth), "--width", str(width),
            "--warmup", str(WARMUP // depth), "--seconds", str(MEASURED // depth)]
    peer_output = out / f"{name}.peer.jsonl"
    client_output = out / f"{name}.client.json"
    pmu_output = out / f"{name}.csv"
    with peer_output.open("w") as stdout, (out / f"{name}.peer.log").open("w") as stderr:
        peer = subprocess.Popen(["taskset", "-c", "2", "./node", "peer.mjs", *args],
                                env=env, cwd=kit, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr)
        try:
            port = wait_for_port(peer, peer_output, deadline)
            if policy.process_cgroup(peer.pid) != scope or os.sched_getaffinity(peer.pid) != {2}:
                raise policy.PolicyViolation("SDK4 peer must share the scope and run on CPU 2")
            env["HIRSEL_URL"] = f"ws://127.0.0.1:{port}/hirsel"
            scope_name = "/" + scope.relative_to(policy.CGROUP_ROOT).as_posix()
            cmd = ["taskset", "-c", "0", "sudo", "-n", "perf", "stat", "--delay=-1",
                   f"--control=fifo:{ctl},{ack}", "-x,", "-o", str(pmu_output),
                   "-e", ",".join(EVENTS), "--", "setpriv", "--reuid=ops", "--regid=ops",
                   "--init-groups", "env", "-i", *[f"{name}={value}" for name, value in env.items()],
                   sys.executable, "-c", CHECK_CLIENT, scope_name, "./node", "client.mjs", *args]
            with client_output.open("w") as client_log, (out / f"{name}.perf.log").open("w") as perf_log:
                remaining(deadline)
                client = subprocess.Popen(cmd, cwd=kit, env=env, stdout=client_log, stderr=perf_log)
                if client.wait(timeout=remaining(deadline)):
                    raise RuntimeError(f"SDK4 perf/client failed: {perf_log.name}")
        finally:
            peer.stdin.close()
        if peer.wait(timeout=remaining(deadline)):
            raise RuntimeError(f"SDK4 peer failed: {stderr.name}")

    _, peer_json = peer_output.read_text().splitlines()
    return receipt(key, kit, json.loads(client_output.read_text()), json.loads(peer_json),
                   read_pmu(pmu_output))


def collect(kit, out, scope, fifo_dir, deadline, placement):
    out.mkdir(parents=True, exist_ok=False)
    (out / "fixture.json").write_text(json.dumps({
        "revisions": REVISIONS, "files": FILE_DIGESTS, "trees": TREE_DIGESTS,
        "pair_start": 0, "pair_end": PAIR_COUNT, "placement": placement,
    }, indent=2) + "\n")
    partial = out / "heldout.partial.jsonl"
    with partial.open("x") as rows:
        for key in schedule():
            row = run_row(key, kit, out, scope, fifo_dir / "ctl", fifo_dir / "ack", deadline)
            rows.write(json.dumps(row, allow_nan=False) + "\n")
            rows.flush()

    score = subprocess.check_output(
        [sys.executable, "-I", str(kit / "score.py"), partial.name, str(PAIR_COUNT)],
        cwd=out, text=True, timeout=remaining(deadline),
    )
    (out / "score.txt").write_text(score)
    partial.rename(out / "heldout.jsonl")


def launch(kit, out, active, deadline):
    unit = f"keynote2-sdk4-{os.getpid()}-{time.monotonic_ns()}"
    scope = unit + ".scope"
    with tempfile.TemporaryDirectory(prefix="keynote2-sdk4-", dir="/dev/shm") as temp:
        for fifo in ("ctl", "ack"):
            os.mkfifo(Path(temp) / fifo, 0o600)
        cmd = [sys.executable, str(Path(__file__).resolve()), str(kit), str(out), scope, temp]
        trampoline = policy.build_scope_trampoline_cmd(
            cmd, max_memory_bytes=MEMORY, max_swap_bytes=0, parent_slice=active.parent_slice,
            parent_cgroup=active.parent_cgroup, parent_max_bytes=active.parent_max_bytes,
        )
        command = ["systemd-run", "--user", "--scope", "--quiet", f"--slice={active.parent_slice}",
                   f"--unit={unit}", "-p", "AllowedCPUs=0,2", "-p", f"MemoryMax={MEMORY}",
                   "-p", "MemorySwapMax=0", "-p", "CPUQuota=200%", "--", "taskset", "-c", "0,2",
                   *trampoline]
        remaining(deadline, reserve=35)
        proc = subprocess.Popen(command)
        try:
            if proc.wait(timeout=remaining(deadline)):
                raise RuntimeError(f"SDK4 scope failed: {scope}")
        finally:
            # The lease also tears down the parent slice if scope cleanup fails.
            lease.cleanup_unit(scope)
            proc.wait(timeout=15)
            events = active.parent_cgroup / scope / "cgroup.events"
            try:
                if "populated 1" in events.read_text().splitlines():
                    raise RuntimeError(f"SDK4 children remain in {scope}")
            except FileNotFoundError:
                pass


def main(argv):
    parser = argparse.ArgumentParser(prog="keynote2_split.py sdk4-heldout", allow_abbrev=False)
    parser.add_argument("--kit", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--pair-offset", type=int, required=True, choices=(0,))
    parser.add_argument("--pair-count", type=int, required=True, choices=(PAIR_COUNT,))
    args = parser.parse_args(argv)
    try:
        kit, out = args.kit.resolve(), args.out.resolve()
        if out.is_relative_to(kit):
            raise ValueError("SDK4 output must be outside the frozen fixture")
        active, cell, deadline = lease_context()
        if policy.process_cgroup() != cell:
            raise policy.PolicyViolation("SDK4 must start in the qualification lease cell scope")
        if lease.unit("ActiveState") != "inactive":
            raise policy.PolicyViolation("SDK4 requires the executor to be stopped by the lease")
        previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
        try:
            launch(kit, out, active, deadline)
        finally:
            signal.signal(signal.SIGTERM, previous)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        parser.exit(1, f"SDK4 refused or failed: {err}\n")


if __name__ == "__main__":
    kit, out, scope, fifo_dir = sys.argv[1:]
    active, _, deadline = lease_context()
    cgroup, placement = check_scope(active, scope)
    check_fixture(Path(kit))
    collect(Path(kit), Path(out), cgroup, Path(fifo_dir), deadline, placement)
