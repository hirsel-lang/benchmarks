"""Unit and local cgroup v2 integration tests for keynote2 lease and cell memory policy."""

import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import keynote2_bb03_lease as lease
import keynote2_policy as policy_mod
import keynote2_run as k2


TOOLS = Path(__file__).resolve().parent


def _has_user_systemd_cgroup_v2():
    if not (Path("/sys/fs/cgroup/cgroup.controllers").exists() and os.path.exists("/usr/bin/systemd-run")):
        return False
    probe = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=32M",
         "-p", "MemorySwapMax=0", "--", sys.executable, "-c", "print('ok')"],
        capture_output=True, text=True, timeout=15,
    )
    return probe.returncode == 0 and probe.stdout.strip() == "ok"


HAS_USER_SYSTEMD = _has_user_systemd_cgroup_v2()

# The M9 Flight cell as Verification runs it (runtime 9856 handoff-verification.md).
FLIGHT_CELL = ["python3", "keynote2_diag.py", "perf", "--sampler", "prof-run",
               "--prof-cmd", "/k/hirsel prof", "--arm", "/arm", "--hl", "/hl",
               "--prof-runtime", "/rt/prof.a", "--data", "/cell/data", "--out", "/cell/out",
               "--memory-max", "2G", "--inflight", "40"]


def _fixture_entrypoint(path, body, *, allowed_profiles=(policy_mod.QUALIFICATION, policy_mod.DIAGNOSTIC),
                        multi_process=False):
    path.write_text(body)
    resolved = path.resolve()
    ep = policy_mod.EntryPoint(path.name, allowed_profiles, multi_process=multi_process)
    return {**policy_mod.APPROVED_ENTRYPOINTS, resolved: ep}


class FakeExecutorHost:
    """In-memory stand-in for bazelbox-03 scheduler and kiln-executor.service hooks."""

    def __init__(self, *, fail_before_stop=False, on_restore_start=None):
        self.worker_id = "kiln-bazelbox-03-aaa111"
        self.fresh_worker_id = "kiln-bazelbox-03-bbb222"
        self.draining = False
        self.stopped = False
        self.restored = False
        self.fail_before_stop = fail_before_stop
        self.on_restore_start = on_restore_start
        self.events = []

    def peers(self):
        return [
            {"id": f"kiln-{host}-0001", "running_actions": 0, "is_draining": False, "is_paused": False}
            for host in lease.PEERS
        ]

    def online(self, old=None, fresh=False):
        if self.stopped and not self.restored:
            return None
        wid = self.fresh_worker_id if (fresh or self.restored) else self.worker_id
        if fresh and wid == old:
            return None
        if self.draining:
            return None
        return (
            {"id": wid, "running_actions": 0, "is_draining": False, "is_paused": False},
            self.peers(),
        )

    def admin(self, route, *options):
        self.events.append(("admin", route, options))
        if route.endswith("/1"):
            self.draining = True
            return ""
        if route.endswith("/0"):
            self.draining = False
            self.events.append(("undrained", route))
            return ""
        if route == "/workers":
            if self.fail_before_stop and self.draining:
                raise RuntimeError("simulated mid-drain failure")
            workers = [
                {"id": self.worker_id, "running_actions": 0, "is_draining": self.draining, "is_paused": False},
                *self.peers(),
            ]
            return json.dumps(workers)
        raise AssertionError(f"unexpected admin route: {route}")

    def unit(self, prop):
        if prop == "ActiveState":
            return "inactive" if (self.stopped and not self.restored) else "active"
        if prop == "Result":
            return "success"
        return ""

    def command(self, *args, timeout=15):
        str_args = [str(a) for a in args]
        self.events.append(("command", str_args))
        if str_args[:4] == ["sudo", "-n", "systemctl", "stop"]:
            self.stopped = True
            return ""
        if str_args[:5] == ["sudo", "-n", "systemctl", "start", "--no-block"]:
            if self.on_restore_start is not None:
                self.on_restore_start()
            self.draining = False
            self.restored = True
            return ""
        if str_args[:3] == ["sudo", "-n", "journalctl"]:
            return "Stopped kiln-executor.service cleanly."
        if str_args[:3] == ["ps", "-o", "comm="]:
            return subprocess.check_output(str_args, text=True, timeout=timeout).strip()
        raise AssertionError(f"unexpected command: {str_args}")

    def patches(self, lock_path):
        return (
            patch.object(lease, "LOCK", lock_path),
            patch.object(lease.socket, "gethostname", return_value=lease.HOST),
            patch.object(lease, "online", side_effect=self.online),
            patch.object(lease, "admin", side_effect=self.admin),
            patch.object(lease, "unit", side_effect=self.unit),
            patch.object(lease, "command", side_effect=self.command),
            patch.object(lease.os, "getloadavg", return_value=(0.1, 0.1, 0.1)),
        )


class PostDrainStoreQuietTests(unittest.TestCase):
    """The pre-cell Store quiet (runtime 9856 drain-plan.md, moved by Verification for 6222g) is
    taken inside the lease, after the drain and executor stop, immediately before the cell."""

    def lease_with_disk(self, disk, options=("--store-quiet", "nvme0n1:50:300"),
                        refusal="store quiet before cell.*cell refused", phase="store_quiet_before_cell"):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            ran = root / "cell-ran"
            fixture = root / "cell.py"
            registry = _fixture_entrypoint(fixture, f"open({str(ran)!r}, 'w').close()\n")
            host = FakeExecutorHost()
            reads = []

            def read_stat(device):
                self.assertEqual(device, "nvme0n1")
                reads.append(host.stopped)
                return disk(len(reads))

            out = io.StringIO()
            with patch("sys.stdout", new=out), contextlib.ExitStack() as stack:
                for p in host.patches(lock_path):
                    stack.enter_context(p)
                stack.enter_context(patch.object(lease, "read_stat", side_effect=read_stat))
                stack.enter_context(patch.object(lease.os, "sync"))
                stack.enter_context(patch.object(lease, "setup_parent_slice"))
                stack.enter_context(patch.object(lease, "cleanup_unit"))
                with self.assertRaisesRegex(RuntimeError, refusal):
                    lease.main(["--profile", "diagnostic", "--memory-max", "64M",
                                *options, "--", sys.executable, str(fixture)],
                               entrypoints=registry)
            self.assertFalse(ran.exists())
            self.assertTrue(reads and all(reads), "quiet must be read only after the executor stopped")
            self.assertTrue(host.restored)
            _assert_lock_unlocked(self, lock_path)
            phases = [json.loads(line) for line in out.getvalue().splitlines()]
            window = [r for r in phases if r["phase"] == phase]
            self.assertEqual(len(window), 1)
            self.assertNotIn("cell", [r["phase"] for r in phases])
            return window[0]

    def test_a_writer_during_the_post_drain_window_refuses_the_cell(self):
        # A synthetic writer completes one nvme0n1 write every read; quiet never reaches 50 ms.
        self.assertIsNone(self.lease_with_disk(lambda n: (1000 + n, 0, 8 * n))["t0"])

    def test_io_held_in_flight_refuses_the_cell(self):
        self.assertIsNone(self.lease_with_disk(lambda n: (1000, 1, 0))["t0"])

    def test_a_write_inside_the_declared_1000_ms_quiet_refuses_the_cell(self):
        # bb03's declaration: one write every 900 ms never leaves 1000 ms quiet (cap 3 s here).
        start = time.monotonic_ns()
        w = self.lease_with_disk(lambda n: ((time.monotonic_ns() - start) // 900_000_000, 0, 0),
                                 options=("--store-quiet", "nvme0n1:1000:3000"))
        self.assertIsNone(w["t0"])

    def test_background_above_the_declared_rate_refuses_before_the_quiet(self):
        # A synthetic 50 writes/s background against bb03's declared 30 writes/s ceiling.
        start = time.monotonic_ns()
        rate = self.lease_with_disk(
            lambda n: ((time.monotonic_ns() - start) // 20_000_000, 0, 0),
            options=("--store-baseline", "nvme0n1:500:30", "--store-quiet", "nvme0n1:50:300"),
            refusal="store baseline before cell.*writes/s over 30, cell refused",
            phase="store_baseline_before_cell")
        self.assertFalse(rate["ok"])
        self.assertGreater(rate["writes_per_s"], 40)

    def test_baseline_counts_writes_sectors_and_bursts(self):
        # 6222i-like background: a burst of 18 writes (3 ms apart) every 200 ms.
        start = time.monotonic_ns()

        def read_stat(_device):
            ms = (time.monotonic_ns() - start) // 1_000_000
            done = (ms // 200) * 18 + min(18, (ms % 200) // 3 + 1)
            return done, 0, 8 * done

        with patch.object(lease, "read_stat", side_effect=read_stat):
            rate = lease.store_baseline("nvme0n1", 1000, 30)
        self.assertEqual(rate["sectors"], 8 * rate["writes"])
        self.assertTrue(4 <= len(rate["burst_writes"]) <= 6, rate["burst_writes"])
        self.assertTrue(all(b <= 18 for b in rate["burst_writes"]), rate["burst_writes"])
        self.assertEqual(sum(rate["burst_writes"]), rate["writes"])
        self.assertFalse(rate["ok"])  # ~90 writes/s

    def test_window_starts_clear_of_the_last_write_at_sampler_resolution(self):
        # 6222g: t0 was the poll that first saw the last write, so a 1 ms sampler read just before
        # t0 still showed the old count and the window straddled. t0 must clear that poll by more
        # than two sampler periods, and the window must still span the declared quiet.
        seen = []

        def read_stat(_device):
            n = len(seen)
            seen.append(time.monotonic_ns())
            return (5 if n < 3 else 6, 0, 0)

        with patch.object(lease, "read_stat", side_effect=read_stat):
            w = lease.store_quiet("nvme0n1", 20, 1000)
        self.assertGreater(w["t0"] - seen[3], 2_000_000)
        self.assertGreaterEqual(w["t1"] - w["t0"], 20_000_000)
        self.assertEqual(w["writes"], 6)

    def test_declaration_is_parsed_and_malformed_ones_refused(self):
        parsed = lease.parse_args(["--store-quiet", "nvme0n1:6000:120000", "--", "x"])
        self.assertEqual(parsed["store_quiet"], {"device": "nvme0n1", "quiet_ms": 6000, "cap_ms": 120000})
        for bad in ("nvme0n1:6000", "nvme0n1:6000:5000", "../x:1:2"):
            with self.assertRaises(SystemExit):
                lease.parse_args(["--store-quiet", bad, "--", "x"])
        parsed = lease.parse_args(["--store-baseline", "nvme0n1:30000:30", "--", "x"])
        self.assertEqual(parsed["store_baseline"],
                         {"device": "nvme0n1", "window_ms": 30000, "max_writes_per_s": 30})
        for bad in ("nvme0n1:30000", "nvme0n1:0:30", "../x:1:2"):
            with self.assertRaises(SystemExit):
                lease.parse_args(["--store-baseline", bad, "--", "x"])


def _assert_lock_unlocked(test_case, lock_path):
    with lock_path.open("r+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            test_case.fail(f"lock {lock_path} remained held after exit: {err}")
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class UnknownEntryPointAndProfileRejectionTests(unittest.TestCase):
    def test_unknown_profiles_and_unapproved_entrypoints_rejected_before_drain(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            spoofed = root / "keynote2_split.py"
            spoofed.write_text("print('spoofed')\n")
            host = FakeExecutorHost()

            rejected_invocations = [
                # Unknown profiles.
                ["--profile", "unlimited", "--", "python3", str(TOOLS / "keynote2_split.py"), "fair", "--inflight", "40"],
                ["--mode", "custom", "--", "python3", str(TOOLS / "keynote2_split.py"), "fair", "--inflight", "40"],
                # Arbitrary shell / inline / wrapper / unknown commands.
                ["--profile", "diagnostic", "--", "sh", "-c", "echo hi"],
                ["--profile", "diagnostic", "--", "bash", "-lc", "true"],
                ["--profile", "diagnostic", "--", "python3", "-c", "print(1)"],
                ["--profile", "diagnostic", "--", "python3", "-m", "http.server"],
                ["--profile", "diagnostic", "--", "env", "python3", str(TOOLS / "keynote2_split.py")],
                ["--profile", "diagnostic", "--", "sudo", "-n", "python3", str(TOOLS / "keynote2_split.py")],
                # Spoofed path outside store-bench/tools.
                ["--profile", "qualification", "--", "python3", str(spoofed), "fair", "--inflight", "40"],
                # Unapproved suite on run.py.
                ["--profile", "qualification", "--", "python3", str(TOOLS / "run.py"), "--suite", "ycsb"],
                # Unapproved profiler command.
                ["--profile", "diagnostic", "--", "python3", str(TOOLS / "keynote2_split.py"), "fair",
                 "--r4-diagnostic", "--prof", "systemd-run", "--inflight", "40"],
            ]

            p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
            with p1, p2, p3, p4, p5, p6, p7:
                for argv in rejected_invocations:
                    with self.subTest(argv=argv):
                        with self.assertRaises(SystemExit):
                            lease.main(argv)
            self.assertEqual(host.events, [], "rejected entry points/profiles must never touch executor")
            self.assertFalse(host.stopped)
            _assert_lock_unlocked(self, lock_path)

    def test_valid_approved_entrypoints_pass_dry_run_for_matching_profiles(self):
        valid_cases = [
            ["--profile", "qualification", "--memory-max", "2G", "--dry-run", "--",
             "python3", str(TOOLS / "keynote2_split.py"), "fair", "--strict-limits", "--memory-max", "2G", "--inflight", "40"],
            ["--profile", "qualification", "--dry-run", "--",
             "python3", "keynote2_native_run.py", "recovered",
             "--driver", "/tmp/k2-drv", "--place", "/tmp/k2-place", "--store", "/tmp/k2-store", "--out", "/tmp/k2-out",
             "--strict-limits", "--memory-max", "2G", "--inflight", "40"],
            ["--profile", "qualification", "--dry-run", "--",
             "python3", "run.py", "--suite", "keynote2", "--memory-max", "2G"],
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             "python3", "keynote2_split.py", "fair", "--r4-diagnostic", "--memory-max", "4G", "--inflight", "40"],
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             "python3", "keynote2_split.py", "fair", "--prof", "/opt/hirsel/bin/hirsel", "prof", "--inflight", "40"],
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             "python3", "keynote2_diag.py", "null", "--out", "/tmp/x", "--memory-max", "4G"],
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             "python3", "profile-matched.py", "/tmp/in", "/tmp/out", "--target", "place"],
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             "python3", "keynote2_counts_run.py", "--place-cpu", "0", "--client-cpus", "1"],
            ["--profile", "diagnostic", "--memory-max", "2G", "--dry-run", "--", *FLIGHT_CELL],
        ]
        for argv in valid_cases:
            with self.subTest(argv=argv):
                proc = subprocess.run(
                    [sys.executable, str(TOOLS / "keynote2_bb03_lease.py"), *argv],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                payload = json.loads(proc.stdout.strip())
                self.assertEqual(payload["phase"], "dry_run_ok")


class OperatorQuicLeaseTests(unittest.TestCase):
    script = "/var/tmp/hirsel-9870p/r9870p-inner.sh"
    cell = ["/usr/bin/bash", script]
    diagnostic = ["--profile", "diagnostic", "--memory-max", "2G", "--dry-run", "--"]

    def setUp(self):
        body = b"exit 0\n"
        self.host = self.enterContext(patch.object(lease.socket, "gethostname", return_value="bazelbox-03"))
        self.read = self.enterContext(patch.object(Path, "read_bytes", autospec=True, return_value=body))
        self.enterContext(patch.object(policy_mod, "_QUIC_SHA256", hashlib.sha256(body).hexdigest()))

    def test_only_fixed_diagnostic_command(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(lease.main(self.diagnostic + self.cell), 0)
        receipt = json.loads(output.getvalue())
        self.assertEqual(receipt["cells"], [self.cell])
        self.assertEqual(receipt["policy"]["mode"], "diagnostic")
        self.read.assert_called_once_with(Path(self.script))

        for cell in (
            ["bash"], ["bash", self.script], ["/bin/sh", self.script], [self.script],
            ["python3", self.script], ["/usr/bin/bash", "-c", "true"],
            ["/usr/bin/bash", "/tmp/r9870p-inner.sh"],
            ["/usr/bin/bash", self.script.replace("/r9870", "/./r9870")],
            [*self.cell, "extra"],
        ):
            with self.subTest(cell=cell), self.assertRaisesRegex(SystemExit, "unapproved lease entry point"):
                lease.main(self.diagnostic + cell)
        with self.assertRaisesRegex(SystemExit, "only lease cell"):
            lease.main(self.diagnostic + self.cell + ["--"] + self.cell)
        with self.assertRaisesRegex(SystemExit, "not approved for 'qualification'"):
            lease.main(["--profile", "qualification", "--dry-run", "--", *self.cell])
        self.host.return_value = "bazelbox-02"
        with self.assertRaisesRegex(SystemExit, "requires bazelbox-03"):
            lease.main(self.diagnostic + self.cell)

    def test_changed_or_unreadable_script_refused_before_lock(self):
        with patch.object(lease, "LOCK") as lock:
            self.read.return_value = b"exit 1\n"
            with self.assertRaisesRegex(SystemExit, "SHA-256 mismatch"):
                lease.main(["--profile", "diagnostic", "--", *self.cell])
            self.read.side_effect = FileNotFoundError(self.script)
            with self.assertRaisesRegex(SystemExit, "cannot read"):
                lease.main(["--profile", "diagnostic", "--", *self.cell])
            lock.open.assert_not_called()

    def test_script_replaced_during_drain_never_executes(self):
        policy, meta = policy_mod.prepare_lease_policy([self.cell], mode="diagnostic", memory_max="2G")
        cmd = lease.build_cell_command(self.cell, meta[0], policy.with_parent(parent_slice="test.slice"), "cell", 60)
        self.read.return_value = b"exit 1\n"
        with (patch.object(policy_mod, "process_cgroup"), patch.object(policy_mod, "verify_cgroup_policy"),
              patch.object(os, "execvp") as execute, patch("sys.stderr", new_callable=io.StringIO) as error):
            self.assertEqual(policy_mod._exec_main(cmd[cmd.index("_exec") + 1:]), 78)
            self.assertIn("SHA-256 mismatch", error.getvalue())
            execute.assert_not_called()


class FlightProfRunTests(unittest.TestCase):
    # Hand-copied from runtime 9856 handoff-verification.md "Server command", with ARM=/arm,
    # HL=/hl, PROF_RT=/rt/prof.a, DATA=/cell/data, OUT=/cell/out, HOME store /s.
    HANDOFF = ["/k/hirsel", "prof", "run", "/arm/stage/lib/programs/client", "--tasks",
               "--libraries", "/arm/stage/lib", "--source-core", "--source-std", "--release",
               "--backend", "llvm", "--runtime", "/rt/prof.a",
               "--cc", "/hl/tools/buck2/toolchains/llvm-files/bin/hirsel-clang",
               "--entry", "local/store_bench_keynote2@1/main/main", "--dir", "/cell/data",
               "--set", "build.root_limit=8589934592", "--set", "place.n_place=1048576",
               "--store", "/s",
               "--grant", "Clock", "--grant", "Random", "--grant", "Telemetry", "--grant", "Tasks",
               "--grant", "Process", "--grant", "Stderr", "--grant", "Net=Listen 127.0.0.1/32 4110-4110",
               "-o", "/cell/out/place-flight", "--out", "/cell/out/flight.hprof",
               "--", "--hirsel-n-place=1048576", "--listen", "127.0.0.1:4110"]

    def test_flight_counts_drained_warmup_and_stops_before_verification(self):
        import keynote2_diag as diag
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            work = Path(root)
            engine = SimpleNamespace(work=work, logs=work)
            args = SimpleNamespace(seconds=25, warmup=5, clients=32, cell_timeout=300)
            result = dict(tps=40, completed_total=1003, samples=1000, failed=0,
                          warmup_completed_total=203, warmup_failures={})
            totals = dict(count=k2.ACCOUNTS, sum=k2.ACCOUNTS*k2.INITIAL, min=1, changed=17)
            marker = {"event": "drained", "observed_monotonic_ns": "1122334455667788"}
            def cell():
                (work / "flight-40.json").write_text(json.dumps(
                    dict(result=result, verify={"totals": totals})))
                (work / "client-flight-40.log").write_text(
                    "[hirsel] Warmup completed 200 ops\nprofile-window " + json.dumps(marker) + "\n")
                with patch.object(k2, "client", return_value={"wall_s": 31, "server_cpu_s": [40]}):
                    return diag.cell_row(engine, args, work, "flight-40", 0, "40", {"SB_PROFILE_WINDOW": "1"})
            row = cell()
            self.assertEqual(row["completed"], 1003)
            self.assertEqual(row["transfer_acks"], 1206)
            self.assertEqual(row["transfer_drained_ns"], 1122334455667788)
            result["warmup_failures"] = {"timeout": 1}
            with self.assertRaisesRegex(RuntimeError, "failed"):
                cell()
            result["warmup_failures"] = {}
            totals["sum"] -= 1
            with self.assertRaisesRegex(RuntimeError, "sum"):
                cell()
            totals["sum"] += 1
            marker["event"] = "start"
            with self.assertRaisesRegex(RuntimeError, "drain"):
                cell()

    def test_store_quiet_mark_is_declared_after_the_drain_and_a_capped_hold_refuses(self):
        import keynote2_diag as diag
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as root:
            work = Path(root)
            engine = SimpleNamespace(work=work, logs=work)
            args = SimpleNamespace(seconds=25, warmup=5, clients=32, cell_timeout=300)
            result = dict(tps=40, completed_total=1003, samples=1000, failed=0,
                          warmup_completed_total=203, warmup_failures={})
            totals = dict(count=k2.ACCOUNTS, sum=k2.ACCOUNTS*k2.INITIAL, min=1, changed=17)
            declared = {"SB_PROFILE_WINDOW": "1", "SB_STORE_QUIET_DEVICE": "nvme0n1",
                        "SB_STORE_QUIET_MS": "50", "SB_STORE_QUIET_CAP_MS": "2000"}
            quiet = {"event": "store_quiet", "device": "nvme0n1", "quiet_ms": 50, "cap_ms": 2000,
                     "observed_monotonic_ns": "1000000090000000",
                     "hold_begin_monotonic_ns": "1000000010000000", "writes_during_hold": 3, "polls": 80}
            def cell(extra, marks):
                (work / "flight-40.json").write_text(json.dumps(
                    dict(result=result, verify={"totals": totals})))
                (work / "client-flight-40.log").write_text("".join(
                    "profile-window " + json.dumps(m) + "\n" for m in marks))
                with patch.object(k2, "client", return_value={"wall_s": 31, "server_cpu_s": [40]}):
                    return diag.cell_row(engine, args, work, "flight-40", 0, "40", extra)
            drained = {"event": "drained", "observed_monotonic_ns": "1000000000000000"}
            row = cell(declared, [drained, quiet])
            self.assertEqual(row["transfer_drained_ns"], 1000000000000000)
            self.assertEqual(row["store_quiet"]["observed_monotonic_ns"], 1000000090000000)
            self.assertEqual(row["store_quiet"]["writes_during_hold"], 3)
            with self.assertRaisesRegex(RuntimeError, "cap reached"):
                cell(declared, [drained, {**quiet, "observed_monotonic_ns": None}])
            with self.assertRaisesRegex(RuntimeError, "declared settings"):
                cell(declared, [drained])
            with self.assertRaisesRegex(RuntimeError, "declared settings"):
                cell(declared, [drained, {**quiet, "quiet_ms": 5}])
            with self.assertRaisesRegex(RuntimeError, "not after the transfer drain"):
                cell(declared, [drained, {**quiet, "hold_begin_monotonic_ns": "999999999000000"}])
            with self.assertRaisesRegex(RuntimeError, "undeclared"):
                cell({"SB_PROFILE_WINDOW": "1"}, [drained, quiet])

    def test_diag_builds_the_handoff_flight_launch(self):
        import keynote2_diag as diag
        built = diag.flight_argv("/k/hirsel prof", Path("/arm"), Path("/hl"), Path("/rt/prof.a"),
                                 Path("/cell/data"), Path("/cell/out"), Path("/s"))
        self.assertEqual(built, self.HANDOFF)
        policy_mod.validate_prof_run_argv(built)

    def test_prof_run_admits_only_the_finite_task_flight_launch(self):
        h = self.HANDOFF
        tasks = h.index("--tasks")
        cases = {
            "tasks dropped": h[:tasks] + h[tasks + 1:],
            "tasks moved past the guest separator": h[:tasks] + h[tasks + 1:] + ["--tasks"],
            "rolling recorder": h[:-4] + ["--set", "host.prof.recorder_bytes=1048576"] + h[-4:],
            "kernel sampling": h[:tasks + 1] + ["--kernel"] + h[tasks + 1:],
            "attach": h[:2] + ["attach"] + h[3:],
            "other entry": [t.replace("main/main", "main/other") for t in h],
            "relative cli": ["hirsel", *h[1:]],
            "wider grant": [t.replace("4110-4110", "1-65535") for t in h],
            "client outside the arm": [t.replace("/arm/stage/lib/programs", "/x/programs") for t in h],
        }
        for name, argv in cases.items():
            with self.subTest(name):
                with self.assertRaises(policy_mod.PolicyViolation):
                    policy_mod.validate_prof_run_argv(argv)


class OverLimitDryRejectionTests(unittest.TestCase):
    def test_lease_cli_rejects_qualification_over_2g_and_diagnostic_over_4g(self):
        split_script = str(TOOLS / "keynote2_split.py")
        cases = [
            (["--profile", "qualification", "--memory-max", "3G", "--dry-run", "--", "python3", split_script, "fair", "--inflight", "40"], "refuses"),
            (["--profile", "qualification", "--memory-max", "4G", "--dry-run", "--", "python3", split_script, "fair", "--inflight", "40"], "refuses"),
            (["--profile", "qualification", "--memory-max", "12G", "--dry-run", "--", "python3", split_script, "fair", "--inflight", "40"], "refuses"),
            (["--profile", "qualification", "--memory-max", "max", "--dry-run", "--", "python3", split_script, "fair", "--inflight", "40"], "unbounded"),
            (["--profile", "diagnostic", "--memory-max", "5G", "--dry-run", "--", "python3", split_script, "fair", "--r4-diagnostic", "--inflight", "40"], "refuses"),
            (["--profile", "diagnostic", "--memory-max", "12G", "--dry-run", "--", "python3", split_script, "fair", "--r4-diagnostic", "--inflight", "40"], "refuses"),
            (["--profile", "diagnostic", "--memory-max", "4G", "--parent-memory-max", "12G", "--dry-run", "--", "python3", split_script, "fair", "--r4-diagnostic", "--inflight", "40"], "refuses"),
            (["--profile", "qualification", "--dry-run", "--", "python3", split_script, "fair", "--memory-max", "4G", "--inflight", "40"], "exceeds"),
            (["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--", "python3", split_script, "fair", "--r4-diagnostic", "--memory-max", "12G", "--inflight", "40"], "exceeds"),
            (["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--", "python3", split_script, "fair", "--r4-diagnostic", "--strict-limits", "--memory-max", "4G", "--inflight", "40"], "exceeds"),
        ]
        for argv, pattern in cases:
            with self.subTest(argv=argv):
                proc = subprocess.run(
                    [sys.executable, str(TOOLS / "keynote2_bb03_lease.py"), *argv],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertRegex(proc.stderr, pattern)

    def test_diagnostic_and_qualification_separation_at_lease(self):
        # Diagnostic workloads refused under qualification profile.
        for cell in (
            ["python3", "keynote2_split.py", "fair", "--r4-diagnostic", "--inflight", "40"],
            ["python3", "keynote2_split.py", "fair", "--prof", "hirsel", "prof", "--inflight", "40"],
            ["python3", "keynote2_diag.py", "null", "--out", "/tmp/x"],
            FLIGHT_CELL,
            ["python3", "profile-matched.py", "/tmp/in", "/tmp/out", "--target", "place"],
            ["python3", "keynote2_split.py", "fair", "--policy-mode", "diagnostic", "--inflight", "40"],
        ):
            with self.subTest(qual_refuses=cell):
                with self.assertRaises(policy_mod.PolicyViolation):
                    policy_mod.prepare_lease_policy([cell], mode=policy_mod.QUALIFICATION)

        # Qualification benchmark invocations refused under diagnostic profile (no cap bleed).
        for cell in (
            ["python3", "keynote2_split.py", "fair", "--strict-limits", "--memory-max", "2G", "--inflight", "40"],
            ["python3", "keynote2_native_run.py", "recovered",
             "--driver", "/tmp/k2-drv", "--place", "/tmp/k2-place", "--store", "/tmp/k2-store", "--out", "/tmp/k2-out",
             "--strict-limits", "--memory-max", "2G", "--inflight", "40"],
            ["python3", "keynote2_split.py", "fair", "--policy-mode", "qualification", "--inflight", "40"],
        ):
            with self.subTest(diag_refuses=cell):
                with self.assertRaisesRegex(
                    policy_mod.PolicyViolation,
                    r"diagnostic profile refuses qualification invocation|policy profile mismatch",
                ):
                    policy_mod.prepare_lease_policy([cell], mode=policy_mod.DIAGNOSTIC, memory_max="4G")

    def test_cell_entrypoints_fail_closed_before_mkdir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            deadline = str(time.monotonic() + 3600)
            env = {**os.environ, "KEYNOTE2_DRAIN_DEADLINE": deadline}
            for k in policy_mod.POLICY_ENV_KEYS:
                env.pop(k, None)

            cases = [
                ("split-qual-4g", [
                    str(TOOLS / "keynote2_split.py"), "fair", "--out", str(root / "split-qual-4g"),
                    "--inflight", "40", "--seconds", "10", "--warmup", "5", "--memory-max", "4G",
                ], env),
                ("split-diag-12g", [
                    str(TOOLS / "keynote2_split.py"), "fair", "--out", str(root / "split-diag-12g"),
                    "--r4-diagnostic", "--inflight", "40", "--seconds", "10", "--warmup", "5", "--memory-max", "12G",
                ], env),
                ("split-strict-4g", [
                    str(TOOLS / "keynote2_split.py"), "fair", "--out", str(root / "split-strict-4g"),
                    "--r4-diagnostic", "--strict-limits", "--inflight", "40", "--seconds", "10", "--warmup", "5", "--memory-max", "4G",
                ], env),
                ("split-cross-mode", [
                    str(TOOLS / "keynote2_split.py"), "fair", "--out", str(root / "split-cross-mode"),
                    "--inflight", "40", "--seconds", "10", "--warmup", "5", "--memory-max", "2G",
                ], {**env, **policy_mod.policy_for_mode(policy_mod.DIAGNOSTIC, memory_max="4G").to_env()}),
                ("native-qual-4g", [
                    str(TOOLS / "keynote2_native_run.py"), "recovered",
                    "--driver", str(root / "drv"), "--place", str(root / "place"), "--store", str(root / "store"),
                    "--out", str(root / "native-qual-4g"), "--inflight", "40", "--seconds", "10", "--warmup", "5",
                    "--memory-max", "4G",
                ], env),
                ("native-diag-12g", [
                    str(TOOLS / "keynote2_native_run.py"), "recovered", "--policy-mode", "diagnostic",
                    "--driver", str(root / "drv"), "--place", str(root / "place"), "--store", str(root / "store"),
                    "--out", str(root / "native-diag-12g"), "--inflight", "40", "--seconds", "10", "--warmup", "5",
                    "--memory-max", "12G",
                ], env),
                ("diag-12g", [
                    str(TOOLS / "keynote2_diag.py"), "null", "--out", str(root / "diag-12g"),
                    "--memory-max", "12G",
                ], env),
            ]
            for name, argv, case_env in cases:
                with self.subTest(case=name):
                    proc = subprocess.run(
                        [sys.executable, *argv],
                        env=case_env, capture_output=True, text=True, timeout=15,
                    )
                    self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertFalse((root / name).exists(), f"{name} created output directory before policy check")


class EscapingScopeRejectionTests(unittest.TestCase):
    def test_lease_rejects_escaping_scope_launchers_before_drain(self):
        escaping_commands = [
            ["systemd-run", "--user", "--scope", "-p", "MemoryMax=12G", "--", "python3", str(TOOLS / "keynote2_split.py")],
            ["sudo", "-n", "systemd-run", "--scope", "-p", "MemoryMax=12G", "--", "true"],
            ["sh", "-c", "systemd-run --user --scope -p MemoryMax=12G true"],
            ["cgexec", "-g", "memory:root", "python3", str(TOOLS / "keynote2_split.py")],
            ["unshare", "-m", "python3", str(TOOLS / "keynote2_split.py")],
            ["docker", "run", "--memory", "12g", "alpine", "true"],
            ["env", "KEYNOTE2_POLICY_MODE=diagnostic", "python3", str(TOOLS / "keynote2_split.py")],
            ["prlimit", "--data=12G", "--", "python3", str(TOOLS / "keynote2_split.py")],
            ["python3", str(TOOLS / "keynote2_split.py"), "fair", "--r4-diagnostic", "--prof", "systemd-run", "--inflight", "40"],
        ]
        for cell in escaping_commands:
            with self.subTest(cell=cell):
                with self.assertRaises(policy_mod.PolicyViolation):
                    policy_mod.prepare_lease_policy([cell], mode=policy_mod.DIAGNOSTIC, memory_max="4G")

    def test_proc_and_container_refuse_escaping_slice_and_over_limit(self):
        with tempfile.TemporaryDirectory() as td:
            logs = Path(td)
            parent_policy = policy_mod.policy_for_mode(
                policy_mod.QUALIFICATION,
                memory_max="2G",
                multi_process=True,
                parent_slice="keynote2_lease_parent.slice",
            )
            with patch.object(k2.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(policy_mod.PolicyViolation, "escaping scope refused"):
                    k2.Proc("place", ["true"], dict(os.environ), "0", "2G", logs,
                            policy=parent_policy, slice_name="other_escape.slice")
                popen.assert_not_called()

            non_slice_parent = policy_mod.MemoryPolicy(
                mode=policy_mod.QUALIFICATION,
                process_max_bytes=2 * policy_mod.GIB,
                parent_max_bytes=2 * policy_mod.GIB,
                parent_slice=None,
                parent_cgroup=Path("/sys/fs/cgroup/user.slice/some.scope"),
            )
            with patch.object(k2.subprocess, "Popen") as popen:
                with self.assertRaisesRegex(policy_mod.PolicyViolation, "escaping scope refused"):
                    k2.Proc("place", ["true"], dict(os.environ), "0", "2G", logs, policy=non_slice_parent)
                popen.assert_not_called()

            with patch.object(k2.subprocess, "Popen") as popen:
                with self.assertRaises(policy_mod.PolicyViolation):
                    k2.Proc("place", ["true"], dict(os.environ), "0", "4G", logs, policy=parent_policy)
                popen.assert_not_called()

            with patch.object(k2.base, "sh") as sh:
                with self.assertRaises(policy_mod.PolicyViolation):
                    k2.Container("pg", ["--memory", "4g", "--memory-swap", "4g"], "img", [], logs, policy=parent_policy)
                with self.assertRaises(policy_mod.PolicyViolation):
                    k2.Container("pg", ["--memory", "2g"], "img", [], logs, policy=parent_policy)
                with self.assertRaises(policy_mod.PolicyViolation):
                    k2.Container("pg", ["--memory", "2g", "--memory-swap", "-1"], "img", [], logs, policy=parent_policy)
                sh.assert_not_called()

    def test_synthetic_cgroup_verification_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            parent = root / "keynote2_lease_1.slice"
            child = parent / "cell.scope"
            sibling = root / "app.slice" / "escaped.scope"
            for d in (parent, child, sibling):
                d.mkdir(parents=True)
            (parent / "memory.max").write_text(str(64 * policy_mod.MIB))
            (parent / "memory.swap.max").write_text("0")
            (child / "memory.max").write_text(str(32 * policy_mod.MIB))
            (child / "memory.swap.max").write_text("0")
            (sibling / "memory.max").write_text(str(12 * policy_mod.GIB))
            (sibling / "memory.swap.max").write_text("0")

            ok = policy_mod.verify_cgroup_policy(
                child,
                max_memory_bytes=32 * policy_mod.MIB,
                max_swap_bytes=0,
                parent_cgroup=parent,
                parent_slice=parent.name,
                parent_max_bytes=64 * policy_mod.MIB,
                cgroup_root=root,
            )
            self.assertEqual(ok["effective_memory_max"], 32 * policy_mod.MIB)

            with self.assertRaisesRegex(policy_mod.PolicyViolation, "escaped parent"):
                policy_mod.verify_cgroup_policy(
                    sibling,
                    max_memory_bytes=32 * policy_mod.MIB,
                    parent_cgroup=parent,
                    parent_slice=parent.name,
                    cgroup_root=root,
                )

            (parent / "memory.max").write_text("max")
            (child / "memory.max").write_text("max")
            with self.assertRaisesRegex(policy_mod.PolicyViolation, "effective memory.max"):
                policy_mod.verify_cgroup_policy(
                    child, max_memory_bytes=32 * policy_mod.MIB, cgroup_root=root
                )

            (child / "memory.max").write_text(str(32 * policy_mod.MIB))
            (child / "memory.swap.max").write_text("max")
            (parent / "memory.swap.max").write_text("max")
            with self.assertRaisesRegex(policy_mod.PolicyViolation, "memory.swap.max"):
                policy_mod.verify_cgroup_policy(
                    child, max_memory_bytes=32 * policy_mod.MIB, max_swap_bytes=0, cgroup_root=root
                )

    @unittest.skipUnless(HAS_USER_SYSTEMD, "user systemd cgroup v2 not available")
    def test_real_sibling_scope_escape_rejected_before_target_exec(self):
        sl = f"keynote2_escape_test_{os.getpid()}_{time.monotonic_ns()}.slice"
        lease.setup_parent_slice(
            sl, policy_mod.policy_for_mode(policy_mod.DIAGNOSTIC, memory_max="64M")
        )
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                marker = root / "should-not-exist"
                probe = subprocess.check_output(
                    ["systemd-run", "--user", "--scope", "--quiet", f"--slice={sl}",
                     "-p", "MemoryMax=64M", "-p", "MemorySwapMax=0", "--",
                     sys.executable, "-c",
                     "from pathlib import Path; print(Path('/sys/fs/cgroup' + Path('/proc/self/cgroup').read_text().strip().split('::', 1)[1]).parent)"],
                    text=True, timeout=15,
                ).strip()
                parent_cg = Path(probe)

                trampoline = policy_mod.build_scope_trampoline_cmd(
                    [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"],
                    max_memory_bytes=64 * policy_mod.MIB,
                    max_swap_bytes=0,
                    parent_slice=sl,
                    parent_cgroup=parent_cg,
                    parent_max_bytes=64 * policy_mod.MIB,
                )
                escaped = subprocess.run(
                    ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=256M",
                     "-p", "MemorySwapMax=0", "--", *trampoline],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(escaped.returncode, 78, escaped.stdout + escaped.stderr)
                self.assertIn("PolicyViolation", escaped.stderr)
                self.assertFalse(marker.exists(), "escaped scope must fail closed before target exec")

                escaped_env = {
                    **os.environ,
                    "KEYNOTE2_DRAIN_DEADLINE": str(time.monotonic() + 3600),
                    **policy_mod.policy_for_mode(
                        policy_mod.DIAGNOSTIC,
                        memory_max="64M",
                        parent_slice=sl,
                        parent_cgroup=parent_cg,
                    ).to_env(),
                }
                split_out = root / "split-escaped"
                split_res = subprocess.run(
                    ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=256M",
                     "-p", "MemorySwapMax=0", "--",
                     sys.executable, str(TOOLS / "keynote2_split.py"), "fair",
                     "--r4-diagnostic", "--memory-max", "64M", "--inflight", "40",
                     "--seconds", "10", "--warmup", "5", "--out", str(split_out)],
                    env=escaped_env, capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(split_res.returncode, 0)
                self.assertIn("escaped parent", split_res.stderr)
                self.assertFalse(split_out.exists())
        finally:
            lease.cleanup_unit(sl, revert=True)


class BoundedFailureAndRestorationTests(unittest.TestCase):
    @unittest.skipUnless(HAS_USER_SYSTEMD, "user systemd cgroup v2 not available")
    def test_valid_bounded_cell_and_nested_proc_inherit_parent_slice_and_restore(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            report_path = root / "report.json"
            proc_logs = root / "proc-logs"
            proc_logs.mkdir()
            fixture = root / "bounded_nested_cell.py"
            registry = _fixture_entrypoint(
                fixture,
                f"""
import json, os, sys
from pathlib import Path
sys.path.insert(0, {str(TOOLS)!r})
import keynote2_policy as policy_mod
import keynote2_run as k2

pol = policy_mod.active_policy_from_env()
assert pol is not None, "missing active policy"
verified = policy_mod.validate_current_process_policy(pol)
p = k2.Proc("nested", [sys.executable, "-c", "import time; time.sleep(0.2)"], dict(os.environ),
            "0", "32M", Path({str(proc_logs)!r}), policy=pol)
try:
    nested_cg = str(p.cgroup)
    nested_mem = int((p.cgroup / "memory.max").read_text().strip())
    nested_swap = int((p.cgroup / "memory.swap.max").read_text().strip())
    p.proc.wait(timeout=15)
finally:
    p.stop()
Path({str(report_path)!r}).write_text(json.dumps({{
    "cell": verified,
    "parent_slice": pol.parent_slice,
    "nested_cgroup": nested_cg,
    "nested_mem": nested_mem,
    "nested_swap": nested_swap,
}}))
""",
                multi_process=True,
            )
            host = FakeExecutorHost()

            with patch("sys.stdout", new=io.StringIO()):
                p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
                with p1, p2, p3, p4, p5, p6, p7:
                    rc = lease.main(
                        [
                            "--profile", "diagnostic", "--memory-max", "64M",
                            "--parent-memory-max", "128M", "--",
                            sys.executable, str(fixture),
                        ],
                        entrypoints=registry,
                    )
            self.assertEqual(rc, 0)
            self.assertTrue(host.stopped)
            self.assertTrue(host.restored)
            _assert_lock_unlocked(self, lock_path)

            report = json.loads(report_path.read_text())
            self.assertEqual(report["cell"]["effective_memory_max"], 128 * policy_mod.MIB)
            self.assertEqual(report["cell"]["effective_swap_max"], 0)
            self.assertEqual(report["nested_mem"], 32 * policy_mod.MIB)
            self.assertEqual(report["nested_swap"], 0)
            self.assertEqual(Path(report["nested_cgroup"]).parent.name, report["parent_slice"])

    @unittest.skipUnless(HAS_USER_SYSTEMD, "user systemd cgroup v2 not available")
    def test_bounded_oom_failure_kills_cell_restores_executor_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            fixture = root / "oom_cell.py"
            registry = _fixture_entrypoint(
                fixture,
                "buf = bytearray(96 * 1024 * 1024)\nprint(len(buf))\n",
            )
            host = FakeExecutorHost()

            buf = io.StringIO()
            with patch("sys.stdout", new=buf):
                p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
                with p1, p2, p3, p4, p5, p6, p7:
                    with self.assertRaises(subprocess.CalledProcessError) as ctx:
                        lease.main(
                            [
                                "--profile", "diagnostic", "--memory-max", "32M", "--",
                                sys.executable, str(fixture),
                            ],
                            entrypoints=registry,
                        )
            self.assertIn(ctx.exception.returncode, (-signal.SIGKILL, 128 + signal.SIGKILL))
            self.assertTrue(host.stopped)
            self.assertTrue(host.restored)
            _assert_lock_unlocked(self, lock_path)
            phases = [json.loads(line)["phase"] for line in buf.getvalue().splitlines() if line.startswith("{")]
            self.assertIn("restored", phases)
            self.assertEqual(phases[-1], "released")

    @unittest.skipUnless(HAS_USER_SYSTEMD, "user systemd cgroup v2 not available")
    def test_bounded_nonzero_failure_restores_executor_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            fixture = root / "nonzero_cell.py"
            registry = _fixture_entrypoint(fixture, "import sys\nsys.exit(42)\n")
            host = FakeExecutorHost()

            buf = io.StringIO()
            with patch("sys.stdout", new=buf):
                p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
                with p1, p2, p3, p4, p5, p6, p7:
                    with self.assertRaises(subprocess.CalledProcessError) as ctx:
                        lease.main(
                            [
                                "--profile", "qualification", "--memory-max", "32M", "--",
                                sys.executable, str(fixture),
                            ],
                            entrypoints=registry,
                        )
            self.assertEqual(ctx.exception.returncode, 42)
            self.assertTrue(host.stopped)
            self.assertTrue(host.restored)
            _assert_lock_unlocked(self, lock_path)
            phases = [json.loads(line)["phase"] for line in buf.getvalue().splitlines() if line.startswith("{")]
            self.assertIn("restored", phases)
            self.assertEqual(phases[-1], "released")

    def test_over_limit_rejection_never_drains_and_leaves_lock_free(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            host = FakeExecutorHost()

            p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
            with p1, p2, p3, p4, p5, p6, p7:
                with self.assertRaises(SystemExit):
                    lease.main([
                        "--profile", "diagnostic", "--memory-max", "12G", "--",
                        sys.executable, str(TOOLS / "keynote2_split.py"), "fair", "--r4-diagnostic", "--inflight", "40",
                    ])
                with self.assertRaises(policy_mod.PolicyViolation):
                    lease.run(
                        [[sys.executable, str(TOOLS / "keynote2_split.py"), "fair", "--inflight", "40"]],
                        mode=policy_mod.QUALIFICATION,
                        memory_max="4G",
                    )
            self.assertEqual(host.events, [])
            self.assertFalse(host.stopped)
            _assert_lock_unlocked(self, lock_path)

    def test_mid_drain_failure_undrains_executor_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            fixture = root / "noop_cell.py"
            registry = _fixture_entrypoint(fixture, "pass\n")
            host = FakeExecutorHost(fail_before_stop=True)

            buf = io.StringIO()
            with patch("sys.stdout", new=buf):
                p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
                with p1, p2, p3, p4, p5, p6, p7:
                    with self.assertRaisesRegex(RuntimeError, "simulated mid-drain failure"):
                        lease.main(
                            [
                                "--profile", "qualification", "--memory-max", "64M", "--",
                                sys.executable, str(fixture),
                            ],
                            entrypoints=registry,
                        )
            self.assertFalse(host.stopped)
            self.assertFalse(host.draining)
            self.assertTrue(any(ev[0] == "undrained" for ev in host.events))
            _assert_lock_unlocked(self, lock_path)
            phases = [json.loads(line)["phase"] for line in buf.getvalue().splitlines() if line.startswith("{")]
            self.assertIn("restored", phases)
            self.assertEqual(phases[-1], "released")

    @unittest.skipUnless(HAS_USER_SYSTEMD, "user systemd cgroup v2 not available")
    def test_signal_during_cell_and_second_signal_during_restore_still_restores(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            started_marker = root / "started"
            fixture = root / "sleep_cell.py"
            registry = _fixture_entrypoint(
                fixture,
                f"from pathlib import Path\nimport time\nPath({str(started_marker)!r}).write_text('1')\ntime.sleep(30)\n",
            )

            def send_second_sigterm():
                # Signals during finally restoration must not abort executor start.
                os.kill(os.getpid(), signal.SIGTERM)

            host = FakeExecutorHost(on_restore_start=send_second_sigterm)

            def signal_once_running():
                deadline = time.monotonic() + 15
                while not started_marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                os.kill(os.getpid(), signal.SIGTERM)

            killer = threading.Thread(target=signal_once_running, daemon=True)
            killer.start()

            buf = io.StringIO()
            with patch("sys.stdout", new=buf):
                p1, p2, p3, p4, p5, p6, p7 = host.patches(lock_path)
                with p1, p2, p3, p4, p5, p6, p7:
                    with self.assertRaises(SystemExit) as ctx:
                        lease.main(
                            [
                                "--profile", "qualification", "--memory-max", "64M", "--",
                                sys.executable, str(fixture),
                            ],
                            entrypoints=registry,
                        )
            killer.join(timeout=5)
            self.assertEqual(ctx.exception.code, 128 + signal.SIGTERM)
            self.assertTrue(host.stopped)
            self.assertTrue(host.restored)
            _assert_lock_unlocked(self, lock_path)
            phases = [json.loads(line)["phase"] for line in buf.getvalue().splitlines() if line.startswith("{")]
            self.assertIn("restored", phases)
            self.assertEqual(phases[-1], "released")


if __name__ == "__main__":
    unittest.main()
