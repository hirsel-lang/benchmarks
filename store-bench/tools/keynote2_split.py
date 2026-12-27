#!/usr/bin/env python3
"""Run one drained keynote2 fair, send-once, null Place, or multi-process backend cell."""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

if __name__ == "__main__" and sys.argv[1:2] == ["sdk4-heldout"]:
    # The frozen Node fixture has no dependency on the Place driver or its Python environment.
    import keynote2_sdk4

    sys.exit(keynote2_sdk4.main(sys.argv[2:]))

import keynote2_policy as policy_mod
import keynote2_r4 as r4
import keynote2_run as k2
import keynote2_stdb as stdb
from keynote2_diag import deltas, threads
from keynote2_layered import cpus as cpu_set


def measure(start_ms, seconds, device, place, drivers):
    sampler = Path(__file__).resolve().parents[2] / "target/counters"
    block = (Path("/sys/block") / device).resolve(strict=True).relative_to("/sys/devices")
    cmd = [sampler, block, str(start_ms), str(seconds * 1000), str(os.sysconf("SC_CLK_TCK")),
           place.relative_to("/sys/fs/cgroup")]
    for group, pid in drivers:
        cmd.extend([group.relative_to("/sys/fs/cgroup"), str(pid)])
    return json.loads(subprocess.check_output(cmd))


def wait_for(test, deadline, description):
    while not test():
        if time.monotonic() >= deadline:
            raise TimeoutError(description)
        time.sleep(0.1)


def backend_tree():
    tree = k2.K2.with_name("keynote2-backend")
    if tree.exists():
        shutil.rmtree(tree)
    shutil.copytree(k2.K2, tree, symlinks=True, ignore=shutil.ignore_patterns("node_modules"))
    (tree / "node_modules").symlink_to(k2.K2 / "node_modules", target_is_directory=True)
    patch = k2.base.SUITE / "engines/keynote2/backend-queues.patch"
    subprocess.run(["git", "apply", "-p1", patch], cwd=tree, check=True)
    return tree


def totals(engine, args):
    extra = {"SB_ACCOUNT_ORACLE": "1"} if args.account_oracle else {}
    k2.client(engine, "verify", extra, None, args, args.k2_cell_timeout, "split-verify")
    line = next(line for line in (engine.logs / "client-split-verify.log").read_text().splitlines()
                if line.startswith('{"verified"'))
    return json.loads(line)["verified"]["totals"]


def ack_checksum(results):
    balances = [k2.INITIAL] * k2.ACCOUNTS
    for path in results:
        deltas = struct.unpack(f"<{k2.ACCOUNTS}d", path.with_suffix(".json.deltas").read_bytes())
        if any(not delta.is_integer() for delta in deltas) or sum(deltas) != 0:
            raise RuntimeError(f"invalid acknowledged transfer deltas in {path}")
        for account, delta in enumerate(deltas):
            balances[account] += int(delta)
    digest = hashlib.sha256()
    for account, balance in enumerate(balances):
        digest.update(struct.pack("<IQ", account, balance))
    return digest.hexdigest()


def start_pmu(args, engine, start_ms):
    group = engine.durable.cgroup.relative_to("/sys/fs/cgroup")
    # Start perf before the shared gate. Its delay bounds the gap to the first counter sample.
    delay_ms = max(1, start_ms - time.time_ns() // 1_000_000)
    with (args.out / "perf.csv").open("w") as log:
        return subprocess.Popen(
            ["sudo", "-n", "perf", "stat", "-x,", "-a", "-C", args.cpus,
             "-e", "cpu_core/cycles/,cpu_core/instructions/", "-G", f"{group},{group}",
             "--delay", str(delay_ms), "--timeout", str(args.seconds * 1000)],
            stdout=log, stderr=subprocess.STDOUT)


def pmu_counts(path):
    counters = {}
    with path.open() as source:
        for row in csv.reader(source):
            if len(row) > 5 and row[2].startswith("cpu_core/"):
                if not row[0].isdecimal() or int(row[0]) <= 0 or float(row[5]) < 99:
                    raise RuntimeError(f"unavailable or multiplexed PMU counter: {row}")
                counters[row[2].split("/")[1]] = int(row[0])
    if counters.keys() != {"cycles", "instructions"}:
        raise RuntimeError(f"missing PMU counters: {counters}")
    return counters


def placement(proc, expected, expected_memory_bytes=2147483648, expected_data_bytes=None):
    observed = os.sched_getaffinity(proc.proc.pid)
    if observed != cpu_set(expected):
        raise RuntimeError(f"{proc.name}: expected CPU mask {expected}, observed {sorted(observed)}")
    memory = (proc.cgroup / "memory.max").read_text().strip()
    swap = (proc.cgroup / "memory.swap.max").read_text().strip()
    limit = next(line for line in Path(f"/proc/{proc.proc.pid}/limits").read_text().splitlines()
                 if line.startswith("Max data size"))
    want_mem = str(expected_memory_bytes)
    want_data = str(expected_data_bytes if expected_data_bytes is not None else expected_memory_bytes)
    if memory != want_mem or swap != "0" or limit.split()[3:5] != [want_data] * 2:
        raise RuntimeError(f"{proc.name}: unexpected memory limits: {memory}, {swap}, {limit}")
    return {"cpus": sorted(observed), "memory_max": int(memory), "data_limit": int(want_data), "swap_max": int(swap)}


def parse_inflight(raw):
    if raw == "off":
        return "off"
    try:
        val = int(raw)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"invalid --inflight {raw!r}: use 'off' or a positive integer") from err
    if val <= 0:
        raise argparse.ArgumentTypeError(f"invalid --inflight {raw!r}: must be positive")
    return str(val)


def count_schedule_offered(schedule_path, warmup, seconds):
    raw = schedule_path.read_bytes()
    if len(raw) % 8 != 0:
        raise RuntimeError(f"incomplete schedule file: {schedule_path}")
    due = struct.unpack(f"<{len(raw) // 8}Q", raw)
    warmup_ns = round(warmup * 1e9)
    end_ns = round((warmup + seconds) * 1e9)
    return sum(1 for ts in due if warmup_ns <= ts < end_ns)


class NativeSpacetime(k2.Engine):
    ADDRESS = "127.0.0.1:3300"

    def start_spacetimedb(self, reopen=False):
        bindir = self.args.stdb_bin
        data = self.work / "stdb"
        env = {**os.environ, "HOME": str(self.work)}
        private, public = self.work / "jwt-private.pem", self.work / "jwt-public.pem"
        if not reopen:
            self.provenance = stdb.admit_inputs(k2.manifest_pin()["rust_module"])
            data.mkdir()
            subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt",
                            "ec_paramgen_curve:P-256", "-out", private], check=True, timeout=15)
            subprocess.run(["openssl", "pkey", "-in", private, "-pubout", "-out", public],
                           check=True, timeout=15)
        argv = [bindir / "spacetimedb-standalone", "start", "--listen-addr", self.ADDRESS,
                "--data-dir", data, "--non-interactive",
                "--jwt-priv-key-path", private, "--jwt-pub-key-path", public,
                *getattr(self.args, "stdb_flags", ())]
        stdb.refuse_memory(argv)
        self.durable = k2.Proc("stdb-reopen" if reopen else "stdb", argv, env, self.args.cpus,
                               self.args.memory_max, self.logs, strict_limits=self.strict_limits,
                               policy=self.policy)
        self.parts.append(self.durable)
        k2.wait_tcp(3300, alive=self.durable.alive)
        if not reopen:
            command = [bindir / "spacetimedb-cli", "publish", "--server", f"http://{self.ADDRESS}",
                       "--bin-path", stdb.ARTIFACT, "-y", stdb.DATABASE]
            with (self.logs / "stdb-publish.log").open("w") as log:
                subprocess.run(command, env=env, check=True, stdout=log, stderr=subprocess.STDOUT,
                               timeout=60)
        argv = Path(f"/proc/{self.durable.proc.pid}/cmdline").read_bytes().decode().split("\0")
        self.attestation = stdb.admit_server(stdb.wait_facts(f"http://{self.ADDRESS}", self.durable.alive),
                                             argv, data, self.provenance)
        self.client_env = {"SB_CONNECTOR": "spacetimedb", "STDB_URL": f"ws://{self.ADDRESS}",
                           "STDB_MODULE": stdb.DATABASE, "STDB_CONFIRMED_READS": getattr(self.args, "stdb_confirmed", "1")}

    def reopen_spacetimedb(self):
        server = self.durable
        binary = (self.args.stdb_bin / "spacetimedb-standalone").resolve(strict=True)
        k2.sigkill(server, binary)
        self.parts.remove(server)
        self.start_spacetimedb(reopen=True)


def run_drivers(args, engine, deadline):
    tree = backend_tree() if args.arm in ("backend", "send-once") else k2.K2
    slices = r4.partition_workers(args.clients, args.processes)
    workers = slices[0]["worker_count"]
    is_r4 = bool(getattr(args, "r4_diagnostic", False))
    driver = ["node", "--import", "tsx", "src/storebench.ts", "run"]
    gate = args.out / "start-ms"
    results = [args.out / f"driver-{i}.json" for i in range(args.processes)]
    latency_paths = [args.out / f"driver-{i}.latency" for i in range(args.processes)] if args.rate is not None else None
    env = k2.node_env({**engine.client_env,
                       **k2.window_env(args.seconds, args.warmup, args.alpha, workers, args.inflight),
                       "SB_SPLIT_GATE": str(gate), "SB_PROFILE_WINDOW": "1",
                       "SB_SPLIT_TOTAL_WORKERS": str(args.clients)})
    if args.arm == "null":
        env["HIRSEL_NULL"] = "1"
    if args.sdk_inflight:
        inflight = Path(__file__).with_name("keynote2_inflight.mjs")
        env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} --import={inflight}".strip()
    if args.account_oracle:
        env["SB_ACCOUNT_ORACLE"] = "1"

    schedule_path = None
    offered = None
    if is_r4:
        env["SB_R4_DIAGNOSTIC"] = "1"
        env["SB_R4_STAGE_TRACE"] = "1"
        env["SB_OP_STREAM_MODE"] = "disjoint"
        env["SB_OP_SEED"] = str(args.op_seed)
        env["SB_PROCESS_COUNT"] = str(args.processes)
        if args.idle_baseline:
            env["SB_IDLE_BASELINE"] = "1"
        elif args.rate is not None:
            if args.schedule:
                schedule_path = args.schedule.resolve()
                offered = count_schedule_offered(schedule_path, args.warmup, args.seconds)
            else:
                schedule_path, offered = k2.fixed_schedule(
                    args.out, args.rate, args.warmup, args.seconds, seed=args.arrival_seed
                )
            env["SB_ARRIVAL_SCHEDULE"] = str(schedule_path)
        else:
            env["SB_REFILL_MODE"] = args.refill_mode
        if getattr(args, "r4_transport_overlay", None) is not None:
            staged_overlay = r4.stage_transport_overlay(
                args.r4_transport_overlay, k2.SDK, args.out / ".r4-overlay"
            )
            env["SB_R4_TRANSPORT_OVERLAY"] = str(staged_overlay)
            env["SB_R4_OVERLAY_MODE"] = "send-once" if args.arm == "send-once" else "recovered"
            env["SB_R4_OVERLAY_IDENTITY"] = "1" if getattr(args, "r4_overlay_identity", False) else "0"

    policy = getattr(args, "policy", None) or engine.policy
    driver_mem_bytes, driver_data_bytes, total_client_mem_bytes = policy.validate_client_split(
        args.memory_max, args.processes, strict_limits=args.strict_limits
    )
    driver_mem_spec = str(driver_mem_bytes)
    if not args.strict_limits:
        driver_data_bytes = None

    processes = []
    profile = None
    pmu = None
    place_pid = engine.durable.proc.pid
    try:
        for i, out in enumerate(results):
            proc_env = {**env, "SB_OUT": str(out), "SB_SPLIT_WORKER_OFFSET": str(slices[i]["worker_offset"])}
            if is_r4:
                proc_env["SB_PROCESS_INDEX"] = str(i)
            if latency_paths is not None:
                proc_env["SB_ARRIVAL_RECORDS"] = str(latency_paths[i])
            processes.append(k2.Proc(
                f"driver-{i}", driver, proc_env,
                args.k2_client_cpus, driver_mem_spec, args.out,
                cwd=tree, strict_limits=args.strict_limits, data_limit=driver_data_bytes,
                policy=policy))

        def ready():
            for i, p in enumerate(processes):
                if not p.alive():
                    raise RuntimeError(f"driver-{i} exited before the start; see {args.out}")
            if not engine.alive():
                raise RuntimeError("Place exited before the start")
            return all(path.with_suffix(".json.ready").exists() for path in results)

        start_deadline = deadline - args.seconds - 45
        wait_for(ready, start_deadline, "drivers did not finish setup and warmup")
        observed_placement = {}
        if args.strict_limits:
            server_mem_bytes = r4.parse_memory_bytes(args.memory_max)
            driver_placements = [
                placement(p, args.k2_client_cpus, driver_mem_bytes, driver_data_bytes)
                for p in processes
            ]
            if sum(d["memory_max"] for d in driver_placements) != total_client_mem_bytes:
                raise RuntimeError("total driver memory_max disagrees with fixed client memory budget")
            observed_placement = {
                "server": placement(engine.durable, args.cpus, server_mem_bytes, server_mem_bytes),
                "drivers": driver_placements,
                "client_memory_max_total": total_client_mem_bytes,
            }
        wait_for(lambda: os.getloadavg()[0] < 1, start_deadline, "load1 stayed above the start limit")
        assert_drained()
        load = os.getloadavg()[0]
        if load >= 1:
            raise RuntimeError(f"load rose before timing: {load}")
        start_ms = int(time.time() * 1000) + 1500
        if args.pmu:
            pmu = start_pmu(args, engine, start_ms)
        pending_gate = gate.with_suffix(".tmp")
        pending_gate.write_text(str(start_ms))
        pending_gate.rename(gate)
        start_threads = threads(place_pid)
        if args.prof:
            with (args.out / "prof.log").open("w") as log:
                profile = subprocess.Popen(["sh", "-c", 'sleep 6.5 && exec "$@"', "sh",
                                            "sudo", "-n", *args.prof, "attach", str(engine.durable.proc.pid),
                                            "--duration", str(args.prof_seconds), "--kernel", "--debug",
                                            str(args.debug), "--set", "host.prof.stack_bytes=65408",
                                            "--out", str(args.out / "profile.hprof")],
                                           stdout=log, stderr=subprocess.STDOUT)
        counters = measure(start_ms, args.seconds, args.device,
                                         engine.durable.cgroup,
                                         [(p.cgroup, p.proc.pid) for p in processes])
        place_threads = deltas(start_threads, threads(place_pid))
        for p in processes:
            if p.proc.wait(timeout=max(1, deadline - time.monotonic())):
                raise RuntimeError(f"{p.name} failed; see {p.out.name}")
        if profile and profile.wait(timeout=max(1, deadline - time.monotonic())):
            raise RuntimeError(f"profiler failed; see {args.out / 'prof.log'}")
        if pmu and pmu.wait(timeout=10):
            raise RuntimeError(f"perf stat failed; see {args.out / 'perf.csv'}")
        receipts = [json.loads(path.read_text()) for path in results]
        audits_per_proc = [stdb.ws_audits([args.out / f"driver-{i}.log"]) for i in range(args.processes)]
        registration = None
        if is_r4:
            effective_refill = ("idle" if args.idle_baseline
                                else "scheduled" if args.rate is not None
                                else args.refill_mode)
            registration = r4.validate_registrations(
                args.arm, receipts, audits_per_proc,
                expected_clients=args.clients,
                expected_processes=args.processes,
                expected_op_seed=args.op_seed,
                transfer_unrecovered=(args.arm == "send-once"),
                expected_refill_mode=effective_refill,
            )
        transport = None
        if args.arm == "spacetimedb":
            if any(r["stdb_confirmed_reads"] is not True for r in receipts):
                raise stdb.Refused("SpacetimeDB drivers must use confirmed reads")
            transport = stdb.admit_transport([a for proc_a in audits_per_proc for a in proc_a])
        snapshots = [r["result"] for r in receipts]
        starts = [next(json.loads(line.removeprefix("profile-window "))["start_unix_ms"]
                       for line in (args.out / f"driver-{i}.log").read_text().splitlines()
                       if line.startswith('profile-window {"event":"start"')) for i in range(args.processes)]
        if max(abs(t - start_ms) for t in starts) > 100:
            raise RuntimeError(f"misaligned driver windows: expected {start_ms}, observed {starts}")
        reducer = Path(__file__).with_name("keynote2_split_hist.cjs")
        hist = json.loads(subprocess.check_output([driver[0], reducer, tree, *results]))
        samples = sum(r["samples"] for r in snapshots)
        if args.idle_baseline:
            if samples != 0 or hist["samples"] != 0:
                raise RuntimeError(f"idle baseline expected 0 samples, observed {samples} / {hist['samples']}")
        elif hist["samples"] != samples or (args.rate is None and not samples):
            raise RuntimeError(f"histogram sample mismatch: {hist['samples']} != {samples}")
        cpu = sum(counters["driver_cpu_percent"])
        failures = [r["failures"] for r in snapshots]
        warmup_failures = [r.get("warmup_failures", {}) for r in snapshots]
        if args.account_oracle:
            for counts in failures + warmup_failures:
                # OutOfBytes aborts the transaction body. The separate read-back still
                # has to match every account. Unknown outcomes cannot qualify.
                if any(engine.name != k2.MATCHED or not label.startswith("HirselTransferOutOfBytes: ")
                       for label in counts):
                    raise RuntimeError(f"cannot reconcile transfers after {counts}")
        oracle = {"ack_checksum": ack_checksum(results)} if args.account_oracle else {}
        if args.sdk_inflight:
            oracle["sdk_inflight"] = [json.loads(path.with_suffix(".json.inflight.json").read_text())
                                      for path in results]
        driver_us_delta = sum(
            b - a for a, b in zip(counters["start"]["driver_us"], counters["end"]["driver_us"], strict=True)
        )
        out_row = {
            **hist, **counters, **oracle, "start_ms": start_ms, "driver_start_ms": starts, "load1": load,
            "server_pmu": pmu_counts(args.out / "perf.csv") if pmu else None,
            "placement": observed_placement,
            "transport": transport,
            "place_threads": place_threads,
            "tps": samples / args.seconds,
            "driver_cpu_us_per_call": (driver_us_delta / samples) if samples else None,
            "driver_cpu_total_percent": cpu,
            "acks_per_write": (samples / counters["writes"]) if (samples and counters["writes"] and args.arm != "null") else None,
            "failed": sum(r["failed"] for r in snapshots),
            "failures": failures,
            "warmup_failures": warmup_failures,
            "tail": sum(r["completed_total"] - r["samples"] for r in snapshots),
        }
        if is_r4:
            max_depth = 1 if args.inflight == "off" else int(args.inflight)
            r4_agg = r4.aggregate_r4_metrics(
                receipts, seconds=args.seconds, total_clients=args.clients, max_depth=max_depth,
                rate=args.rate, offered=offered, latency_paths=latency_paths,
            )
            out_row.update(
                diagnostic=True,
                diagnostic_label=r4.DIAGNOSTIC_LABEL,
                registration=registration,
                refill_mode=("idle" if args.idle_baseline else "scheduled" if args.rate is not None else args.refill_mode),
                op_seed=args.op_seed,
                arrival_seed=args.arrival_seed if args.rate is not None else None,
                rate=args.rate,
                rate_pct=args.rate_pct,
                sustainable_rate_ref=args.sustainable_rate,
                idle_baseline=args.idle_baseline,
                slot_occupancy=r4_agg["slot_occupancy"],
                drain=r4_agg["drain"],
                ws_stats=r4_agg["ws_stats"],
                profile_window={
                    "start_ms": start_ms,
                    "end_ms": start_ms + args.seconds * 1000,
                    "driver_start_ms": starts,
                    "place_pid": place_pid,
                    "driver_pids": [p.proc.pid for p in processes],
                },
            )
            if "scheduled" in r4_agg:
                out_row["scheduled"] = r4_agg["scheduled"]
            if getattr(args, "r4_transport_overlay", None) is not None:
                proc_counters = [
                    json.loads(path.with_suffix(".json.transport_counters.json").read_text())
                    for path in results
                ]
                proc_overlays = [
                    json.loads(path.with_suffix(".json.transport_overlay.json").read_text())
                    for path in results
                ]
                merged_counters = r4.aggregate_transport_counters(proc_counters)
                merged_overlay = r4.aggregate_transport_overlays(proc_overlays)
                (args.out / "transport_counters.json").write_text(
                    json.dumps(merged_counters, indent=2) + "\n"
                )
                (args.out / "transport_overlay.json").write_text(
                    json.dumps(merged_overlay, indent=2) + "\n"
                )
                out_row["transport_overlay"] = {
                    "enabled": True,
                    "identity": bool(getattr(args, "r4_overlay_identity", False)),
                    "counters_file": "transport_counters.json",
                    "overlay_file": "transport_overlay.json",
                    "summary": r4.transport_overlay_summary(merged_counters, merged_overlay),
                }
        return out_row
    finally:
        for p in processes:
            p.stop(grace=5)
        if profile and profile.poll() is None:
            # Give our short attach job time to finish and reap it before dropping the lease.
            profile.wait(timeout=args.prof_seconds + 30)
        if pmu and pmu.poll() is None:
            pmu.wait(timeout=args.seconds + 10)


def assert_drained():
    state = subprocess.run(["systemctl", "show", "-p", "ActiveState", "--value", "kiln-executor.service"],
                           check=True, capture_output=True, text=True).stdout.strip()
    if socket.gethostname().split(".")[0] not in {"bazelbox-02", "bazelbox-03"} or state != "inactive":
        raise RuntimeError(f"need drained bazelbox-02 or bazelbox-03; executor is {state}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("arm", choices=("fair", "send-once", "null", "backend", "backend-fifo", "spacetimedb"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="nvme0n1")
    ap.add_argument("--cpus", default="0-7,24-31")
    ap.add_argument("--k2-client-cpus", default="12-19,36-43")
    ap.add_argument("--memory-max", default="2G")
    ap.add_argument("--policy-mode", choices=policy_mod.VALID_MODES, default=None,
                    help="memory policy tier (qualification <= 2G, diagnostic <= 4G)")
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--warmup", type=int, default=30)
    ap.add_argument("--alpha", type=float, default=0)
    ap.add_argument("--inflight", type=parse_inflight, required=True)
    ap.add_argument("--clients", type=int, default=32)
    ap.add_argument("--processes", "--client-procs", dest="processes", type=int, default=1,
                    help="Node client processes sharing total --clients and total client memory budget (1, 2, or 4 for R4)")
    ap.add_argument("--r4-diagnostic", action="store_true",
                    help="label cell r4-diagnostic and enable per-process registration, stage, slot, and ws telemetry")
    ap.add_argument("--r4-transport-overlay", type=Path,
                    help="opt-in diagnostic twin: path to 4725d transport overlay module or directory")
    ap.add_argument("--r4-overlay-identity", action="store_true",
                    help="enable identity:true Call decoding on 4725d TransportCounters (requires --r4-transport-overlay)")
    ap.add_argument("--refill-mode", choices=("stock", "completion"), default="stock",
                    help="closed-loop slot refill mode (stock preserves upstream loop; completion uses symmetric completion-driven refill)")
    ap.add_argument("--rate", type=float, help="R4 scheduled-arrival offered rate (arrivals/s)")
    ap.add_argument("--sustainable-rate", type=float, help="reference sustainable rate for --rate-pct")
    ap.add_argument("--rate-pct", type=float, help="offered rate as percentage of --sustainable-rate (e.g. 50, 80, 95)")
    ap.add_argument("--schedule", type=Path, help="pregenerated target/latency schedule binary to replay with --rate")
    ap.add_argument("--arrival-seed", type=int, default=k2.ARRIVAL_SEED, help="PRNG seed for scheduled arrivals")
    ap.add_argument("--op-seed", type=int, default=r4.DEFAULT_OP_SEED, help="PRNG seed for deterministic Zipf op streams")
    ap.add_argument("--idle-baseline", action="store_true", help="R4 idle-connected baseline with 0 transfers")
    ap.add_argument("--strict-limits", action="store_true", help="apply the 2 GiB data limit and disable swap")
    ap.add_argument("--account-oracle", action="store_true", help="compare per-account balances to successful transfers")
    ap.add_argument("--stdb-bin", type=lambda p: Path(p).resolve(), help="directory with the native release binaries")
    ap.add_argument("--pmu", action="store_true", help="count server cycles and instructions on bb03 P-cores")
    ap.add_argument("--deadline-monotonic", type=float, default=os.getenv("KEYNOTE2_DRAIN_DEADLINE"),
                    help="end of the cell budget, defaults to the drain script’s deadline")
    ap.add_argument("--prof", nargs="+", help="hirsel prof command and arguments")
    ap.add_argument("--debug", type=Path)
    ap.add_argument("--sdk-fixture", type=Path, help="capture an untimed null_transfer reply for the SDK microbenchmark")
    ap.add_argument("--prof-seconds", type=int, default=20)
    ap.add_argument("--sdk-inflight", action="store_true",
                    help="count SDK sends awaiting settlement (fair and send-once only)")
    args = ap.parse_args()
    if args.rate_pct is not None:
        if args.sustainable_rate is None or args.sustainable_rate <= 0:
            ap.error("--rate-pct requires a positive --sustainable-rate")
        if args.rate is not None or args.idle_baseline:
            ap.error("--rate-pct cannot be combined with --rate or --idle-baseline")
        if args.rate_pct <= 0:
            ap.error("--rate-pct must be positive")
        args.rate = max(1, round(args.sustainable_rate * args.rate_pct / 100.0))
    if args.rate is not None:
        if args.rate <= 0:
            ap.error("--rate must be positive")
        if float(args.rate).is_integer():
            args.rate = int(args.rate)
        if args.idle_baseline:
            ap.error("--rate cannot be combined with --idle-baseline")
        if args.refill_mode != "stock":
            ap.error("--rate uses scheduled-arrival mode; do not combine with --refill-mode completion")
    if args.schedule is not None and args.rate is None:
        ap.error("--schedule requires --rate (or --rate-pct with --sustainable-rate)")
    if args.idle_baseline and args.refill_mode != "stock":
        ap.error("--idle-baseline cannot be combined with --refill-mode completion")

    if args.r4_overlay_identity and args.r4_transport_overlay is None:
        ap.error("--r4-overlay-identity requires --r4-transport-overlay")
    if args.r4_transport_overlay is not None:
        if args.arm == "spacetimedb":
            ap.error("--r4-transport-overlay is only supported for Hirsel arms")
        if not args.r4_transport_overlay.exists():
            ap.error(f"--r4-transport-overlay path does not exist: {args.r4_transport_overlay}")

    shipping = args.arm in ("fair", "send-once", "spacetimedb")
    backend = args.arm in ("backend", "backend-fifo")
    if (args.refill_mode != "stock" or args.rate is not None or args.idle_baseline
            or args.r4_transport_overlay is not None
            or (shipping and (args.processes != 1 or args.clients != 32 or args.inflight not in ("off", "40")))):
        args.r4_diagnostic = True

    if args.deadline_monotonic is None:
        ap.error("run under keynote2_drain.sh or supply the lease deadline")
    if time.monotonic() + args.seconds + args.warmup + 50 >= args.deadline_monotonic:
        ap.error("insufficient lease time left for this cell")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if not (0 < args.processes <= args.clients and not args.clients % args.processes):
        ap.error("clients must divide evenly into the driver processes")
    if args.r4_diagnostic and shipping and args.processes not in r4.VALID_R4_CLIENT_PROCS:
        ap.error(f"R4 client split requires --client-procs in {r4.VALID_R4_CLIENT_PROCS}")
    if not backend and not args.r4_diagnostic and (args.processes != 1 or args.clients != 32 or args.inflight not in ("off", "40")):
        ap.error("the official one-Node fair, send-once, null and spacetimedb arms use 1 process, 32 workers and inflight off|40")
    if args.prof and (args.arm in ("null", "spacetimedb") or not args.debug or args.seconds <= args.prof_seconds + 5):
        ap.error("prof needs a transfer Place, a debug object, and room in the measured window")
    if bool(args.stdb_bin) != (args.arm == "spacetimedb"):
        ap.error("the native SpacetimeDB arm needs --stdb-bin")
    if args.account_oracle and args.arm == "null":
        ap.error("the null arm does not transfer funds")
    if args.strict_limits:
        if args.memory_max != "2G":
            ap.error("strict limits require the 2G server/client envelope")
        r4.split_client_memory(args.memory_max, args.processes)
    if args.sdk_inflight and args.arm not in ("fair", "send-once"):
        ap.error("--sdk-inflight counts Hirsel SDK sends")
    if args.sdk_fixture and args.arm != "null":
        ap.error("the microbenchmark fixture comes from the null arm")
    is_diagnostic_cell = bool(args.r4_diagnostic or args.prof)
    if args.policy_mode == policy_mod.QUALIFICATION and is_diagnostic_cell:
        ap.error("diagnostic or profiling flags are prohibited under qualification policy")
    effective_mode = args.policy_mode or (
        policy_mod.DIAGNOSTIC if is_diagnostic_cell else policy_mod.QUALIFICATION
    )
    try:
        if args.prof:
            policy_mod.validate_prof_argv(args.prof)
        args.policy = policy_mod.resolve_cell_policy(
            mode=effective_mode,
            memory_max=args.memory_max,
            strict_limits=args.strict_limits,
            multi_process=True,
        )
        args.policy.validate_client_split(
            args.memory_max, args.processes, strict_limits=args.strict_limits
        )
        policy_mod.validate_current_process_policy(args.policy)
    except policy_mod.PolicyViolation as err:
        ap.error(f"policy refused: {err}")
    assert_drained()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    args.k2_cell_timeout = 60
    args.out.joinpath("command.json").write_text(json.dumps(sys.argv) + "\n")
    engine = (NativeSpacetime("spacetimedb", args, args.out, args.out) if args.arm == "spacetimedb"
              else k2.Engine(k2.MATCHED, args, args.out, args.out))
    try:
        if args.arm in ("fair", "send-once"):
            check = Path(__file__).with_name("keynote2_recovery.mjs")
            once = json.loads(subprocess.check_output(["node", check, k2.SDK], text=True))["transfer_unrecovered"]
            if once != (args.arm == "send-once"):
                raise RuntimeError(f"{args.arm} arm needs transfer_unrecovered={not once}; check STORE_BENCH_BUILD")
        engine.start()
        if args.arm == "spacetimedb":
            row_stdb = {"stdb_provenance": engine.provenance, "stdb_attestation": engine.attestation}
        if args.sdk_fixture:
            capture = Path(__file__).with_name("keynote2_sdk_ceiling.mjs")
            subprocess.run(["taskset", "-c", args.k2_client_cpus, "node", capture, k2.SDK,
                            args.sdk_fixture, engine.client_env["HIRSEL_URL"]], check=True, timeout=30)
        if args.arm != "null":
            k2.seed(engine, args)
        if args.arm == "spacetimedb":
            # The seed connections already show the negotiated transport; refuse before timing.
            stdb.admit_transport(stdb.ws_audits([args.out / "client-seed.log"]))
            row_stdb["stdb_commitlog_bytes_seeded"] = stdb.commitlog_bytes(engine.work / "stdb")
        row = run_drivers(args, engine, args.deadline_monotonic)
        if args.arm == "spacetimedb":
            row.update(row_stdb)
        if args.arm != "null":
            balances = totals(engine, args)
            problem = k2.oracle(balances)
            changed = int(balances["changed"]) if not problem else 0
            if args.idle_baseline:
                if problem or changed != 0:
                    raise RuntimeError(f"idle baseline balance oracle: {problem or f'expected 0 changed, found {changed}'}")
            elif problem or not changed:
                raise RuntimeError(f"balance oracle: {problem or 'no changed accounts'}")
            row["balances"] = balances
            if args.account_oracle and balances["checksum"] != row["ack_checksum"]:
                raise RuntimeError(f"account checksum mismatch: {balances['checksum']} != {row['ack_checksum']}")
            if args.arm == "spacetimedb":
                row["stdb_commitlog_bytes"] = stdb.commitlog_bytes(engine.work / "stdb")
                if not args.idle_baseline and row["stdb_commitlog_bytes"] <= row["stdb_commitlog_bytes_seeded"]:
                    raise stdb.Refused("the commitlog did not grow during the measured cells")
            row["reopen"] = k2.reopen_readback(engine, args, balances, expect_changed=not args.idle_baseline)
        assert_drained()
        if args.arm in ("fair", "send-once"):
            row.update(transfer_unrecovered=args.arm == "send-once",
                       client_storage=engine.client_env["HIRSEL_STORAGE"])
        row.update(arm=args.arm, alpha=args.alpha, inflight=args.inflight, processes=args.processes,
                   clients=args.clients, seconds=args.seconds, warmup=args.warmup,
                   place_cpus=args.cpus, driver_cpus=args.k2_client_cpus, device=args.device,
                   profile=bool(args.prof), sdk_inflight_counted=args.sdk_inflight,
                   memory_policy=args.policy.to_dict())
        args.out.joinpath("cell.json").write_text(json.dumps(row, indent=2) + "\n")
        print(json.dumps(row), flush=True)
    finally:
        engine.stop()


if __name__ == "__main__":
    main()
