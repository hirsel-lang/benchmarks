#!/usr/bin/env python3
"""Class-level bug proofing tests for Sounding #4 P0 #3 + P1 Rust-peer parity."""

from __future__ import annotations

import importlib.util
import pathlib
import re
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestLoad1Gate(unittest.TestCase):
    def test_parquet_runner_enforces_load1_under_0_25(self) -> None:
        mod = load_module("parquet_run", ROOT / "parquet-bench/tools/run.py")
        self.assertEqual(mod.LOAD_GATE, 0.25)

        base_ident = {
            "host": "bazelbox-05",
            "binaries": {},
            "loadavg_start": [0.24, 0.10, 0.05],
        }
        self.assertEqual(mod.refusals(base_ident), [])

        at_limit = dict(base_ident, loadavg_start=[0.25, 0.10, 0.05])
        self.assertTrue(any("load" in r.lower() for r in mod.refusals(at_limit)))

        high = dict(base_ident, loadavg_start=[11.67, 8.00, 4.00])
        self.assertTrue(any("load" in r.lower() for r in mod.refusals(high)))

    def test_speedtest_qualify_enforces_load1_under_0_25(self) -> None:
        mod = load_module("speedtest_run", ROOT / "speedtest/run.py")
        self.assertEqual(mod.LOAD_GATE, 0.25)

        def make_doc(load1_before: float, sample_load1: float = 0.10) -> dict:
            return {
                "refusals": [],
                "timing_boundary": mod.TIMING_BOUNDARY,
                "profile": "full",
                "selection": {"kind": "complete"},
                "host": {"load1_before": load1_before},
                "subjects": [],
                "tasks": [
                    {
                        "group": "G",
                        "id": "T",
                        "results": {
                            "rust": {
                                "status": "pass",
                                "output_verified": True,
                                "refusal_reason": "",
                                "samples": [{"round": 1, "load1": sample_load1}],
                            }
                        },
                    }
                ],
                "rounds": {"measured": 3, "order": "alternating"},
            }

        ok_doc = make_doc(0.24, 0.20)
        mod.qualify(ok_doc)
        self.assertFalse(any("load1" in r for r in ok_doc["refusals"]))

        at_limit = make_doc(0.25, 0.10)
        mod.qualify(at_limit)
        self.assertTrue(any("load1_before" in r for r in at_limit["refusals"]))

        high = make_doc(11.67, 0.10)
        mod.qualify(high)
        self.assertTrue(any("load1_before" in r for r in high["refusals"]))

        noisy_sample = make_doc(0.10, 0.25)
        mod.qualify(noisy_sample)
        self.assertTrue(any("round 1 load1 0.25" in r for r in noisy_sample["refusals"]))

    def test_store_bench_load_gate_and_homogeneous_cpus(self) -> None:
        mod = load_module("store_run", ROOT / "store-bench/tools/run.py")
        self.assertEqual(mod.LOAD_GATE, 0.25)
        self.assertEqual(mod.NOISY_LOAD, 0.25)

        src = (ROOT / "store-bench/tools/run.py").read_text()
        self.assertNotIn('default="0-7,16-23"', src)
        self.assertIn("default_cpus()", src)

        with tempfile.TemporaryDirectory() as tmp:
            pcore_file = pathlib.Path(tmp) / "pcores"
            pcore_file.write_text("0-15\n")
            cpus = mod.default_cpus(max_cpus=16, pcore_path=pcore_file, allowed=list(range(24)))
            self.assertEqual(cpus, "0-15")


class TestCoreStdZstdTimedRegion(unittest.TestCase):
    def test_hirsel_zstd_no_assert_inside_timed_region(self) -> None:
        src = (ROOT / "bench/core-std/hirsel/live.hirsel").read_text()
        m = re.search(
            r"fn decode\b.*?let start = support\.start\(mut g\)(.*?)support\.stop_live\(mut g, start\)(.*?)(?=\npub fn |\nfn |\Z)",
            src,
            re.S,
        )
        self.assertIsNotNone(m, "could not locate live.hirsel decode timed region")
        timed_body, post_body = m.group(1), m.group(2)
        self.assertNotIn("assert(dst == input)", timed_body)
        self.assertNotIn("dst == input", timed_body)
        self.assertIn("assert(dst == input)", post_body)

    def test_reference_c_zstd_no_memcmp_inside_timed_region(self) -> None:
        src = (ROOT / "bench/core-std/reference.c").read_text()
        m = re.search(
            r'else if \(is\(j, "zstd"\)\).*?start\(\);(.*?)stop\(\);(.*?)(?=\n    \} else \{)',
            src,
            re.S,
        )
        self.assertIsNotNone(m, "could not locate reference.c zstd timed region")
        timed_body, post_body = m.group(1), m.group(2)
        self.assertNotIn("memcmp", timed_body)
        self.assertIn("memcmp", post_body)


class TestParquetRustAndPoisonedBaselines(unittest.TestCase):
    def test_parquet_rust_parallel_writer_and_no_arrow_cast(self) -> None:
        src = (ROOT / "parquet-bench/engines/rust/src/main.rs").read_text()
        self.assertNotIn("arrow_cast::", src)
        self.assertIn("ArrowRowGroupWriterFactory", src)
        self.assertIn("into_serialized_writer", src)
        self.assertIn("ArrowReaderMetadata::load", src)
        self.assertIn("new_with_metadata", src)

    def test_poisoned_2026_12_22_baselines_removed(self) -> None:
        poisoned = list((ROOT / "parquet-bench/results").glob("bazelbox-03-2026-12-22T*.json"))
        self.assertEqual(poisoned, [])


class TestStoreBenchParity(unittest.TestCase):
    def test_sqlite_1gib_cache_parity(self) -> None:
        src = (ROOT / "store-bench/engines/redb-compare/src/main.rs").read_text()
        self.assertNotIn("cache / 32", src)
        self.assertIn("fn sqlite_cache_kib", src)
        self.assertIn("cache_bytes / 1024", src)

    def test_oltp_read_only_transactions(self) -> None:
        peers = (ROOT / "store-bench/engines/oltp/src/peers.rs").read_text()
        tatp = (ROOT / "store-bench/engines/oltp/src/tatp.rs").read_text()
        main = (ROOT / "store-bench/engines/oltp/src/main.rs").read_text()
        self.assertIn("trait ReadTransaction", peers)
        self.assertIn("fn read_transaction", peers)
        self.assertIn("TransactionBehavior::Deferred", peers)
        self.assertIn("begin_read", peers)
        self.assertIn("read_txn", peers)
        self.assertIn("snapshot()", peers)
        self.assertIn("read_only(true)", peers)
        self.assertIn("pub fn is_read_only", tatp)
        self.assertIn("read_transaction", main)

    def test_keynote_judge_no_hirsel_durability_bypass(self) -> None:
        src = (ROOT / "tools/judge/keynote.hirsel").read_text()
        self.assertNotRegex(src, r'starts_with\(engine,\s*"hirsel"\)\s*\{\s*return\s+true')
        self.assertIn("const LOAD1_LIMIT: f64 = 0.25", src)


class TestSpeedtestAndLangarenaParity(unittest.TestCase):
    def test_speedtest_matched_parity_arm_and_stale_results_deleted(self) -> None:
        self.assertFalse((ROOT / "speedtest/results.json").exists())
        run_src = (ROOT / "speedtest/run.py").read_text()
        self.assertIn("rust-parity", run_src)
        self.assertIn("target-cpu=x86-64-v2", run_src)
        self.assertIn("overflow-checks=true", run_src)
        self.assertIn("matched-parity", run_src)
        self.assertIn("native-ceiling", run_src)

        speedtest_dir = str(ROOT / "speedtest")
        old_run = sys.modules.pop("run", None)
        sys.path.insert(0, speedtest_dir)
        try:
            ctrl = load_module("speedtest_controls", ROOT / "speedtest/controls.py")
            with tempfile.TemporaryDirectory() as tmp:
                p = pathlib.Path(tmp)
                cmd = ctrl.build_command("rust", "hirsel", p / "src.rs", p)
                joined = " ".join(str(x) for x in cmd)
                self.assertIn("incremental=", joined)
                self.assertNotIn("lto=fat", joined)
        finally:
            sys.path.remove(speedtest_dir)
            sys.modules.pop("run", None)
            if old_run is not None:
                sys.modules["run"] = old_run

    def test_langarena_multicore_affinity_and_rust_arms(self) -> None:
        mod = load_module("langarena_portable", ROOT / "langarena/portable.py")
        self.assertEqual(mod.task_threads("Matmul::T4"), 4)
        self.assertEqual(mod.task_threads("Matmul::T8"), 8)
        self.assertEqual(mod.task_threads("Matmul::T16"), 16)
        self.assertEqual(mod.task_threads("Nbody"), 1)

        with tempfile.TemporaryDirectory() as tmp:
            pcore_file = pathlib.Path(tmp) / "pcores"
            pcore_file.write_text("0-15\n")
            allowed = list(range(16))
            self.assertEqual(len(mod.select_cpus(4, pcore_path=pcore_file, allowed=allowed)), 4)
            self.assertEqual(len(mod.select_cpus(8, pcore_path=pcore_file, allowed=allowed)), 8)
            self.assertEqual(len(mod.select_cpus(16, pcore_path=pcore_file, allowed=allowed)), 16)
            t8 = mod.task_cpus("Matmul::T8", pcore_path=pcore_file, allowed=allowed)
            self.assertEqual(len(t8), 8)
            self.assertEqual(len(set(t8)), 8)

        src = (ROOT / "langarena/portable.py").read_text()
        self.assertIn("rust-crates", src)
        self.assertIn("rust-matched", src)
        self.assertIn("simd-crates", src)
        self.assertIn("matched-std", src)


if __name__ == "__main__":
    unittest.main()
