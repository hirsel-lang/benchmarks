#!/usr/bin/env python3
"""Class-level bug proofing tests for Sounding #4 P1 parity & qualification gates."""

from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent


class TestPublicBenchmarksParity(unittest.TestCase):
    def test_http_workflow_does_not_skip_axum(self) -> None:
        wf = (ROOT / ".github/workflows/http.yml").read_text()
        self.assertNotIn("--no-axum", wf)
        self.assertIn("target/http-bench check", wf)

    def test_http_judge_enforces_open_loop_70pct_cpu_and_load1(self) -> None:
        judge = (ROOT / "http/tool/judge.hirsel").read_text()
        self.assertIn("GENERATOR_CPU_LIMIT_PERCENT: u64 = 70", judge)
        self.assertIn("LOAD1_LIMIT_CENTI: u64 = 25", judge)
        self.assertIn("if r.rate == 0", judge)
        self.assertIn("load1_exceeds_limit", judge)

        measure = (ROOT / "http/tool/measure.hirsel").read_text()
        self.assertIn("load1_exceeds_limit(machine_load)", measure)
        self.assertIn("port_of(s, at.port)", measure)
        self.assertNotIn("h2load(h, r.protocol, r.test, at.port,", measure)

    def test_radix_retriever_enforces_load1_under_0_25(self) -> None:
        src = (ROOT / "radix-retriever/tool/main.hirsel").read_text()
        self.assertIn("LOAD1_LIMIT_CENTI: u64 = 25", src)
        self.assertIn("host_load1(h)", src)
        self.assertIn("load1_before", src)

    def test_invalid_committed_baselines_deleted(self) -> None:
        deleted = [
            ROOT / "radix-retriever/results/i9-13900/results-u32.json",
            ROOT / "radix-retriever/results/i9-13900/results-u64.json",
            ROOT / "radix-retriever/results/i9-13900/rust-paired.json",
            ROOT / "twelve-dollar-server/results/comparison/runs.json",
        ]
        for path in deleted:
            self.assertFalse(path.exists(), f"stale/invalid baseline must be deleted: {path}")

    def test_twelve_dollar_receipt_jq_enforces_load1_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = pathlib.Path(tmp)
            pins = t / "pins.json"
            k6 = t / "k6.json"
            srv = t / "server.json"
            tc = t / "toolchain.sha256"
            pins.write_text(
                json.dumps(
                    {
                        "hirsel": {"release": "0.6.0", "commit": "abc", "url": "https://x", "sha256": "0" * 64},
                        "challenge": {"commit": "def"},
                        "k6": {"version": "0.50", "url": "https://y", "sha256": "1" * 64},
                    }
                )
            )
            k6.write_text(
                json.dumps(
                    {
                        "metrics": {
                            "http_req_duration": {"p(95)": 10.0, "p(99)": 20.0, "max": 50.0},
                            "http_req_failed": {"value": 0.0},
                            "http_reqs": {"count": 1000, "rate": 200.0},
                        }
                    }
                )
            )
            srv.write_text(
                json.dumps(
                    {
                        "ActiveState": "active",
                        "CPUUsageNSec": 1000000,
                        "MemoryPeak": 1024,
                        "user_usec": 500,
                        "system_usec": 100,
                        "connections_peak": 10,
                    }
                )
            )
            tc.write_text("a" * 64 + "\n")

            def eval_load1(load1_val: float) -> dict:
                proc = subprocess.run(
                    [
                        "jq",
                        "-n",
                        "-f",
                        str(ROOT / "twelve-dollar-server/receipt.jq"),
                        "--slurpfile", "pins", str(pins),
                        "--slurpfile", "k6", str(k6),
                        "--slurpfile", "server", str(srv),
                        "--argjson", "raw", "[]",
                        "--argjson", "status", "0",
                        "--argjson", "users", "2500",
                        "--arg", "ramp", "60s",
                        "--arg", "hold", "5m",
                        "--arg", "server_cpu", "0",
                        "--arg", "load_cpus", "1-3",
                        "--argjson", "load1", str(load1_val),
                        "--arg", "cpu", "TestCPU",
                        "--argjson", "cpus", "4",
                        "--arg", "kernel", "6.8",
                        "--argjson", "memory", "8589934592",
                        "--arg", "storage", "ext4",
                        "--arg", "commit", "deadbeef",
                        "--argjson", "dirty", "false",
                        "--arg", "now", "2026-12-25T00:00:00Z",
                        "--arg", "sqlite_commit", "cafebabe",
                        "--arg", "server_sha256", "b" * 64,
                        "--rawfile", "toolchain", str(tc),
                        "--arg", "pinned_toolchain", "a" * 64,
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                return json.loads(proc.stdout)

            ok = eval_load1(0.24)
            self.assertTrue(ok["qualified"], f"0.24 should qualify, refusals={ok['refusals']}")

            at_limit = eval_load1(0.25)
            self.assertFalse(at_limit["qualified"])
            self.assertTrue(any("host_load1_before" in r for r in at_limit["refusals"]))

            high = eval_load1(11.67)
            self.assertFalse(high["qualified"])
            self.assertTrue(any("host_load1_before" in r for r in high["refusals"]))


if __name__ == "__main__":
    unittest.main()
