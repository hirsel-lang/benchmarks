#!/usr/bin/env python3
"""Collect one oracle-checked fixed transfer window with perf stat or uprobes."""

import argparse
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import time

COUNTED = Path(__file__).resolve().parents[2] / "target/counted"

CLIENT = Path(__file__).with_name("keynote2_counted.mjs")
ADDRESS = ("127.0.0.1", 4110)


def signal_child(child, sig):
    if child.poll() is not None:
        return
    name = Path(f"/proc/{child.pid}/comm").read_text().strip()
    if name not in {"sudo", "perf", "bpftrace", "node", "MainThread", "hirsel-keynote2"}:
        raise RuntimeError(f"unexpected process {name} for {child.pid}")
    child.send_signal(sig)


@contextmanager
def running(command, **io):
    with subprocess.Popen(command, text=True, **io) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                signal_child(child, signal.SIGTERM)
                child.wait(timeout=20)


def line(stream, expected=None):
    if not select.select([stream], [], [], 120)[0]:
        raise ValueError(f"timed out waiting for {expected or 'collector output'}")
    value = stream.readline().strip("\x00 \r\n")
    if not value or (expected and value != expected):
        raise ValueError(f"expected {expected or 'collector output'}, received {value!r}")
    return value


def send(stream, value):
    stream.write(value + "\n")
    stream.flush()


def wait_tcp(child):
    deadline = time.monotonic() + 30
    while child.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(ADDRESS, timeout=0.1):
                return
        except OSError:
            time.sleep(0.03)
    raise ValueError("Place did not listen")


def record(client, tracer):
    line(tracer.stdout, "ready")
    send(client.stdin, "start")
    line(client.stdout, "settled")
    signal_child(tracer, signal.SIGINT)
    output, _ = tracer.communicate(timeout=30)
    if tracer.returncode not in (0, -signal.SIGINT, 128 + signal.SIGINT):
        raise ValueError(f"bpftrace exited {tracer.returncode}")
    counts = dict(re.findall(r"^@(\w+): (\d+)$", output, flags=re.MULTILINE))
    return {metric: int(value) for metric, value in counts.items()}


def trace(args, place, client, targets):
    symbols = json.loads(args.symbols.read_text())
    if symbols.keys() != targets.keys() or any(
        not names or any(not re.fullmatch(r"h[0-9a-f]{64}(?:\.[a-z.]+)?", name) for name in names)
        for names in symbols.values()
    ):
        raise ValueError("provide nonempty ELF symbol lists for all count rows")
    probes = ['BEGIN { printf("ready\\n"); }']
    for metric, names in symbols.items():
        attach = ",".join(f'uprobe:{args.place}:"{name}"' for name in names)
        probes.append(f"{attach} /pid == {place.pid}/ {{ @{metric} = count(); }}")
    script = args.out / "counts.bt"
    script.write_text("\n".join(probes) + "\n")
    with (args.out / "bpftrace.log").open("w") as log, running(
        [*args.sudo, "bpftrace", "-q", "-B", "none", script], stdout=subprocess.PIPE, stderr=log
    ) as tracer:
        return {"counts": record(client, tracer), "symbols": symbols}


def perf(args, place, client):
    counts = args.out / "perf.csv"
    control, ack = args.out / "control", args.out / "ack"
    os.mkfifo(control)
    os.mkfifo(ack)
    try:
        with (args.out / "perf.log").open("w") as log, os.fdopen(
            os.open(control, os.O_RDWR), "w", buffering=1
        ) as commands, os.fdopen(os.open(ack, os.O_RDWR), "r") as replies, running(
            [*args.sudo, "perf", "stat", "--no-big-num", "--no-inherit", "-x,",
             "-t", str(place.pid), "-e", "instructions:u", "-D", "-1",
             f"--control=fifo:{control},{ack}", "-o", counts], stdout=log, stderr=log
        ) as counter:
            send(commands, "enable")
            line(replies, "ack")
            send(client.stdin, "start")
            line(client.stdout, "settled")
            send(commands, "disable")
            line(replies, "ack")
            signal_child(counter, signal.SIGINT)
            if counter.wait(timeout=30) not in (0, -signal.SIGINT, 128 + signal.SIGINT):
                raise ValueError("perf failed to stop")
    finally:
        control.unlink()
        ack.unlink()
    with counts.open(newline="") as source:
        [[value, _, event, _, active, *_]] = list(
            csv.reader(row for row in source if row.strip() and not row.startswith("#"))
        )
    if event != "instructions:u" or not value.isdecimal() or int(value) <= 0 or float(active) != 100:
        raise ValueError("inactive leader user-instruction counter")
    return {"leader_instructions": int(value)}


def run(args):
    cohort = json.loads(subprocess.check_output([COUNTED, "cohort"]))
    expected = {key: cohort[key] for key in ("acks", "balances_sha256")}
    args.out.mkdir()
    if any(args.store.iterdir()):
        raise ValueError("Place requires a fresh Store directory")
    with (args.out / "place.log").open("w") as place_log, running(
        ["taskset", "-c", args.place_cpu, args.place, "--hirsel-n-place=1048576",
         "--listen", f"{ADDRESS[0]}:{ADDRESS[1]}"], stdout=place_log, stderr=place_log
    ) as place:
        wait_tcp(place)
        with (args.out / "client.log").open("w") as client_log, running(
            ["taskset", "-c", args.client_cpus, args.node, CLIENT, args.bindings, args.sdk,
             str(args.inflight)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=client_log
        ) as client:
            line(client.stdout, "ready")
            measured = trace(args, place, client, cohort["counts"]) if args.symbols else perf(args, place, client)
            send(client.stdin, "verify")
            oracle = json.loads(line(client.stdout))
            client.stdin.close()
            if (client.wait(timeout=30) or oracle != expected):
                raise ValueError("fixed transfer oracle failed")
    return dict(workload=cohort["workload"], inflight=args.inflight, **oracle, **measured)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("store", "out", "place", "bindings", "sdk"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--node", default="node")
    parser.add_argument("--inflight", type=int, default=1)
    parser.add_argument("--place-cpu", required=True)
    parser.add_argument("--client-cpus", required=True)
    parser.add_argument("--sudo", action="store_const", const=["sudo", "-n"], default=[])
    parser.add_argument("--symbols", type=Path, help="count these ELF symbols instead of measuring PMU events")
    args = parser.parse_args()
    (args.out / "transfer-counts.json").write_text(json.dumps(run(args), indent=2) + "\n")


if __name__ == "__main__":
    main()
