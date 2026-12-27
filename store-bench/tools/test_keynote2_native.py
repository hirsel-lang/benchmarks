"""Keynote2 native CLI refusals, measured-connection evidence, cell checks and comparison rules."""

import base64
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import keynote2_bb03_lease as lease
import keynote2_native_report as report
import keynote2_native_run as native_run
import keynote2_policy as policy_mod
import keynote2_run as k2
import keynote2_stdb as stdb


TOOLS = Path(__file__).resolve().parent
PIN = k2.manifest_pin()["rust_module"]
PROGRAM_HASH = "0x" + bytes.fromhex(PIN["artifact"]["keccak256"])[::-1].hex()
CLIENTS = 4


def driver_receipt(*, requested_confirmed_reads=True, samples=100):
    return {
        "connector": "spacetimedb",
        "requested_confirmed_reads": requested_confirmed_reads,
        "result": {"samples": samples, "p50_ms": 1.0, "p95_ms": 2.0, "p99_ms": 3.0, "p999_ms": 4.0, "max_ms": 5.0,
                   "mean_ms": 1.2, "completed_total": samples, "failed": 0, "failures": {}, "warmup_failures": {}},
    }


def handshake(port, **changes):
    return {"client_port": port, "path": f"/v1/database/{stdb.DATABASE}/subscribe", "confirmed": ["true"],
            "compression": ["None"], "requested_protocol": [stdb.NATIVE_WS_PROTOCOL], "status": "101",
            "negotiated_protocol": [stdb.NATIVE_WS_PROTOCOL], "accept_ok": True, **changes}


def _hirsel_native_cmd(script, arm="recovered", *extra, driver="/tmp/k2-drv", place="/tmp/k2-place",
                       store="/tmp/k2-store", out="/tmp/k2-out", inflight="40"):
    cmd = ["python3", script, arm]
    if driver is not None:
        cmd.extend(["--driver", driver])
    if place is not None:
        cmd.extend(["--place", place])
    if store is not None:
        cmd.extend(["--store", store])
    if out is not None:
        cmd.extend(["--out", out])
    if inflight is not None:
        cmd.extend(["--inflight", inflight])
    cmd.extend(extra)
    return cmd


def _stdb_native_cmd(script, *extra, driver="/tmp/k2-drv", stdb_bin="/tmp/k2-stdb-bin",
                     out="/tmp/k2-out", inflight="40"):
    cmd = ["python3", script, "spacetimedb"]
    if driver is not None:
        cmd.extend(["--driver", driver])
    if stdb_bin is not None:
        cmd.extend(["--stdb-bin", stdb_bin])
    if out is not None:
        cmd.extend(["--out", out])
    if inflight is not None:
        cmd.extend(["--inflight", inflight])
    cmd.extend(extra)
    return cmd


class NativePreSideEffectAdmissionRefusalTests(unittest.TestCase):
    def _lease_side_effect_patches(self, lock_path):
        events = []

        def fail_if_called(name):
            def _hook(*args, **kwargs):
                events.append((name, args, kwargs))
                raise AssertionError(f"unexpected side effect {name} after refused admission")
            return _hook

        return events, (
            patch.object(lease, "LOCK", lock_path),
            patch.object(lease.socket, "gethostname", return_value=lease.HOST),
            patch.object(lease, "online", side_effect=fail_if_called("online")),
            patch.object(lease, "admin", side_effect=fail_if_called("admin")),
            patch.object(lease, "command", side_effect=fail_if_called("command")),
            patch.object(lease, "setup_parent_slice", side_effect=fail_if_called("setup_parent_slice")),
            patch.object(lease.subprocess, "Popen", side_effect=fail_if_called("Popen")),
            patch.object(lease.fcntl, "flock", side_effect=fail_if_called("flock")),
        )

    def test_shared_parser_and_admission_refuse_abbreviated_invalid_and_reordered_options_before_lease_and_drain(self):
        native = str(TOOLS / "keynote2_native_run.py")
        refused_plans = [
            # Explicit -- delimiter splits cells in lease CLI (rejects bare 'spacetimedb' as unapproved entrypoint).
            (
                "delimiter-splits-lease-cli",
                ["--profile", "qualification", "--", "python3", native,
                 "--driver", "/tmp/k2-drv", "--stdb-bin", "/tmp/k2-stdb-bin", "--out", "/tmp/k2-out",
                 "--inflight", "40", "--", "spacetimedb"],
                r"unapproved lease entry point 'spacetimedb'",
            ),
            # Abbreviated options MUST be refused consistently (allow_abbrev=False).
            (
                "abbrev-driv-before-stdb",
                ["--profile", "qualification", "--", "python3", native,
                 "--driv", "/tmp/k2-drv", "spacetimedb",
                 "--stdb-bin", "/tmp/k2-stdb-bin", "--out", "/tmp/k2-out", "--inflight", "40"],
                r"invalid choice",
            ),
            (
                "abbrev-driv-spoof-recovered-before-stdb",
                ["--profile", "qualification", "--", "python3", native,
                 "--driv", "recovered", "--driver", "/tmp/k2-drv", "spacetimedb",
                 "--stdb-bin", "/tmp/k2-stdb-bin", "--out", "/tmp/k2-out", "--inflight", "40"],
                r"unrecognized arguments: --driv",
            ),
            (
                "abbrev-driv-eq-before-stdb",
                ["--profile", "qualification", "--", "python3", native,
                 "--driv=/tmp/k2-drv", "--driver", "/tmp/k2-drv", "spacetimedb",
                 "--stdb-bin", "/tmp/k2-stdb-bin", "--out", "/tmp/k2-out", "--inflight", "40"],
                r"unrecognized arguments: --driv=",
            ),
            (
                "abbrev-driv-before-recovered",
                ["--profile", "qualification", "--", "python3", native,
                 "--driv", "/tmp/k2-drv", "--driver", "/tmp/k2-drv", "recovered",
                 "--place", "/tmp/k2-place", "--store", "/tmp/k2-store", "--out", "/tmp/k2-out", "--inflight", "40"],
                r"invalid choice|unrecognized arguments: --driv",
            ),
            (
                "abbrev-pol",
                ["--profile", "diagnostic", "--memory-max", "4G", "--",
                 *_stdb_native_cmd(native, "--pol", "diagnostic")],
                r"unrecognized arguments: --pol",
            ),
            (
                "abbrev-mem",
                ["--profile", "qualification", "--",
                 *_hirsel_native_cmd(native, "recovered", "--mem", "2G")],
                r"unrecognized arguments: --mem",
            ),
            (
                "abbrev-inf",
                ["--profile", "qualification", "--",
                 *_hirsel_native_cmd(native, "recovered", "--inf", "40", inflight=None)],
                r"unrecognized arguments: --inf|required:.*--inflight",
            ),
            # Invalid / unknown / malformed options must fail closed before lease/drain.
            (
                "unknown-bogus-flag",
                ["--profile", "qualification", "--", "python3", native,
                 "--bogus-flag", "/tmp/x", "--driver", "/tmp/k2-drv", "spacetimedb",
                 "--stdb-bin", "/tmp/k2-stdb-bin", "--out", "/tmp/k2-out", "--inflight", "40"],
                r"invalid choice|unrecognized arguments: --bogus-flag",
            ),
            (
                "invalid-inflight",
                ["--profile", "qualification", "--",
                 *_hirsel_native_cmd(native, "recovered", inflight="99")],
                r"invalid choice: '99'",
            ),
            (
                "unknown-arm",
                ["--profile", "qualification", "--",
                 *_hirsel_native_cmd(native, "postgres")],
                r"invalid choice: 'postgres'",
            ),
            (
                "missing-arm",
                ["--profile", "qualification", "--", "python3", native,
                 "--driver", "/tmp/k2-drv", "--place", "/tmp/k2-place", "--store", "/tmp/k2-store",
                 "--out", "/tmp/k2-out", "--inflight", "40"],
                r"required: arm",
            ),
            (
                "extra-positional-arm",
                ["--profile", "qualification", "--",
                 *_hirsel_native_cmd(native, "recovered", "spacetimedb")],
                r"unrecognized arguments: spacetimedb",
            ),
            (
                "help-flag",
                ["--profile", "qualification", "--",
                 *_hirsel_native_cmd(native, "recovered", "--help")],
                r"unrecognized arguments: --help",
            ),
        ]

        with tempfile.TemporaryDirectory() as td:
            lock_path = Path(td) / "box.lock"
            lock_path.write_text("")
            events, patches = self._lease_side_effect_patches(lock_path)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                for name, argv, pattern in refused_plans:
                    with self.subTest(case=name):
                        with self.assertRaises(SystemExit) as ctx:
                            lease.main(argv)
                        err = str(ctx.exception)
                        self.assertIn("policy refused", err)
                        self.assertRegex(err, pattern)
            self.assertEqual(events, [], "refused native plans must trigger zero lease/drain side effects")

    def test_missing_argument_and_invalid_static_limit_mixed_plans_refused_before_any_side_effect(self):
        native = str(TOOLS / "keynote2_native_run.py")
        hirsel_ok = _hirsel_native_cmd(native, "recovered", "--strict-limits", "--memory-max", "2G")
        hirsel_diag_ok = _hirsel_native_cmd(native, "recovered", "--policy-mode", "diagnostic", "--memory-max", "2G")

        bad_second_cells = [
            # Missing required execution args (--driver, --out, --inflight).
            ("missing-driver", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", driver=None), r"required:.*--driver"),
            ("missing-out", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", out=None), r"required:.*--out"),
            ("missing-inflight", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", inflight=None), r"required:.*--inflight"),
            ("stdb-missing-driver", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", driver=None), r"required:.*--driver"),
            ("stdb-missing-out", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", out=None), r"required:.*--out"),
            ("stdb-missing-inflight", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", inflight=None), r"required:.*--inflight"),
            # Missing arm-specific args (--stdb-bin for spacetimedb, --place/--store for Hirsel arms).
            ("stdb-missing-stdb-bin", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", stdb_bin=None), r"spacetimedb requires --stdb-bin"),
            ("recovered-missing-place", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "recovered", place=None), r"recovered requires --place and --store"),
            ("recovered-missing-store", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "recovered", store=None), r"recovered requires --place and --store"),
            ("send-once-missing-place", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", place=None), r"send-once requires --place and --store"),
            ("send-once-missing-store", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", store=None), r"send-once requires --place and --store"),
            # Invalid alpha and strict-limits / numeric limits.
            ("hirsel-nonzero-alpha", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", "--alpha", "0.99"), r"alpha=0 uniform transfers only"),
            ("stdb-nonzero-alpha", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", "--alpha", "-0.5"), r"alpha=0 uniform transfers only"),
            ("hirsel-nan-alpha", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", "--alpha", "nan"), r"alpha=0 uniform transfers only"),
            ("hirsel-strict-limits-1g", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", "--strict-limits", "--memory-max", "1G"),
             r"strict limits require the 2G envelope"),
            ("stdb-strict-limits-4g", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", "--strict-limits", "--memory-max", "4G"),
             r"strict limits require the 2G envelope"),
            ("default-2g-exceeds-1g-lease", "diagnostic", "1G",
             _hirsel_native_cmd(native, "recovered", "--policy-mode", "diagnostic", "--memory-max", "1G"),
             _stdb_native_cmd(native, "--policy-mode", "diagnostic"),
             r"exceeds diagnostic cap"),
            ("zero-seconds", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", "--seconds", "0"), r"--seconds must be positive"),
            ("negative-warmup", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", "--warmup", "-1"), r"--warmup must be non-negative"),
            ("zero-clients", "qualification", "2G", hirsel_ok,
             _hirsel_native_cmd(native, "send-once", "--clients", "0"), r"--clients must be positive"),
            ("zero-io-threads", "diagnostic", "4G", hirsel_diag_ok,
             _stdb_native_cmd(native, "--policy-mode", "diagnostic", "--io-threads", "0"), r"--io-threads must be positive"),
        ]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lock_path = root / "box.lock"
            lock_path.write_text("")
            events, patches = self._lease_side_effect_patches(lock_path)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                for name, profile, mem_max, first_cell, bad_cell, pattern in bad_second_cells:
                    with self.subTest(lease_mixed=name):
                        argv = ["--profile", profile, "--memory-max", mem_max, "--", *first_cell, "--", *bad_cell]
                        with self.assertRaises(SystemExit) as ctx:
                            lease.main(argv)
                        err = str(ctx.exception)
                        self.assertIn("policy refused", err)
                        self.assertRegex(err, pattern)
                        with self.assertRaisesRegex(policy_mod.PolicyViolation, pattern):
                            lease.run([first_cell, bad_cell], mode=profile, memory_max=mem_max)
            self.assertEqual(events, [], "missing-arg or invalid-limit mixed plans must trigger zero side effects")

            # Standalone CLI enforces the exact same static checks before assert_drained / mkdir / run.
            deadline = str(time.monotonic() + 3600)
            standalone_cases = [
                ("missing-driver", ["recovered", "--place", str(root / "p"), "--store", str(root / "s"),
                                    "--out", str(root / "o-drv"), "--inflight", "40", "--deadline-monotonic", deadline],
                 r"required:.*--driver"),
                ("missing-out", ["recovered", "--driver", str(root / "d"), "--place", str(root / "p"),
                                 "--store", str(root / "s"), "--inflight", "40", "--deadline-monotonic", deadline],
                 r"required:.*--out"),
                ("missing-inflight", ["recovered", "--driver", str(root / "d"), "--place", str(root / "p"),
                                      "--store", str(root / "s"), "--out", str(root / "o-inf"),
                                      "--deadline-monotonic", deadline],
                 r"required:.*--inflight"),
                ("stdb-missing-stdb-bin", ["spacetimedb", "--policy-mode", "diagnostic", "--driver", str(root / "d"),
                                           "--out", str(root / "o-stdb"), "--inflight", "off",
                                           "--deadline-monotonic", deadline],
                 r"spacetimedb requires --stdb-bin"),
                ("hirsel-missing-place", ["recovered", "--driver", str(root / "d"), "--store", str(root / "s"),
                                          "--out", str(root / "o-place"), "--inflight", "40",
                                          "--deadline-monotonic", deadline],
                 r"recovered requires --place and --store"),
                ("hirsel-missing-store", ["send-once", "--driver", str(root / "d"), "--place", str(root / "p"),
                                          "--out", str(root / "o-store"), "--inflight", "40",
                                          "--deadline-monotonic", deadline],
                 r"send-once requires --place and --store"),
                ("invalid-alpha", ["recovered", "--driver", str(root / "d"), "--place", str(root / "p"),
                                   "--store", str(root / "s"), "--out", str(root / "o-alpha"),
                                   "--inflight", "40", "--alpha", "0.99", "--deadline-monotonic", deadline],
                 r"alpha=0 uniform transfers only"),
                ("strict-limits-1g", ["recovered", "--driver", str(root / "d"), "--place", str(root / "p"),
                                      "--store", str(root / "s"), "--out", str(root / "o-strict"),
                                      "--inflight", "40", "--strict-limits", "--memory-max", "1G",
                                      "--deadline-monotonic", deadline],
                 r"strict limits require the 2G envelope"),
            ]
            for name, cli_args, pattern in standalone_cases:
                with self.subTest(standalone=name):
                    with (
                        patch.object(native_run.split, "assert_drained") as assert_drained,
                        patch.object(native_run, "run_stdb_cell") as run_stdb_cell,
                        patch.object(native_run, "run_hirsel_cell") as run_hirsel_cell,
                        patch.object(native_run.k2, "Proc") as proc_cls,
                        patch.object(native_run.split, "measure") as measure,
                        patch("sys.stderr", new=io.StringIO()) as err_buf,
                    ):
                        with self.assertRaises(SystemExit) as ctx:
                            native_run.main(cli_args)
                        self.assertNotEqual(ctx.exception.code, 0)
                        self.assertRegex(err_buf.getvalue(), pattern)
                        assert_drained.assert_not_called()
                        run_stdb_cell.assert_not_called()
                        run_hirsel_cell.assert_not_called()
                        proc_cls.assert_not_called()
                        measure.assert_not_called()
                    self.assertFalse((root / f"o-{name.split('-')[-1]}").exists())

    def test_valid_native_and_node_plans_pass_dry_run(self):
        valid_cases = [
            # Stock native SpacetimeDB runs under the same profile as the Hirsel arms.
            ["--profile", "qualification", "--memory-max", "2G", "--dry-run", "--",
             *_hirsel_native_cmd("keynote2_native_run.py", "send-once", "--strict-limits"), "--",
             *_stdb_native_cmd("keynote2_native_run.py", "--strict-limits")],
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             *_stdb_native_cmd("keynote2_native_run.py", "--policy-mode", "diagnostic")],
            # Reordered valid options before positional spacetimedb under diagnostic profile.
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             "python3", "keynote2_native_run.py", "--policy-mode", "diagnostic",
             "--driver", "/tmp/k2-drv", "--stdb-bin", "/tmp/k2-stdb-bin", "--out", "/tmp/k2-out",
             "--inflight", "40", "spacetimedb"],
            # Mixed diagnostic plan: Hirsel and stock native SpacetimeDB.
            ["--profile", "diagnostic", "--memory-max", "4G", "--dry-run", "--",
             *_hirsel_native_cmd("keynote2_native_run.py", "recovered", "--policy-mode", "diagnostic"),
             "--",
             *_stdb_native_cmd("keynote2_native_run.py", "--policy-mode", "diagnostic")],
            # Both Hirsel native qualification arms (including reordered options) remain undisturbed.
            ["--profile", "qualification", "--memory-max", "2G", "--dry-run", "--",
             "python3", "keynote2_native_run.py", "--strict-limits", "--memory-max", "2G",
             "--driver", "/tmp/k2-drv", "--place", "/tmp/k2-place", "--store", "/tmp/k2-store", "--out", "/tmp/k2-out",
             "--inflight", "40", "recovered",
             "--",
             *_hirsel_native_cmd("keynote2_native_run.py", "send-once", "--strict-limits", "--memory-max", "2G")],
            # Node product SpacetimeDB qualification remains undisturbed.
            ["--profile", "qualification", "--memory-max", "2G", "--dry-run", "--",
             "python3", "keynote2_split.py", "spacetimedb", "--strict-limits", "--memory-max", "2G", "--inflight", "40"],
        ]
        for argv in valid_cases:
            with self.subTest(argv=argv):
                buf = io.StringIO()
                with patch("sys.stdout", new=buf):
                    rc = lease.main(argv)
                self.assertEqual(rc, 0)
                payload = json.loads(buf.getvalue().strip())
                self.assertEqual(payload["phase"], "dry_run_ok")

    def test_standalone_cli_refuses_abbreviated_or_invalid_options_before_drain_mkdir_or_run(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            deadline = str(time.monotonic() + 3600)
            base_env = {**os.environ, "KEYNOTE2_DRAIN_DEADLINE": deadline}
            for key in policy_mod.POLICY_ENV_KEYS:
                base_env.pop(key, None)
            qual_lease_env = {
                **base_env,
                **policy_mod.policy_for_mode(policy_mod.QUALIFICATION, memory_max="2G", multi_process=True).to_env(),
            }

            # In-process CLI check asserting zero assert_drained / run_stdb_cell / Proc / measure calls
            # for an abbreviated --driv before spacetimedb.
            for name, cli_args, expected_err in (
                (
                    "abbrev-driv-before-stdb",
                    [
                        "--driv", str(root / "drv"),
                        "spacetimedb",
                        "--stdb-bin", str(root / "stdb-bin"),
                        "--out", str(root / "inproc-abbrev-driv"),
                        "--inflight", "off",
                        "--seconds", "10",
                        "--warmup", "5",
                        "--deadline-monotonic", deadline,
                    ],
                    "invalid choice",
                ),
                (
                    "abbrev-driv-eq-before-stdb",
                    [
                        f"--driv={root / 'drv'}",
                        "--driver", str(root / "drv"),
                        "spacetimedb",
                        "--stdb-bin", str(root / "stdb-bin"),
                        "--out", str(root / "inproc-abbrev-driv-eq"),
                        "--inflight", "off",
                        "--seconds", "10",
                        "--warmup", "5",
                        "--deadline-monotonic", deadline,
                    ],
                    "unrecognized arguments: --driv=",
                ),
                (
                    "abbrev-driv-spoofed-recovered-before-stdb",
                    [
                        "--driv", "recovered",
                        "--driver", str(root / "drv"),
                        "spacetimedb",
                        "--stdb-bin", str(root / "stdb-bin"),
                        "--out", str(root / "inproc-abbrev-driv-spoof"),
                        "--inflight", "off",
                        "--seconds", "10",
                        "--warmup", "5",
                        "--deadline-monotonic", deadline,
                    ],
                    "unrecognized arguments: --driv",
                ),
            ):
                with self.subTest(inproc=name):
                    out_dir = root / f"inproc-{name}"
                    with (
                        patch.object(native_run.split, "assert_drained") as assert_drained,
                        patch.object(native_run, "run_stdb_cell") as run_stdb_cell,
                        patch.object(native_run, "run_hirsel_cell") as run_hirsel_cell,
                        patch.object(native_run.k2, "Proc") as proc_cls,
                        patch.object(native_run.split, "measure") as measure,
                        patch("sys.stderr", new=io.StringIO()) as err_buf,
                    ):
                        with self.assertRaises(SystemExit) as ctx:
                            native_run.main(cli_args)
                        self.assertNotEqual(ctx.exception.code, 0)
                        self.assertIn(expected_err, err_buf.getvalue())
                        assert_drained.assert_not_called()
                        run_stdb_cell.assert_not_called()
                        run_hirsel_cell.assert_not_called()
                        proc_cls.assert_not_called()
                        measure.assert_not_called()
                        self.assertFalse(out_dir.exists())

            # Subprocess CLI checks for all standalone refusal modes before mkdir/command.json.
            cases = [
                ("stdb-abbreviated-driv", [
                    str(TOOLS / "keynote2_native_run.py"),
                    "--driv", str(root / "drv"), "spacetimedb",
                    "--policy-mode", "diagnostic", "--stdb-bin", str(root / "stdb-bin"),
                    "--out", str(root / "stdb-abbreviated-driv"), "--inflight", "off",
                ], base_env, "invalid choice"),
                ("stdb-abbreviated-driv-spoof", [
                    str(TOOLS / "keynote2_native_run.py"),
                    "--driv", "recovered", "--driver", str(root / "drv"), "spacetimedb",
                    "--policy-mode", "diagnostic", "--stdb-bin", str(root / "stdb-bin"),
                    "--out", str(root / "stdb-abbreviated-driv-spoof"), "--inflight", "off",
                ], base_env, "unrecognized arguments: --driv"),
                ("stdb-diagnostic-under-qual-lease-env", [
                    str(TOOLS / "keynote2_native_run.py"), "spacetimedb",
                    "--policy-mode", "diagnostic",
                    "--driver", str(root / "drv"), "--stdb-bin", str(root / "stdb-bin"),
                    "--out", str(root / "stdb-diagnostic-under-qual-lease-env"), "--inflight", "off",
                    "--seconds", "10", "--warmup", "5",
                ], qual_lease_env, "policy mode mismatch"),
            ]
            for name, argv, case_env, expected_text in cases:
                with self.subTest(case=name):
                    proc = subprocess.run(
                        [sys.executable, *argv],
                        env=case_env, capture_output=True, text=True, timeout=15,
                    )
                    self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn(expected_text, proc.stderr)
                    self.assertFalse((root / name).exists(), f"{name} created output directory before refusal")


class NativeSpacetimeCellTests(unittest.TestCase):
    def _run_mocked_cell(self, receipt_payload=None, *, clients=CLIENTS, handshakes=None,
                         reopen_checksum="ab" * 32, verify_changed="2",
                         commitlog_pair=(4096, 8192), account_oracle=False):
        receipt_payload = receipt_payload or driver_receipt()
        ports = list(range(40000, 40000 + clients))
        observed = [handshake(p) for p in ports] if handshakes is None else handshakes
        gates = []
        launched_proc_names = []
        launched_driver_argvs = []
        client_calls = []
        sigkill_calls = []

        class FakeProc:
            def __init__(self, name, argv, env, cpus, memory_max, out, **kwargs):
                self.name = name
                self.argv = list(argv)
                self.cgroup = f"fake/{name}"
                self.proc = SimpleNamespace(pid=4242, wait=lambda timeout=None: 0)
                launched_proc_names.append(name)
                if name == "driver-0":
                    launched_driver_argvs.append([str(a) for a in argv])
                    result_path = Path(argv[argv.index("--out") + 1])
                    result_path.with_suffix(".json.ready").write_text("ready")
                    result_path.write_text(json.dumps(receipt_payload))
                    if "--oracle" in argv:
                        deltas_bytes = struct.pack(f"<{k2.ACCOUNTS}d", -1.0, 1.0, *([0.0] * (k2.ACCOUNTS - 2)))
                        result_path.with_suffix(".json.deltas").write_bytes(deltas_bytes)

            def alive(self):
                return True

            def stop(self, grace=5):
                return None

        class FakeObserver:
            def __init__(self, port):
                self.port = port

            def finish(self):
                gates.append((Path(args.out) / "start-ms").exists())
                return observed

            def close(self):
                return None

        verify_idx = 0

        def fake_run_client(cmd, cpus, log_path, timeout=240):
            nonlocal verify_idx
            client_calls.append([str(c) for c in cmd])
            phase = cmd[1]
            if phase == "seed":
                totals = {
                    "count": str(k2.ACCOUNTS),
                    "sum": str(k2.ACCOUNTS * k2.INITIAL),
                    "min": str(k2.INITIAL),
                    "changed": "0",
                    "checksum": "00" * 32,
                }
                return json.dumps({"seeded": {"totals": totals}}) + "\n"
            verify_idx += 1
            checksum = "ab" * 32 if verify_idx == 1 else reopen_checksum
            totals = {
                "count": str(k2.ACCOUNTS),
                "sum": str(k2.ACCOUNTS * k2.INITIAL),
                "min": str(k2.INITIAL - 1),
                "changed": verify_changed,
                "checksum": checksum,
            }
            return json.dumps({"verified": {"totals": totals}}) + "\n"

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "cell-out"
            out.mkdir()
            stdb_bin = root / "stdb-bin"
            stdb_bin.mkdir()
            (stdb_bin / "spacetimedb-standalone").write_text("")
            (stdb_bin / "spacetimedb-cli").write_text("")
            driver = root / "keynote2-spacetimedb"
            driver.write_text("")

            args = SimpleNamespace(
                arm="spacetimedb",
                driver=driver,
                stdb_bin=stdb_bin,
                out=out,
                device="nvme0n1",
                cpus="0-3",
                k2_client_cpus="4-7",
                memory_max="2G",
                strict_limits=False,
                seconds=1,
                warmup=0,
                alpha=0,
                inflight="off",
                clients=clients,
                io_threads=2,
                account_oracle=account_oracle,
                pmu=False,
                deadline_monotonic=time.monotonic() + 600,
                policy=policy_mod.resolve_cell_policy(
                    mode=policy_mod.QUALIFICATION, memory_max="2G", strict_limits=False,
                ),
            )
            fake_attestation = {
                "host_type": "Wasm",
                "program_hash": PROGRAM_HASH,
                "schema": "accounts(id u32 pk hash, balance i64)",
                "commitlog": {"replicas/1/clog/0.stdb.log": commitlog_pair[0]},
            }
            fake_counters = {
                "start": {"driver_us": [0]},
                "end": {"driver_us": [1000]},
                "driver_cpu_percent": [10.0],
                "writes": 10,
            }
            commitlog_sizes = iter(commitlog_pair)

            with (
                patch.multiple(
                    native_run.stdb,
                    admit_inputs=lambda *_, **__: {"program_hash": PROGRAM_HASH},
                    wait_facts=lambda *_: {"stub": True},
                    admit_server=lambda *_: fake_attestation,
                    commitlog_bytes=lambda _: next(commitlog_sizes),
                    HandshakeObserver=FakeObserver,
                    connected_ports=lambda *_, **__: ports,
                ),
                patch.object(native_run.k2, "Proc", FakeProc),
                patch.object(native_run.k2, "wait_tcp", return_value=None),
                patch.object(native_run.k2, "sigkill", side_effect=lambda srv, exe: sigkill_calls.append((srv.name, str(exe)))),
                patch.object(native_run, "peak_memory", return_value={"rss_kib": 1, "cgroup_bytes": 1}),
                patch.object(native_run, "run_client", side_effect=fake_run_client),
                patch.object(native_run.subprocess, "run", return_value=None),
                patch.object(native_run.split, "wait_for", return_value=None),
                patch.object(native_run.split, "assert_drained", return_value=None),
                patch.object(native_run.split, "measure", return_value=fake_counters),
                patch.object(native_run, "threads", return_value={}),
                patch.object(native_run, "deltas", return_value={}),
                patch.object(native_run.os, "getloadavg", return_value=(0.1, 0.1, 0.1)),
                patch.object(Path, "read_bytes", return_value=b"spacetimedb-standalone\x00start\x00"),
            ):
                try:
                    row = native_run.run_stdb_cell(args)
                    err = None
                except Exception as exc:
                    row = None
                    err = exc
                return SimpleNamespace(row=row, err=err, gated=(out / "start-ms").exists(), gates=gates,
                                       procs=launched_proc_names, driver_argvs=launched_driver_argvs,
                                       phases=[c[1] for c in client_calls], clients=client_calls, sigkills=sigkill_calls)

    def test_cell_admits_observed_connections_then_checks_balances_and_reopen(self):
        cell = self._run_mocked_cell()
        self.assertIsNone(cell.err)
        self.assertEqual(cell.gates, [False], "capture must end before the start gate exists")
        self.assertEqual(cell.phases, ["seed", "verify", "verify"])
        self.assertEqual(cell.procs, ["stdb", "driver-0", "stdb-reopen"])
        for argv in (*cell.clients, *cell.driver_argvs):
            self.assertIn("ws://127.0.0.1:3300", argv)
        self.assertEqual(cell.row["reopen"]["totals"], cell.row["balances"])
        self.assertTrue(cell.row["stdb_confirmed_reads"])
        self.assertEqual(cell.row["measured_transport"]["connections"], CLIENTS)

    def test_cell_refuses_missing_evidence_before_the_gate_and_wrong_state_after_it(self):
        unconfirmed = [handshake(40000 + i, confirmed=["false"] if i == 3 else ["true"]) for i in range(CLIENTS)]
        cases = [
            ("no evidence", dict(handshakes=[]), "observed 0 measured handshakes", False, []),
            ("one unconfirmed", dict(handshakes=unconfirmed), "client port 40003 negotiated", False, []),
            ("unconfirmed receipt", dict(receipt_payload=driver_receipt(requested_confirmed_reads=False)),
             "does not request confirmed reads", True, []),
            ("no changed account", dict(verify_changed="0"), "balance oracle", True, []),
            ("commitlog did not grow", dict(commitlog_pair=(4096, 4096)), "commitlog did not grow", True, []),
            ("reopen lost state", dict(reopen_checksum="ff" * 32), "SIGKILL reopen mismatch", True, ["stdb"]),
        ]
        for name, kwargs, pattern, gated, killed in cases:
            with self.subTest(case=name):
                cell = self._run_mocked_cell(**kwargs)
                self.assertIsNone(cell.row)
                self.assertRegex(str(cell.err), pattern)
                self.assertEqual(cell.gated, gated)
                self.assertEqual([k[0] for k in cell.sigkills], killed)


@unittest.skipUnless(subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0,
                     "a packet socket needs passwordless sudo")
class MeasuredHandshakeTests(unittest.TestCase):
    """Real upgrades on loopback, read back through the kernel capture."""

    SECRET = "k2-secret-credential"

    def observe(self, *, confirmed="true", answer=stdb.NATIVE_WS_PROTOCOL, accept=None, skip=0, extra=0):
        """Open CLIENTS connections, hiding `skip` from the capture and `extra` from the driver."""
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            held = []

            def upgrade(i, n):
                client = socket.create_connection(("127.0.0.1", port))
                server, _ = listener.accept()
                held.extend((client, server))
                key = base64.b64encode(bytes([i]) * 16).decode()
                query = "compression=None" + (f"&confirmed={confirmed}" if i == n - 1 or confirmed == "true" else "&confirmed=true")
                client.sendall((f"GET /v1/database/{stdb.DATABASE}/subscribe?{query}&token={self.SECRET} HTTP/1.1\r\n"
                                f"Host: 127.0.0.1\r\nAuthorization: Bearer {self.SECRET}\r\nSec-WebSocket-Key: {key}\r\n"
                                f"Sec-WebSocket-Protocol: {stdb.NATIVE_WS_PROTOCOL}\r\n\r\n").encode())
                server.recv(65536)
                good = subprocess.run(["openssl", "dgst", "-sha1", "-binary"], check=True, capture_output=True,
                                      input=(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).stdout
                server.sendall((f"HTTP/1.1 101 Switching Protocols\r\nspacetime-identity-token: {self.SECRET}\r\n"
                                f"Sec-WebSocket-Protocol: {answer}\r\n"
                                f"Sec-WebSocket-Accept: {accept or base64.b64encode(good).decode()}\r\n\r\n").encode())
                client.recv(65536)
                client.sendall(b"\x82\x04body")  # traffic after the upgrade is not captured
                server.recv(65536)

            try:
                for i in range(skip):
                    upgrade(i, CLIENTS)
                observer = stdb.HandshakeObserver(port)
                for i in range(skip, CLIENTS + extra):
                    upgrade(i, CLIENTS + extra)
                driver_ports = stdb.connected_ports(os.getpid(), port, server=False)
                server_ports = stdb.connected_ports(os.getpid(), port, server=True)
                admitted = stdb.admit_measured_transport(
                    observer.finish(), clients=CLIENTS, driver_ports=driver_ports, server_ports=server_ports)
                self.assertEqual(driver_ports, sorted(c.getsockname()[1] for c in held[::2]))
                return admitted
            finally:
                for one in held:
                    one.close()

    def test_every_connection_is_bound_without_recording_credentials(self):
        admitted = self.observe()
        self.assertEqual(admitted["connections"], CLIENTS)
        self.assertEqual({h["status"] for h in admitted["handshakes"]}, {"101"})
        self.assertNotIn(self.SECRET, json.dumps(admitted))

    def test_missing_or_wrong_evidence_is_refused(self):
        for name, kwargs, pattern in (
            ("unconfirmed", dict(confirmed="false"), r"'confirmed': \['false'\]"),
            ("ambiguous", dict(confirmed="true&confirmed=false"), r"'confirmed': \['true', 'false'\]"),
            ("other protocol", dict(answer="v1.bsatn.spacetimedb"), "negotiated_protocol"),
            ("another request's answer", dict(accept="AAAA"), "accept_ok"),
            ("opened before capture", dict(skip=1), "observed 3 measured handshakes, need 4"),
            ("reconnected", dict(extra=1), "observed 5 measured handshakes, need 4"),
        ):
            with self.subTest(case=name), self.assertRaisesRegex(stdb.Refused, pattern):
                self.observe(**kwargs)

    def test_handshakes_of_other_sockets_are_refused(self):
        seen = [handshake(p) for p in range(40000, 40000 + CLIENTS)]
        ours, other = [h["client_port"] for h in seen], [50000, *range(40001, 40000 + CLIENTS)]
        for driver_ports, server_ports, pattern in ((other, ours, "timed driver"), (ours, other, "attested server")):
            with self.assertRaisesRegex(stdb.Refused, pattern):
                stdb.admit_measured_transport(seen, clients=CLIENTS, driver_ports=driver_ports, server_ports=server_ports)


class MatchedReportTests(unittest.TestCase):
    def cell(self, arm, tps, start, **changes):
        balances = {"checksum": "ab"}
        row = {"sdk_mode": "native-rust", "arm": arm, "inflight": "40", "tps": tps, "p99_ms": 10.0, "start_ms": start,
               "accounts": 100_000, "alpha": 0, "clients": 1, "seconds": 60, "warmup": 10, "place_cpus": "0-3",
               "driver_cpus": "16-31", "device": "nvme0n1", "placement": {"server": {"memory_max": 2 << 30}},
               "memory_policy": {"mode": "qualification"}, "driver_sha256": arm, "place_sha256": None, "failed": 0, "failures": [{}],
               "warmup_failures": [{}], "ack_checksum": "ab", "balances": balances,
               "reopen": {"ok": True, "totals": dict(balances)}}
        if arm == "spacetimedb":
            row["measured_transport"] = {"confirmed_reads": True, "handshakes": [handshake(40000)]}
        else:
            row["wire"] = {"starts": {report.STARTS[arm]: 5}}
        return {**row, **changes}

    def test_scores_send_once_only_and_reports_recovery_as_a_hirsel_cost(self):
        rows = [self.cell("send-once", 90.0, 1), self.cell("spacetimedb", 100.0, 2), self.cell("spacetimedb", 200.0, 3),
                self.cell("send-once", 180.0, 4), self.cell("recovered", 27.0, 5)]
        group = report.compare(rows)["40"]
        self.assertEqual(group["order"], ["send-once", "spacetimedb", "spacetimedb", "send-once", "recovered"])
        self.assertAlmostEqual(group["send_once_over_spacetimedb"]["tps"], 135 / 150)
        self.assertEqual(group["send_once_over_spacetimedb"]["pairs"], [0.9, 0.9])
        self.assertAlmostEqual(group["recovered_over_send_once"]["tps"], 0.2)
        self.assertNotIn("send_once_over_spacetimedb", report.compare(
            [self.cell("recovered", 27.0, 1)])["40"])

    def test_refuses_rows_that_do_not_match(self):
        for name, changes, pattern in (
            ("memory limit", {"placement": {"server": {"memory_max": 4 << 30}}}, "placement is"),
            ("policy", {"memory_policy": {"mode": "diagnostic"}}, "memory_policy is"),
            ("window", {"seconds": 30}, "seconds is"),
            ("depth", {"inflight": "off"}, "1 send-once cells against 0"),
            ("failed transfer", {"failed": 1, "failures": [{"timed out": 1}]}, "failed transfers"),
            ("inexact accounts", {"ack_checksum": "cd"}, "do not reproduce"),
            ("no account oracle", {"ack_checksum": None}, "do not reproduce"),
            ("lost on reopen", {"reopen": {"ok": True, "totals": {"checksum": "cd"}}}, "reopen"),
            ("unobserved transport", {"measured_transport": None}, "no confirmed-read handshake"),
        ):
            with self.subTest(case=name), self.assertRaisesRegex(report.Incomparable, pattern):
                report.compare([self.cell("send-once", 90.0, 1), self.cell("spacetimedb", 100.0, 2, **changes)])
        with self.assertRaisesRegex(report.Incomparable, "sent"):
            report.compare([self.cell("send-once", 90.0, 1, wire={"starts": {"NumberedStart": 5}}),
                            self.cell("spacetimedb", 100.0, 2)])


if __name__ == "__main__":
    unittest.main()
