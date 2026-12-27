#!/usr/bin/env python3
"""Run one drained keynote2 native Rust SDK cell: Hirsel recovered or send-once, or stock SpacetimeDB."""

import hashlib
import json
import lzma
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import keynote2_native_smoke as smoke
import keynote2_policy as policy_mod
import keynote2_run as k2
import keynote2_split as split
import keynote2_stdb as stdb
from keynote2_diag import deltas, threads


def run_client(cmd, cpus, log_path, timeout=240):
    pinned = ["taskset", "-c", cpus, *[str(a) for a in cmd]]
    done = subprocess.run(pinned, capture_output=True, text=True, timeout=timeout)
    log_path.write_text(done.stdout + done.stderr)
    if done.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} failed ({done.returncode}); see {log_path}")
    return done.stdout


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compress_deltas(result_path):
    deltas_path = result_path.with_suffix(".json.deltas")
    if not deltas_path.exists():
        return None
    xz_path = result_path.with_suffix(".json.deltas.xz")
    with deltas_path.open("rb") as src, lzma.open(xz_path, "wb", preset=6) as dst:
        shutil.copyfileobj(src, dst)
    deltas_path.unlink()
    return xz_path.name


def peak_memory(server):
    """The server's high-water marks, read just before SIGKILL."""
    status = Path(f"/proc/{server.proc.pid}/status").read_text()
    return {"rss_kib": int(next(line.split()[1] for line in status.splitlines() if line.startswith("VmHWM:"))),
            "cgroup_bytes": int((server.cgroup / "memory.peak").read_text())}


def wait_idle(args):
    """Wait out earlier load before anything starts.

    Warmup itself loads the host. Waiting for load after it idles the warmed sessions for a
    time that differs per arm, and past the Runner's 30 s idle reclaim it drops them.
    """
    split.wait_for(lambda: os.getloadavg()[0] < 1, args.deadline_monotonic - args.seconds - args.warmup - 50,
                   "load1 stayed above start limit")
    return os.getloadavg()[0]


def check_hirsel_wire(arm, receipt):
    wire = receipt["wire"]
    expected = "NumberedStart" if arm == "recovered" else "OnceStart"
    others = {k: v for k, v in wire["starts"].items() if k != expected}
    if wire["starts"].get(expected, 0) <= 0 or others:
        raise RuntimeError(f"{arm} wire starts invalid: {wire['starts']}")
    if wire.get("failures_not_retained", 0) != 0:
        raise RuntimeError(f"{arm} had unretained failures: {wire}")
    if arm == "send-once" and wire["starts"].get(expected, 0) != wire["submitted"]:
        raise RuntimeError(f"send-once start count mismatch: {wire['starts']} vs {wire['submitted']}")


def run_hirsel_cell(args):
    store = args.store
    if store.exists():
        shutil.rmtree(store)
    store.mkdir(parents=True)
    policy = getattr(args, "policy", None) or policy_mod.resolve_cell_policy(
        mode=policy_mod.QUALIFICATION, memory_max=args.memory_max, strict_limits=args.strict_limits
    )
    place_argv = [args.place, f"--hirsel-n-place={k2.N_PLACE}", "--listen", "127.0.0.1:4110"]
    server = k2.Proc("hirsel", place_argv, dict(os.environ), args.cpus,
                     args.memory_max, args.out, strict_limits=args.strict_limits, policy=policy)
    driver_proc = None
    pmu = None
    try:
        k2.wait_tcp(4110, alive=server.alive)
        seeded = smoke.last_json(
            run_client([args.driver, "seed", "--arm", args.arm, "--url", "ws://127.0.0.1:4110/hirsel"],
                       args.k2_client_cpus, args.out / "client-seed.log"),
            "seeded",
        )["totals"]
        if k2.oracle(seeded) is not None or seeded["changed"] != "0":
            raise RuntimeError(f"seed oracle failed: {seeded}")

        gate = args.out / "start-ms"
        result_path = args.out / "driver-0.json"
        driver_argv = [
            args.driver, "run", "--arm", args.arm, "--url", "ws://127.0.0.1:4110/hirsel",
            "--clients", str(args.clients), "--depth", args.inflight,
            "--seconds", str(args.seconds), "--warmup", str(args.warmup),
            "--gate", str(gate), "--out", str(result_path),
            *(["--oracle"] if args.account_oracle else []),
        ]
        driver_proc = k2.Proc("driver-0", driver_argv, dict(os.environ), args.k2_client_cpus,
                              args.memory_max, args.out,
                              strict_limits=args.strict_limits, policy=policy)

        def ready():
            if not driver_proc.alive():
                raise RuntimeError(f"driver-0 exited before start; see {args.out}")
            if not server.alive():
                raise RuntimeError(f"Place exited before start; see {args.out}")
            return result_path.with_suffix(".json.ready").exists()

        start_deadline = args.deadline_monotonic - args.seconds - 45
        split.wait_for(ready, start_deadline, "driver did not finish setup and warmup")
        observed_placement = {}
        if args.strict_limits:
            observed_placement = {
                "server": split.placement(server, args.cpus),
                "drivers": [split.placement(driver_proc, args.k2_client_cpus)],
            }
        split.assert_drained()

        start_ms = int(time.time() * 1000) + 1500
        if args.pmu:
            pmu = split.start_pmu(args, type("E", (), {"durable": server})(), start_ms)
        pending = gate.with_suffix(".tmp")
        pending.write_text(str(start_ms))
        pending.rename(gate)
        start_threads = threads(server.proc.pid)
        counters = split.measure(start_ms, args.seconds, args.device,
                                         server.cgroup, [(driver_proc.cgroup, driver_proc.proc.pid)])
        place_threads = deltas(start_threads, threads(server.proc.pid))
        if driver_proc.proc.wait(timeout=max(1, args.deadline_monotonic - time.monotonic())):
            raise RuntimeError(f"driver-0 failed; see {args.out / 'driver-0.log'}")
        if pmu and pmu.wait(timeout=10):
            raise RuntimeError(f"perf stat failed; see {args.out / 'perf.csv'}")

        warmed_ms = int(result_path.with_suffix(".json.ready").stat().st_mtime * 1000)
        receipt = json.loads(result_path.read_text())
        check_hirsel_wire(args.arm, receipt)
        snap = receipt["result"]
        samples = snap["samples"]
        if not samples:
            raise RuntimeError("zero measured samples")
        if args.account_oracle and (snap["failures"] or snap.get("warmup_failures")):
            raise RuntimeError(f"cannot reconcile transfers after failures: {snap['failures']} {snap.get('warmup_failures')}")

        ack_hex = split.ack_checksum([result_path]) if args.account_oracle else None
        balances = smoke.last_json(
            run_client([args.driver, "verify", "--arm", args.arm, "--url", "ws://127.0.0.1:4110/hirsel"],
                       args.k2_client_cpus, args.out / "client-verify.log"),
            "verified",
        )["totals"]
        problem = k2.oracle(balances)
        if problem or not int(balances["changed"]):
            raise RuntimeError(f"balance oracle: {problem or 'no changed accounts'}")
        if args.account_oracle and balances["checksum"] != ack_hex:
            raise RuntimeError(f"account checksum mismatch: {balances['checksum']} != {ack_hex}")

        peak = peak_memory(server)
        k2.sigkill(server, args.place.resolve(strict=True))
        server = k2.Proc("hirsel-reopen", place_argv, dict(os.environ), args.cpus,
                         args.memory_max, args.out, strict_limits=args.strict_limits, policy=policy)
        k2.wait_tcp(4110, alive=server.alive)
        reopened = smoke.last_json(
            run_client([args.driver, "verify", "--arm", args.arm, "--url", "ws://127.0.0.1:4110/hirsel"],
                       args.k2_client_cpus, args.out / "client-reopen.log"),
            "verified",
        )["totals"]
        if reopened != balances:
            raise RuntimeError(f"SIGKILL reopen mismatch: expected {balances}, found {reopened}")

        deltas_xz = compress_deltas(result_path)
        split.assert_drained()
        return {
            "sdk_mode": "native-rust",
            "arm": args.arm,
            "transfer_unrecovered": args.arm == "send-once",
            "samples": samples,
            "tps": samples / args.seconds,
            "p50_ms": snap["p50_ms"],
            "p95_ms": snap["p95_ms"],
            "p99_ms": snap["p99_ms"],
            "p999_ms": snap["p999_ms"],
            "max_ms": snap["max_ms"],
            "mean_ms": snap["mean_ms"],
            "completed_total": snap["completed_total"],
            "tail": snap["completed_total"] - samples,
            "failed": snap["failed"],
            "failures": [snap["failures"]],
            "warmup_failures": [snap.get("warmup_failures", {})],
            "wire": receipt["wire"],
            "balances": balances,
            "ack_checksum": ack_hex,
            "deltas_xz": deltas_xz,
            "reopen": {"ok": True, "exit_signal": "SIGKILL", "totals": reopened},
            "server_pmu": split.pmu_counts(args.out / "perf.csv") if pmu else None,
            "placement": observed_placement,
            "place_threads": place_threads,
            "start_ms": start_ms,
            "warm_to_gate_ms": start_ms - warmed_ms,
            "server_memory_peak": peak,
            **counters,
            "driver_cpu_us_per_call": (counters["end"]["driver_us"][0] - counters["start"]["driver_us"][0]) / samples,
            "driver_cpu_total_percent": sum(counters["driver_cpu_percent"]),
            "acks_per_write": samples / counters["writes"] if counters["writes"] else None,
        }
    finally:
        if driver_proc:
            driver_proc.stop(grace=5)
        if pmu and pmu.poll() is None:
            pmu.wait(timeout=args.seconds + 10)
        server.stop(grace=5)


def run_stdb_cell(args):
    policy = args.policy
    pin = k2.manifest_pin()["rust_module"]
    provenance = stdb.admit_inputs(pin, bindings=stdb.STDB / "bindings-rust", lang="rust")
    data = args.out / "stdb"
    data.mkdir()
    private, public = args.out / "jwt-private.pem", args.out / "jwt-public.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt",
                    "ec_paramgen_curve:P-256", "-out", private], check=True, timeout=15)
    subprocess.run(["openssl", "pkey", "-in", private, "-pubout", "-out", public], check=True, timeout=15)
    env = {**os.environ, "HOME": str(args.out)}
    argv = [args.stdb_bin / "spacetimedb-standalone", "start", "--listen-addr", "127.0.0.1:3300",
            "--data-dir", data, "--non-interactive",
            "--jwt-priv-key-path", private, "--jwt-pub-key-path", public]
    stdb.refuse_memory(argv)
    server = k2.Proc("stdb", argv, env, args.cpus, args.memory_max, args.out,
                     strict_limits=args.strict_limits, policy=policy)
    driver_proc = None
    pmu = None
    observer = None
    try:
        k2.wait_tcp(3300, alive=server.alive)
        with (args.out / "stdb-publish.log").open("w") as log:
            subprocess.run([args.stdb_bin / "spacetimedb-cli", "publish", "--server", "http://127.0.0.1:3300",
                            "--bin-path", stdb.ARTIFACT, "-y", stdb.DATABASE],
                           env=env, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=60)
        cmdline = Path(f"/proc/{server.proc.pid}/cmdline").read_bytes().decode().split("\0")
        attestation = stdb.admit_server(stdb.wait_facts("http://127.0.0.1:3300", server.alive),
                                        cmdline, data, provenance)

        seeded = smoke.last_json(
            run_client([args.driver, "seed", "--url", "ws://127.0.0.1:3300", "--confirmed", "true",
                        "--io-threads", str(args.io_threads)],
                       args.k2_client_cpus, args.out / "client-seed.log"),
            "seeded",
        )["totals"]
        if k2.oracle(seeded) is not None or seeded["changed"] != "0":
            raise RuntimeError(f"seed oracle failed: {seeded}")
        commitlog_seeded = stdb.commitlog_bytes(data)

        gate = args.out / "start-ms"
        result_path = args.out / "driver-0.json"
        driver_argv = [
            args.driver, "run", "--url", "ws://127.0.0.1:3300", "--confirmed", "true",
            "--io-threads", str(args.io_threads),
            "--clients", str(args.clients), "--depth", args.inflight,
            "--seconds", str(args.seconds), "--warmup", str(args.warmup),
            "--gate", str(gate), "--out", str(result_path),
            *(["--oracle"] if args.account_oracle else []),
        ]
        observer = stdb.HandshakeObserver(3300)
        driver_proc = k2.Proc("driver-0", driver_argv, dict(os.environ), args.k2_client_cpus,
                              args.memory_max, args.out,
                              strict_limits=args.strict_limits, policy=policy)

        def ready():
            if not driver_proc.alive():
                raise RuntimeError(f"driver-0 exited before start; see {args.out}")
            if not server.alive():
                raise RuntimeError(f"spacetimedb exited before start; see {args.out}")
            return result_path.with_suffix(".json.ready").exists()

        start_deadline = args.deadline_monotonic - args.seconds - 45
        split.wait_for(ready, start_deadline, "driver did not finish setup and warmup")
        transport = stdb.admit_measured_transport(
            observer.finish(), clients=args.clients,
            driver_ports=stdb.connected_ports(driver_proc.proc.pid, 3300, server=False),
            server_ports=stdb.connected_ports(server.proc.pid, 3300, server=True),
        )
        (args.out / "measured-transport.json").write_text(json.dumps(transport, indent=2) + "\n")
        observed_placement = {}
        if args.strict_limits:
            observed_placement = {
                "server": split.placement(server, args.cpus),
                "drivers": [split.placement(driver_proc, args.k2_client_cpus)],
            }
        split.assert_drained()

        start_ms = int(time.time() * 1000) + 1500
        if args.pmu:
            pmu = split.start_pmu(args, type("E", (), {"durable": server})(), start_ms)
        pending = gate.with_suffix(".tmp")
        pending.write_text(str(start_ms))
        pending.rename(gate)
        start_threads = threads(server.proc.pid)
        counters = split.measure(start_ms, args.seconds, args.device,
                                         server.cgroup, [(driver_proc.cgroup, driver_proc.proc.pid)])
        place_threads = deltas(start_threads, threads(server.proc.pid))
        if driver_proc.proc.wait(timeout=max(1, args.deadline_monotonic - time.monotonic())):
            raise RuntimeError(f"driver-0 failed; see {args.out / 'driver-0.log'}")
        if pmu and pmu.wait(timeout=10):
            raise RuntimeError(f"perf stat failed; see {args.out / 'perf.csv'}")

        warmed_ms = int(result_path.with_suffix(".json.ready").stat().st_mtime * 1000)
        receipt = json.loads(result_path.read_text())
        if receipt.get("requested_confirmed_reads") is not True:
            raise stdb.Refused("the driver receipt does not request confirmed reads")
        expected_program_hash = "0x" + bytes.fromhex(pin["artifact"]["keccak256"])[::-1].hex()
        if attestation.get("host_type") != "Wasm" or attestation.get("program_hash") != expected_program_hash:
            raise stdb.Refused(f"native SpacetimeDB server attestation failed: {attestation}")
        snap = receipt["result"]
        samples = snap["samples"]
        if not samples:
            raise RuntimeError("zero measured samples")
        if args.account_oracle and (snap["failures"] or snap.get("warmup_failures")):
            raise RuntimeError(f"cannot reconcile transfers after failures: {snap['failures']} {snap.get('warmup_failures')}")

        ack_hex = split.ack_checksum([result_path]) if args.account_oracle else None
        balances = smoke.last_json(
            run_client([args.driver, "verify", "--url", "ws://127.0.0.1:3300", "--confirmed", "true",
                        "--io-threads", str(args.io_threads)],
                       args.k2_client_cpus, args.out / "client-verify.log"),
            "verified",
        )["totals"]
        problem = k2.oracle(balances)
        if problem or not int(balances["changed"]):
            raise RuntimeError(f"balance oracle: {problem or 'no changed accounts'}")
        if args.account_oracle and balances["checksum"] != ack_hex:
            raise RuntimeError(f"account checksum mismatch: {balances['checksum']} != {ack_hex}")
        commitlog_after = stdb.commitlog_bytes(data)
        if commitlog_after <= commitlog_seeded:
            raise stdb.Refused("the commitlog did not grow during the measured cell")

        peak = peak_memory(server)
        k2.sigkill(server, (args.stdb_bin / "spacetimedb-standalone").resolve(strict=True))
        server = k2.Proc("stdb-reopen", argv, env, args.cpus, args.memory_max, args.out,
                         strict_limits=args.strict_limits, policy=policy)
        k2.wait_tcp(3300, alive=server.alive)
        reopen_cmdline = Path(f"/proc/{server.proc.pid}/cmdline").read_bytes().decode().split("\0")
        reopen_attestation = stdb.admit_server(stdb.wait_facts("http://127.0.0.1:3300", server.alive),
                                               reopen_cmdline, data, provenance)
        reopened = smoke.last_json(
            run_client([args.driver, "verify", "--url", "ws://127.0.0.1:3300", "--confirmed", "true",
                        "--io-threads", str(args.io_threads)],
                       args.k2_client_cpus, args.out / "client-reopen.log"),
            "verified",
        )["totals"]
        if reopened != balances:
            raise RuntimeError(f"SIGKILL reopen mismatch: expected {balances}, found {reopened}")

        deltas_xz = compress_deltas(result_path)
        split.assert_drained()
        return {
            "sdk_mode": "native-rust",
            "arm": "spacetimedb",
            "stdb_confirmed_reads": transport["confirmed_reads"],
            "io_threads": args.io_threads,
            "samples": samples,
            "tps": samples / args.seconds,
            "p50_ms": snap["p50_ms"],
            "p95_ms": snap["p95_ms"],
            "p99_ms": snap["p99_ms"],
            "p999_ms": snap["p999_ms"],
            "max_ms": snap["max_ms"],
            "mean_ms": snap["mean_ms"],
            "completed_total": snap["completed_total"],
            "tail": snap["completed_total"] - samples,
            "failed": snap["failed"],
            "failures": [snap["failures"]],
            "warmup_failures": [snap.get("warmup_failures", {})],
            "measured_transport": transport,
            "stdb_provenance": provenance,
            "stdb_attestation": attestation,
            "stdb_commitlog_bytes_seeded": commitlog_seeded,
            "stdb_commitlog_bytes": commitlog_after,
            "balances": balances,
            "ack_checksum": ack_hex,
            "deltas_xz": deltas_xz,
            "reopen": {"ok": True, "exit_signal": "SIGKILL", "totals": reopened, "attestation": reopen_attestation},
            "server_pmu": split.pmu_counts(args.out / "perf.csv") if pmu else None,
            "placement": observed_placement,
            "place_threads": place_threads,
            "start_ms": start_ms,
            "warm_to_gate_ms": start_ms - warmed_ms,
            "server_memory_peak": peak,
            **counters,
            "driver_cpu_us_per_call": (counters["end"]["driver_us"][0] - counters["start"]["driver_us"][0]) / samples,
            "driver_cpu_total_percent": sum(counters["driver_cpu_percent"]),
            "acks_per_write": samples / counters["writes"] if counters["writes"] else None,
        }
    finally:
        if observer:
            observer.close()
        if driver_proc:
            driver_proc.stop(grace=5)
        if pmu and pmu.poll() is None:
            pmu.wait(timeout=args.seconds + 10)
        server.stop(grace=5)


def main(argv=None):
    ap = policy_mod.build_native_run_parser(
        add_help=True,
        description=__doc__,
    )
    args = ap.parse_args(argv)
    if args.deadline_monotonic is None:
        raw_deadline = os.getenv("KEYNOTE2_DRAIN_DEADLINE")
        if raw_deadline is not None:
            try:
                args.deadline_monotonic = float(raw_deadline)
            except ValueError:
                ap.error(f"invalid KEYNOTE2_DRAIN_DEADLINE: {raw_deadline!r}")

    try:
        effective_mode = policy_mod.validate_native_run_args(args)
        args.policy = policy_mod.resolve_cell_policy(
            mode=effective_mode,
            memory_max=args.memory_max,
            strict_limits=args.strict_limits,
            multi_process=True,
        )
        policy_mod.validate_current_process_policy(args.policy)
    except policy_mod.PolicyViolation as err:
        ap.error(f"policy refused: {err}")

    if args.deadline_monotonic is None:
        ap.error("run under keynote2_bb03_lease.py or supply --deadline-monotonic")
    if time.monotonic() + args.seconds + args.warmup + 50 >= args.deadline_monotonic:
        ap.error("insufficient lease time left for this cell")

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    split.assert_drained()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    cmd_argv = [sys.argv[0], *argv] if argv is not None else sys.argv
    args.out.joinpath("command.json").write_text(json.dumps(cmd_argv) + "\n")

    load1 = wait_idle(args)
    row = run_stdb_cell(args) if args.arm == "spacetimedb" else run_hirsel_cell(args)
    row.update(load1=load1, accounts=k2.ACCOUNTS, driver_sha256=sha256(args.driver),
               place_sha256=None if args.arm == "spacetimedb" else sha256(args.place),
               alpha=args.alpha, inflight=args.inflight, clients=args.clients,
               seconds=args.seconds, warmup=args.warmup,
               place_cpus=args.cpus, driver_cpus=args.k2_client_cpus, device=args.device,
               memory_policy=args.policy.to_dict())
    args.out.joinpath("cell.json").write_text(json.dumps(row, indent=2) + "\n")
    print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
