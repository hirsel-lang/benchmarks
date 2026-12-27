#!/usr/bin/env python3
"""Run the native, SDK-only or layered keynote 2 diagnostic (Method 16.10)."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

PORT = 44110
N_PLACE = 1 << 20


def cpus(value):
    result = set()
    for item in value.split(","):
        lo, *tail = map(int, item.split("-"))
        hi, = tail or [lo]
        if lo < 0 or hi < lo:
            raise ValueError(value)
        result.update(range(lo, hi + 1))
    return result


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["native", "sdk", "decompose"])
    parser.add_argument("--accounts", type=int, default=100_000)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--alpha", type=float, default=0)
    parser.add_argument("--depth", type=int, default=1)
    parser.add_argument("--warmup", type=float, default=30)
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--pairs", type=int, default=10_000_000)
    parser.add_argument("--rate", type=int, default=0, help="native open-loop arrivals/s")
    parser.add_argument("--server-cpus", required=True)
    parser.add_argument("--client-cpus", required=True)
    parser.add_argument("--peer-cpus", help="loopback null peer pin, from the client cpuset if omitted")
    parser.add_argument("--output", type=Path, help="new directory for logs, exchanges and metrics")
    parser.add_argument("--no-profile", action="store_true", help="skip SDK allocation and CPU sampling passes")
    a = parser.parse_args()
    if (not 3 <= a.accounts <= 2**32 - 1 or not 1 <= a.workers <= a.pairs
            or a.depth < 1 or not 0 <= a.rate <= 2**32 - 1
            or not all(map(math.isfinite, (a.alpha, a.warmup, a.seconds)))
            or a.alpha < 0 or a.warmup < 0 or a.seconds <= 0):
        parser.error("invalid workload dimensions")
    if a.rate and a.mode != "native":
        parser.error("the upstream comparison uses closed loop; --rate applies to native")
    try:
        server, client = cpus(a.server_cpus), cpus(a.client_cpus)
        peer = cpus(a.peer_cpus) if a.peer_cpus else None
    except ValueError:
        parser.error("invalid CPU list")
    if not a.peer_cpus and a.mode != "native":
        available = sorted(client)
        if len(available) < 2:
            parser.error("provide at least two client CPUs or set --peer-cpus")
        a.peer_cpus = str(available[-1])
        peer = {available[-1]}
        client.remove(available[-1])
        a.client_cpus = ",".join(map(str, sorted(client)))
    pins = [server, client] + ([peer] if peer else [])
    if any(p - os.sched_getaffinity(0) for p in pins) or sum(map(len, pins)) != len(set.union(*pins)):
        parser.error("CPU sets must be disjoint and available in the current process affinity")
    return a


def command(cpus, argv):
    return ["taskset", "-c", cpus, *map(str, argv)]


@contextmanager
def process(cpus, argv, log, **kw):
    with log.open("w") as out:
        p = subprocess.Popen(command(cpus, argv), stdout=out, stderr=subprocess.STDOUT, **kw)
        try:
            yield p
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()


def last_json(log):
    for line in reversed(log.read_text().splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise RuntimeError(f"no JSON result in {log}")


def cpu_per_call(row):
    # CPU snapshots include the drain, so divide by every completed call in that span.
    completed = row["samples"] + row["drained_after_window"]
    return {name: value / completed for name, value in row["cpu_seconds"].items()}


class Session:
    def __init__(self, args, build, out):
        self.args = args
        self.build = build
        self.out = out
        self.work = build / "keynote2"
        self.place = build / "bin/hirsel-keynote2"
        self.native = build / "bin/keynote2-native"
        self.metadata = json.loads((build / "keynote2-layered.json").read_text())
        with self.place.open("rb") as image:
            self.metadata["place_sha256"] = hashlib.file_digest(image, "sha256").hexdigest()
        self.store = Path(self.metadata["store"])
        self.config = {
            "accounts": args.accounts,
            "workers": args.workers,
            "alpha": args.alpha,
            "depth": args.depth,
            "warmup": args.warmup,
            "seconds": args.seconds,
            "pairs": args.pairs,
            "rate": args.rate,
            "clock_ticks": os.sysconf("SC_CLK_TCK"),
            "url": f"ws://127.0.0.1:{PORT}/hirsel",
            "bindings": str(build / "keynote2-sdk"),
            "client_state": str(out / "client-state"),
            "exchange": str(out / "exchange.json"),
            "native_bindings": str(out / "bindings.json"),
            "pair_file": str(out / "pairs.bin"),
        }
        self.env = os.environ | {
            "HIRSEL_SDK": self.config["bindings"],
            "HIRSEL_URL": self.config["url"],
            "HIRSEL_STORAGE": "node",
            "HIRSEL_STATE_DIR": self.config["client_state"],
            "SEED_ACCOUNTS": str(args.accounts),
            "SEED_INITIAL_BALANCE": "1000000000",
            "WARMUP_SECONDS": str(args.warmup),
            "BENCH_PRECOMPUTED_TRANSFER_PAIRS": str(args.pairs),
            "BENCH_PIPELINED": "1" if args.depth > 1 else "0",
            "MAX_INFLIGHT_PER_WORKER": str(args.depth),
        }
        for key in ("VERIFY", "CONVEX_USE_SHARDED_COUNTER"):
            self.env.pop(key, None)

    def configure(self, label, **extra):
        path = self.out / f"{label}.json"
        path.write_text(json.dumps(self.config | extra) + "\n")
        return path

    def node(self, mode, path):
        return ["node", "--import", "tsx", "src/driver.mjs", mode, path]

    def run(self, mode, label=None, **extra):
        label = label or mode
        path = self.configure(label, **extra)
        if mode == "native":
            argv = [self.native, path, self.config["native_bindings"], self.config["pair_file"]]
        else:
            argv = self.node(mode, path)
        log = self.out / f"{label}.log"
        budget = self.args.warmup + self.args.seconds + 120
        with log.open("w") as out:
            result = subprocess.run(command(self.args.client_cpus, argv), cwd=self.work, env=self.env,
                                    stdout=out, stderr=subprocess.STDOUT, timeout=budget)
        if result.returncode:
            raise RuntimeError(f"{label} exited {result.returncode}; see {log}\n{log.read_text()[-3000:]}")
        return last_json(log) if mode != "prepare" else None

    @contextmanager
    def serving(self):
        # The dedicated build bakes this directory into the executable. Move only
        # the store that this session created and keep it for inspection.
        with (self.store.parent / ".layered.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if any(self.store.iterdir()):
                raise RuntimeError(f"dedicated store must start empty: {self.store}")
            try:
                with socket.create_connection(("127.0.0.1", PORT), timeout=0.2):
                    raise RuntimeError(f"Place port {PORT} is already bound")
            except ConnectionRefusedError:
                pass
            argv = [self.place, f"--hirsel-n-place={N_PLACE}", "--listen", f"127.0.0.1:{PORT}"]
            log = self.out / "place.log"
            try:
                with process(self.args.server_cpus, argv, log) as p:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and p.poll() is None:
                        try:
                            with socket.create_connection(("127.0.0.1", PORT), timeout=0.2):
                                break
                        except ConnectionRefusedError:
                            time.sleep(0.03)
                    else:
                        raise RuntimeError(f"Place failed to start; see {log}")
                    self.config["place_pid"] = p.pid
                    self.run("seed")
                    yield
            finally:
                self.config.pop("place_pid", None)
                archive = Path(tempfile.mkdtemp(prefix="layered-store-", dir=self.store.parent))
                self.store.rename(archive / "hirsel")
                self.store.mkdir()
                (self.out / "store-path").write_text(str(archive / "hirsel") + "\n")

    def sdk(self):
        rows = {}
        for name in ("in-process", "loopback"):
            common = {"storage": "memory"}
            if name == "in-process":
                rows[name] = self.run(name, **common)
                if not self.args.no_profile:
                    rows[name]["profile_pass"] = self.run(name, "profile-in-process",
                                                          profile=str(self.out / "in-process-profile.json"),
                                                          **common)
                continue
            cfg = self.configure("peer")
            log = self.out / "peer.log"
            with process(self.args.peer_cpus, self.node("peer", cfg), log, cwd=self.work, env=self.env) as p:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and p.poll() is None:
                    try:
                        port = last_json(log)["port"]
                        break
                    except (RuntimeError, json.JSONDecodeError):
                        time.sleep(0.03)
                else:
                    raise RuntimeError(f"null peer failed to start; see {log}")
                common |= {"peer_pid": p.pid, "null_url": f"ws://127.0.0.1:{port}/hirsel"}
                rows[name] = self.run(name, **common)
                if not self.args.no_profile:
                    rows[name]["profile_pass"] = self.run(name, "profile-loopback",
                                                          profile=str(self.out / "loopback-profile.json"),
                                                          **common)
                durable = common | {"storage": "node"}
                rows["loopback-node-storage"] = self.run(name, "loopback-node-storage", **durable)
                if not self.args.no_profile:
                    rows["loopback-node-storage"]["profile_pass"] = self.run(
                        name, "profile-loopback-node-storage",
                        profile=str(self.out / "loopback-node-storage-profile.json"), **durable)
        return rows

    def results(self):
        self.run("prepare")
        rows = {}
        with self.serving():
            if self.args.mode == "sdk":
                self.run("capture")
                self.run("verify", "verify-capture")
            else:
                rows["native"] = self.run("native")
                self.run("verify", "verify-native")
                if self.args.mode == "decompose":
                    rows["upstream"] = self.run("upstream")
                    self.run("verify", "verify-upstream")
                    rows["bare"] = self.run("bare", storage="node")
                    self.run("verify", "verify-bare")
                    self.run("capture")
                    rows["sdk-null"] = self.sdk()
                    rows["noop"] = self.run("noop")
                    rows["native-repeat"] = self.run("native", "native-repeat")
                    self.run("verify", "verify-native-repeat")
                    rows["upstream-repeat"] = self.run("upstream", "upstream-repeat")
                    self.run("verify", "verify-upstream-repeat")
        if self.args.mode == "sdk":
            rows = self.sdk()
        return rows


def print_rows(rows):
    print("| Cell | TPS | p50 µs | p90 µs | p99 µs | p99.9 µs | max µs | Peak in flight | CPU µs/completion by process |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for name, row in rows.items():
        if name == "sdk-null":
            for transport, sample in row.items():
                print_row(f"sdk-null/{transport}", sample)
        else:
            print_row(name, row)


def print_row(name, row):
    lat = " | ".join(str(row["latency_us"][key]) for key in ("p50", "p90", "p99", "p999", "max"))
    cpu = ", ".join(f"{k} {v * 1e6:.2f}" for k, v in row["cpu_seconds_per_call"].items())
    print(f"| {name} | {row['tps']:.1f} | {lat} | {row['calls_in_flight']['peak']} | {cpu} |")


def annotate(rows):
    for row in rows.values():
        if "samples" not in row:
            annotate(row)
            continue
        row["cpu_seconds_per_call"] = cpu_per_call(row)
        if "profile_pass" in row:
            row["profile_pass"]["cpu_seconds_per_call"] = cpu_per_call(row["profile_pass"])


def decompose(rows):
    def cpu(row, process):
        return row["cpu_seconds_per_call"][process] * 1e6

    def aa(label):
        a, b = rows[label], rows[label + "-repeat"]
        return {
            "tps_delta_percent": 100 * (b["tps"] / a["tps"] - 1),
            "cpu_us_per_call_delta": {k: cpu(b, k) - cpu(a, k) for k in a["cpu_seconds"]},
        }

    null = rows["sdk-null"]
    socket, inproc = null["loopback"], null["in-process"]
    return {
        "native_driver_and_socket": cpu(rows["native"], "native"),
        "place": cpu(rows["native"], "place"),
        "upstream_noop_driver": cpu(rows["noop"], "upstream_node"),
        "upstream_minus_bare_real": cpu(rows["upstream"], "upstream_node") - cpu(rows["bare"], "sdk_loop"),
        "sdk_bare_loop_memory_and_inprocess_peer": cpu(inproc, "sdk_loop"),
        "sdk_bare_loop_memory_loopback": cpu(socket, "sdk_loop"),
        "wire_socket_delta_both_processes": cpu(socket, "sdk_loop") + cpu(socket, "null_peer") - cpu(inproc, "sdk_loop"),
        "node_storage_delta_on_loopback": cpu(null["loopback-node-storage"], "sdk_loop") - cpu(socket, "sdk_loop"),
    }, {name: aa(name) for name in ("native", "upstream")}


def main():
    args = arguments()
    build = Path(os.environ.get("STORE_BENCH_BUILD", "/tmp/store-bench-build")).resolve()
    if not (build / "keynote2-layered.json").is_file():
        raise SystemExit(f"{build}: run make keynote2-layered with dedicated build and data roots")
    if args.output:
        out = args.output.resolve()
        out.mkdir(parents=True)
    else:
        out = Path(tempfile.mkdtemp(prefix="keynote2-layered-"))
    print(f"Local diagnostic. Artifacts in {out}", flush=True)
    session = Session(args, build, out)
    rows = session.results()
    annotate(rows)
    print_rows(rows)
    payload = {
        "scope": "local diagnostic", "mode": args.mode, "build": session.metadata, "output": str(out),
        "config": {key: value for key, value in vars(args).items() if key != "output"}, "rows": rows,
    }
    if args.mode == "decompose":
        layers, repeats = decompose(rows)
        payload.update(cpu_us_per_completion=layers, aa=repeats)
        print("\n| CPU attribution | µs/completion |\n|---|---:|")
        for name, value in layers.items():
            print(f"| {name.replace('_', ' ')} | {value:.2f} |")
        print("\n| A/A repeat | TPS change | CPU µs/completion change |\n|---|---:|---|")
        for name, row in repeats.items():
            delta = ", ".join(f"{k} {v:+.2f}" for k, v in row["cpu_us_per_call_delta"].items())
            print(f"| {name} | {row['tps_delta_percent']:+.2f}% | {delta} |")
    if args.mode == "sdk":
        print("\n| SDK transport | Calls/CPU-s | V8 allocations/call est. | V8 bytes/call est. | Clones/call | Encodes/call | Decodes/call | Socket writes/call |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|")
        for name, row in rows.items():
            instrumented = row.get("profile_pass", {})
            profile, counts = instrumented.get("profile", {}), instrumented.get("counts_per_call", {})
            values = [row["calls_per_sdk_core_second"]]
            if instrumented:
                values.extend([
                    profile["v8_allocations_per_call_est"], profile["v8_allocated_bytes_per_call_est"],
                    counts["structured_clones"], counts["args_encoded"] + counts["frames_encoded"],
                    counts["results_decoded"] + counts["frames_decoded"], counts["socket_writes"],
                ])
            formatted = " | ".join(f"{v:.2f}" for v in values) + " |" + " — |" * (7 - len(values))
            print(f"| {name} | {formatted}")
    line = json.dumps(payload, allow_nan=False)
    (out / "result.json").write_text(line + "\n")
    print(line)


if __name__ == "__main__":
    main()
