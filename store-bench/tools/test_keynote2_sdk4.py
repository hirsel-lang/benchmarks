"""Offline SDK4 qualification contract tests. No lease, Node workload or PMU runs."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import keynote2_policy as policy
import keynote2_sdk4 as sdk4


KIT = os.getenv("KEYNOTE2_SDK4_TEST_KIT")
ORDER_DIGEST = "c77165441e782194a47a10046dca10957d5792eb2b8184b95ad71543a984b522"
PEER = dict(clients=32, outCallItems=563200, inBatchRows=563200)
ARGS = ["--kit", "/frozen", "--out", "/output", "--pair-offset", "0", "--pair-count", "8"]


def row_inputs(kit, key):
    _, rev, arm, depth, width = key
    frames = 563200 // min(depth, width)
    client = dict(base=str(kit / rev), arm=arm, depth=depth, width=width,
                  N=358400, overflow=0, p99=0.1, p999=0.2, us=10 + (rev == "after"))
    peer = PEER | dict(inBatchFrames=frames, widths={str(min(depth, width)): frames})
    return client, peer


class ScheduleTest(unittest.TestCase):
    def test_exact_frozen_row_order(self):
        rows = list(sdk4.schedule())
        self.assertEqual(len(rows), 128)
        self.assertEqual(len(set(rows)), 128)
        serialized = "".join("/".join(map(str, row)) + "\n" for row in rows)
        # Derived from remote.py's scheduling loop with run replaced by a recorder.
        self.assertEqual(hashlib.sha256(serialized.encode()).hexdigest(), ORDER_DIGEST)

    def test_split_is_the_approved_entry_point(self):
        _, meta = policy.prepare_lease_policy([["keynote2_split.py", "sdk4-heldout", *ARGS]])
        self.assertEqual(meta[0]["entrypoint"], "keynote2_split.py")
        self.assertTrue(meta[0]["multi_process"])


class FixtureTest(unittest.TestCase):
    def test_fixture_refuses_changed_bytes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = Path(temp)
            (kit / "node").write_bytes(b"abc")
            (kit / "node").chmod(0o700)
            (kit / "before").mkdir()
            (kit / "before" / "payload").symlink_to(kit / "node")
            pins = {"node": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}
            with patch.object(sdk4, "FILE_DIGESTS", pins), patch.object(sdk4, "TREE_DIGESTS", {"before": "unused"}):
                with self.assertRaisesRegex(ValueError, "symlink"):
                    sdk4.check_fixture(kit)
                (kit / "node").write_bytes(b"other")
                with self.assertRaisesRegex(ValueError, "digest mismatch: node"):
                    sdk4.check_fixture(kit)

    @unittest.skipUnless(KIT, "set KEYNOTE2_SDK4_TEST_KIT to the staged frozen fixture")
    def test_frozen_bytes_match_all_independent_pins(self):
        sdk4.check_fixture(Path(KIT))


class ReceiptTest(unittest.TestCase):
    def test_refuses_unavailable_multiplexed_and_duplicate_counters(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "perf.csv"
            cycles = "35840000,,cpu_core/cycles/u,1000,100.00,,\n"
            for bad in ("", "<not counted>,,cpu_core/instructions/u,1000,100.00,,\n",
                        "71680000,,cpu_core/instructions/u,1000,99.99,,\n", cycles):
                with self.subTest(bad=bad):
                    path.write_text(cycles + bad)
                    with self.assertRaises(ValueError):
                        sdk4.read_pmu(path)

    def test_refuses_wrong_width_counts_revision_and_overflow(self):
        kit = Path("/frozen")
        key = (0, "before", "send-once", 40, 4)
        client, peer = row_inputs(kit, key)
        for bad_client, bad_peer in ((client | {"N": 358399}, peer),
                                     (client | {"overflow": 1}, peer),
                                     (client | {"base": "/frozen/after"}, peer),
                                     (client | {"p999": 0.01}, peer),
                                     (client, peer | {"widths": {"1": 563200}}),
                                     (client, peer | {"inBatchFrames": 563200})):
            with self.subTest(client=bad_client, peer=bad_peer):
                with self.assertRaises(ValueError):
                    sdk4.receipt(key, kit, bad_client, bad_peer, {"cycles": 100, "ins": 200})

    def test_row_launches_the_two_frozen_nodes_and_client_counters(self):
        kit = Path("/frozen")
        key = (0, "after", "send-once", 40, 4)
        client_row, peer_row = row_inputs(kit, key)
        scope = policy.CGROUP_ROOT / "sdk4.scope"
        peer = Mock(pid=42)
        peer.poll.return_value = None
        peer.wait.return_value = 0
        client = Mock()
        client.wait.return_value = 0
        launches = []

        def start(command, **kwargs):
            launches.append((command, kwargs["env"].copy()))
            if command[:3] == ["taskset", "-c", "2"]:
                kwargs["stdout"].write(f"12345\n{json.dumps(peer_row)}\n")
                kwargs["stdout"].flush()
                return peer
            kwargs["stdout"].write(json.dumps(client_row))
            Path(command[command.index("-o") + 1]).write_text(
                "35840000,,cpu_core/cycles/u,1000,100.00,,\n"
                "71680000,,cpu_core/instructions/u,1000,100.00,,\n")
            return client

        with (tempfile.TemporaryDirectory() as temp, patch.object(sdk4.subprocess, "Popen", side_effect=start),
              patch.object(policy, "process_cgroup", return_value=scope),
              patch.object(sdk4.os, "sched_getaffinity", return_value={2})):
            out = Path(temp)
            result = sdk4.run_row(key, kit, out, scope, out / "ctl", out / "ack", time.monotonic() + 60)
            args = ["--arm", "send-once", "--depth", "40", "--width", "4", "--warmup", "160", "--seconds", "280"]
            self.assertEqual(launches[0][0], ["taskset", "-c", "2", "./node", "peer.mjs", *args])
            command, env = launches[1]
            self.assertEqual(command[:8], ["taskset", "-c", "0", "sudo", "-n", "perf", "stat", "--delay=-1"])
            self.assertIn(f"--control=fifo:{out / 'ctl'},{out / 'ack'}", command)
            self.assertEqual(command[command.index("-e") + 1], "cpu_core/cycles/u,cpu_core/instructions/u")
            self.assertEqual(command[-13:], ["/sdk4.scope", "./node", "client.mjs", *args])
            self.assertEqual(env["HIRSEL_URL"], "ws://127.0.0.1:12345/hirsel")
            self.assertEqual(env["HIRSEL_SDK"], "/frozen/after/sdk-send-once")
            self.assertEqual(env["HIRSEL_STORAGE"], "matched")
            self.assertEqual((result["N"], result["ins"], result["cycles"]), (358400, 200, 100))
            peer.stdin.close.assert_called_once()

    @unittest.skipUnless(KIT, "set KEYNOTE2_SDK4_TEST_KIT to run the unchanged scorer on synthetic receipts")
    def test_frozen_scorer_accepts_all_128_rows(self):
        kit = Path(KIT).resolve()

        def capture(key, kit, out, scope, ctl, ack, deadline):
            pair, rev, arm, depth, width = key
            improvement = int(rev == "after")
            path = out / f"heldout-{pair}-{rev}-{arm}-{depth}-{width}.csv"
            path.write_text(f"{35840000 + improvement * 3584000},,cpu_core/cycles/u,1000,100.00,,\n"
                            f"{71680000 + improvement * 7168000},,cpu_core/instructions/u,1000,100.00,,\n")
            client, peer = row_inputs(kit, key)
            return sdk4.receipt(key, kit, client, peer, sdk4.read_pmu(path))

        with tempfile.TemporaryDirectory() as temp, patch.object(sdk4, "run_row", side_effect=capture):
            out = Path(temp) / "result"
            sdk4.collect(kit, out, Path("/scope"), Path(temp), time.monotonic() + 10, {})
            self.assertFalse((out / "heldout.partial.jsonl").exists())
            rows = [json.loads(row) for row in (out / "heldout.jsonl").read_text().splitlines()]
            self.assertEqual([(r["pair"], r["rev"], r["arm"], r["depth"], r["width"]) for r in rows],
                             list(sdk4.schedule()))
            self.assertEqual(len(list(out.glob("heldout-*.csv"))), 128)
            score = (out / "score.txt").read_text()
            self.assertIn("10.000→11.000 (+10.00%) 200→220 (+10.00%) 100→110 (+10.00%)", score)
            self.assertIn("us 64 0 10.0", score)

    def test_incomplete_capture_keeps_partial_receipts(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(
                sdk4, "run_row", side_effect=[{"first": True}, TimeoutError("deadline")]):
            out = Path(temp) / "result"
            with self.assertRaises(TimeoutError):
                sdk4.collect(Path("/frozen"), out, Path("/scope"), Path(temp), time.monotonic() + 10, {})
            self.assertEqual(json.loads((out / "heldout.partial.jsonl").read_text()), {"first": True})
            self.assertFalse((out / "heldout.jsonl").exists())
            self.assertFalse((out / "score.txt").exists())


class LeaseTest(unittest.TestCase):
    def test_refuses_other_pair_ranges_and_profile_flags_before_launch(self):
        with patch.object(sdk4, "lease_context") as context, contextlib.redirect_stderr(io.StringIO()):
            for args in (ARGS[:-1] + ["7"], ARGS + ["--prof"], ARGS + ["--policy-mode", "diagnostic"]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as failed:
                    sdk4.main(args)
                self.assertEqual(failed.exception.code, 2)
            context.assert_not_called()

    def test_refuses_unleased_or_wrong_host(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sdk4.socket, "gethostname", return_value="bazelbox-03"):
            with self.assertRaisesRegex(policy.PolicyViolation, "bb03 2G qualification lease"):
                sdk4.lease_context()
        with patch.object(sdk4.socket, "gethostname", return_value="turbo2-sam"):
            with self.assertRaisesRegex(policy.PolicyViolation, "bb03 2G qualification lease"):
                sdk4.lease_context()

    def test_refuses_missing_nonfinite_or_expiring_deadline(self):
        for value in (None, "nan", "inf", "0"):
            env = {policy.ENV_CELL_SCOPE_CGROUP: "/slice/cell.scope"}
            if value is not None:
                env["KEYNOTE2_DRAIN_DEADLINE"] = value
            active = SimpleNamespace(mode=policy.QUALIFICATION, process_max_bytes=2**31,
                                     parent_max_bytes=2**32, parent_slice="lease.slice",
                                     parent_cgroup=Path("/slice"))
            with (self.subTest(value=value), patch.dict(os.environ, env, clear=True),
                  patch.object(policy, "active_policy_from_env", return_value=active),
                  patch.object(policy, "verify_cgroup_policy"),
                  patch.object(sdk4.socket, "gethostname", return_value="bazelbox-03"),
                  patch.object(sdk4.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=os.geteuid()))):
                with self.assertRaises((policy.PolicyViolation, TimeoutError)):
                    sdk4.lease_context()

    def test_checks_actual_scope_limits_and_affinity(self):
        with tempfile.TemporaryDirectory() as temp:
            scope = Path(temp) / "sdk4.scope"
            scope.mkdir()
            (scope / "memory.max").write_text("2147483648")
            (scope / "memory.swap.max").write_text("0")
            (scope / "cpu.max").write_text("200000 100000")
            active = SimpleNamespace(parent_cgroup=scope.parent, parent_slice="lease.slice", parent_max_bytes=2**32)
            with (patch.object(policy, "process_cgroup", return_value=scope),
                  patch.object(policy, "verify_cgroup_policy", return_value={
                      "effective_memory_max": 2**31, "effective_swap_max": 0}),
                  patch.object(sdk4.os, "sched_getaffinity", return_value={0, 2}) as affinity):
                self.assertEqual(sdk4.check_scope(active, scope.name)[0], scope)
                affinity.return_value = {0}
                with self.assertRaisesRegex(policy.PolicyViolation, "CPUs 0 and 2"):
                    sdk4.check_scope(active, scope.name)
                (scope / "cpu.max").write_text("max 100000")
                with self.assertRaisesRegex(policy.PolicyViolation, "200% CPU scope"):
                    sdk4.check_scope(active, scope.name)
                with self.assertRaisesRegex(policy.PolicyViolation, "outside"):
                    sdk4.check_scope(active, "different.scope")

    def test_scope_and_fifos_are_cleaned_after_success_failure_timeout_and_interrupt(self):
        for status in (0, 1, subprocess.TimeoutExpired("systemd-run", 1), KeyboardInterrupt()):
            active = SimpleNamespace(parent_cgroup=Path("/nonexistent"), parent_slice="test.slice",
                                     parent_max_bytes=2**32)
            launcher = Mock()
            launcher.wait.side_effect = [status, 0]
            seen = {}

            def start(argv):
                self.assertEqual(argv[:5], ["systemd-run", "--user", "--scope", "--quiet", "--slice=test.slice"])
                for setting in ("CPUQuota=200%", "AllowedCPUs=0,2", "MemoryMax=2147483648", "MemorySwapMax=0"):
                    self.assertIn(setting, argv)
                seen["scope"], directory = argv[-2:]
                seen["temp"] = Path(directory)
                for name in ("ctl", "ack"):
                    self.assertTrue(stat.S_ISFIFO((seen["temp"] / name).stat().st_mode))
                return launcher

            with (self.subTest(status=status), patch.object(sdk4.subprocess, "Popen", side_effect=start),
                  patch.object(sdk4.lease, "cleanup_unit") as cleanup):
                expected = type(status) if isinstance(status, BaseException) else RuntimeError
                with self.assertRaises(expected) if status else contextlib.nullcontext():
                    sdk4.launch(Path("/kit"), Path("/out"), active, time.monotonic() + 60)
                cleanup.assert_called_once_with(seen["scope"])
                self.assertEqual(launcher.wait.call_count, 2)
                self.assertFalse(seen["temp"].exists())


if __name__ == "__main__":
    unittest.main()
