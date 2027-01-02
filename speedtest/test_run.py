#!/usr/bin/env python3
"""Output checks of the runner that the validator never sees (it reads full-profile files only)."""
import json
import shutil
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run  # noqa: E402

# Upstream pidigits/27_out, and the same digits with the short last line neither padded nor
# labelled, as upstream's Python program prints them (bg.py SMALL_CHECK_FAILS).
PADDED = b"3141592653\t:10\n5897932384\t:20\n6264338   \t:27\n"
UNPADDED = b"3141592653\t:10\n5897932384\t:20\n6264338"


class QuietStart(unittest.TestCase):
    def test_only_admit_quiet_windows_after_build_or_resume(self):
        for before in (0.0, 0.249, 0.25, 1.0, 20.0):
            for after in (0.1, 0.25, 0.5):
                with self.subTest(before=before, after=after), patch.object(
                    run.os, "getloadavg", side_effect=[(before,), (after,)]
                ), patch.object(run.sp, "run") as sample:
                    if min(before, after) >= run.LOAD_GATE:
                        with self.assertRaises(RuntimeError):
                            run.start_load(True)
                    else:
                        self.assertEqual(run.start_load(True), before if before < run.LOAD_GATE else after)
                    self.assertEqual(sample.call_count, int(before >= run.LOAD_GATE))


class PidigitsDiscrepancy(unittest.TestCase):
    def setUp(self):
        self.task = next(t for t in run.catalog_tasks("oracle")
                         if (t["group"], t["id"]) == (run.GAME, "pidigits"))
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def verify(self, data, sid):
        path = self.tmp / "out"
        path.write_bytes(data)
        return run.verify(self.task, path, sid)

    def test_only_python_and_only_the_exact_unpadded_bytes_are_excused(self):
        self.assertEqual(self.verify(PADDED, "python")["output_sha256"],
                         self.task["expected_sha256"])
        self.assertIn("known_discrepancy", self.verify(UNPADDED, "python"))
        for data, sid in ((UNPADDED, "c"), (UNPADDED, "hirsel-llvm"),
                          (UNPADDED + b"\n", "python"), (UNPADDED[:-1], "python")):
            with self.subTest(sid=sid, data=data[-8:]), self.assertRaises(ValueError):
                self.verify(data, sid)

    def test_the_full_profile_excuses_nothing(self):
        full = next(t for t in run.catalog_tasks("full")
                    if (t["group"], t["id"]) == (run.GAME, "pidigits"))
        self.assertNotIn("known_discrepancy", full)


class TimingTrust(unittest.TestCase):
    def test_archive_cannot_seed_or_become_the_current_baseline(self):
        old = json.loads(run.ARCHIVE.read_text())
        self.assertNotIn("timing_boundary", old)
        self.assertFalse(run.judge(old)["green"])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "baseline.json"
            with self.assertRaisesRegex(ValueError, "process_launch"):
                run.save_peer_baseline(out, old)
            self.assertFalse(out.exists())

    def test_archive_path_is_reserved_for_all_inputs_and_outputs(self):
        for option in ("--out", "--checkpoint", "--save-peer-baseline", "--peer-baseline"):
            argv = ["run.py", "--profile", "full", option, str(run.ARCHIVE)]
            with self.subTest(option=option), patch.object(sys, "argv", argv), \
                    patch("sys.stderr"), self.assertRaises(SystemExit) as exc:
                run.options()
            self.assertEqual(exc.exception.code, 2)
        with patch.object(sys, "argv", ["run.py", "--profile", "full"]):
            args, _ = run.options()
            self.assertEqual(args.out, HERE / "results/live/results.json")

    def test_clang_is_live_in_both_groups_only_for_the_three_way_run(self):
        self.assertEqual(run.groups_of(run.CLANG), (run.GAME,))
        self.assertEqual(run.groups_of(run.CLANG, trio=True), (run.GAME, run.BENCH))
        self.assertIn("-O3", run.CLANG_BENCH)
        self.assertIn("-O3", run.C_FLAGS)
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "bench.c"
            src.write_text('constexpr int PRIMES_LIMIT = 8000000;\nint main() {\n'
                           '    double t;\n    long long r;\n'
                           '    report("primes", r, now() - t);\n'
                           '    report("fib", r, now() - t);\n}\n')
            task = dict(id="primes", parameters={"PRIMES_LIMIT": 10000})
            selected = run.bench_source(src, task, Path(tmp)).read_text()
            self.assertIn("PRIMES_LIMIT = 10000;", selected)
            self.assertIn('report("primes"', selected)
            self.assertNotIn('report("fib"', selected)

    def test_trio_keeps_reduced_work_in_seven_only(self):
        tasks = run.catalog_tasks("full")
        for task in tasks:
            task["results"] = {run.DIRECT: {"median_ms": 128 if task["id"] == "fib" else 1},
                               "rust": {"median_ms": 1}, run.CLANG: {"median_ms": 2}}
        report = run.comparison(dict(tasks=tasks))
        for peer, ratio in (("rust", 1), (run.CLANG, 0.5)):
            self.assertAlmostEqual(report[peer][run.GAME], ratio)
            self.assertAlmostEqual(report[peer][run.BENCH], 2 * ratio)
            self.assertAlmostEqual(report[peer]["without_fib_diagnostic"], ratio)

    def test_release_identity_is_not_a_renamed_backend(self):
        direct = dict(id=run.DIRECT, backend="direct", flags=run.DIRECT_FLAGS)
        self.assertTrue(run.live_direct([direct]))
        for old in ("llvm", "cranelift"):
            with self.assertRaises(ValueError):
                run.subject("hirsel-" + old, None, None)
            self.assertFalse(run.live_direct([dict(direct, backend=old)]))
            self.assertFalse(run.live_direct([dict(direct, flags=["--release", "--backend", old])]))
            self.assertFalse(run.live_direct([dict(direct, id="hirsel-" + old)]))
        self.assertFalse(run.live_direct([dict(direct, flags=run.DIRECT_FLAGS + ["--backend", "llvm"])]))

    def test_historical_competition_cannot_be_renamed_direct(self):
        historical = (HERE.parent / "tools/fixtures/speedtest-contract/valid-8peer.json").read_text()
        renamed = json.loads(historical.replace("hirsel-llvm", run.DIRECT))
        self.assertFalse(run.judge(renamed)["green"])

    def test_direct_flags_match_the_native_judge(self):
        doc = json.loads((HERE.parent / "tools/fixtures/speedtest-results.json").read_text())
        subject = doc["subjects"][0]
        subject.update(id=run.DIRECT, backend="direct")
        flags = run.DIRECT_FLAGS
        self.assertEqual(flags, ["--frozen", "--offline"])
        for args, accepted in (
                (flags, True), (flags + ["--package-store", "/store"], True),
                (flags[1:], False), (flags[::-1], False), (["--release", *flags], False),
                (flags + ["--backend", "llvm"], False),
                (flags + ["--package-store", ""], False),
                (flags + ["--package-store", 42], False)):
            with self.subTest(args=args):
                subject["flags"] = args
                self.assertEqual(run.live_direct([subject]), accepted)
                report = run.judge(doc)
                self.assertEqual(report["summary"]["trend"]["competition"] is not None, accepted)
                self.assertFalse(report["green"])

    def test_complete_comparison_requires_both_pinned_groups(self):
        tasks = run.catalog_tasks("full")
        doc = dict(selection={"kind": "complete"}, tasks=tasks)
        self.assertTrue(run.complete_tasks(doc))
        for group in (run.BENCH, run.GAME):
            rows = tasks.copy()
            rows.remove(next(t for t in rows if t["group"] == group))
            self.assertFalse(run.complete_tasks(dict(doc, tasks=rows)))
            self.assertFalse(run.complete_tasks(dict(doc, tasks=rows + [rows[-1]])))


    def test_anomalous_fib_is_not_a_comparison(self):
        rows = {sid: dict(status="pass", median_ms=ms) for sid, ms in
                (("rust", 1801.92), ("vx", 14.31), ("hirsel-llvm", 7735.49))}
        run.finish(dict(group=run.BENCH, id="fib", input_spec={"args": ["43"]}, results=rows))
        self.assertEqual(rows["vx"]["status"], "optimization_anomaly")
        self.assertIsNone(rows["hirsel-llvm"]["ratio_vs_vx"])
        self.assertIsNotNone(rows["hirsel-llvm"]["ratio_vs_rust"])

    def test_wrong_boundary_is_refused_and_historical_anomaly_is_flagged(self):
        doc = json.loads((HERE.parent / "tools/fixtures/speedtest-contract/historical-2peer.json").read_text())
        verdict = run.judge(doc)
        self.assertIn("fib(43)", verdict["summary"]["warnings"][0])
        fib = [row for row in verdict["rows"] if row["case"] == "benchlang/fib"]
        self.assertTrue(fib)
        self.assertTrue(all(row["ratio_vs_vx"] is None for row in fib))
        for score in verdict["summary"]["groups"]["benchlang"]["scores"].values():
            self.assertIsNone(score["geomean_ratio_vs_vx"])
        for boundary in ("in_process", None):
            doc["timing_boundary"] = boundary
            self.assertFalse(run.judge(doc)["green"])


class PeerBaselineRoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_save_and_load_peer_baseline_refuses_host_or_toolchain_drift(self):
        import argparse
        fixture = json.loads((HERE.parent / "tools/fixtures/speedtest-contract/valid-8peer.json").read_text())
        out = self.tmp / "peer-baseline.json"
        saved = run.save_peer_baseline(out, fixture, "a" * 64)
        self.assertEqual(saved["schema"], run.PEER_BASELINE_SCHEMA)
        self.assertTrue(all(not s["id"].startswith("hirsel-") for s in saved["subjects"]))
        args = argparse.Namespace(profile="full", warmup=fixture["rounds"]["warmup"],
                                  rounds=fixture["rounds"]["measured"],
                                  order=fixture["rounds"]["order"])
        loaded, sha = run.load_peer_baseline(out, args, fixture["host"], fixture["subjects"])
        self.assertEqual(loaded["competition"], saved["competition"])
        self.assertEqual(len(sha), 64)
        # Host kernel drift must refuse.
        drifted_host = dict(fixture["host"], kernel="9.9.9-drifted")
        with self.assertRaisesRegex(ValueError, "host.kernel differs"):
            run.load_peer_baseline(out, args, drifted_host, fixture["subjects"])
        # Peer binary digest drift must refuse.
        drifted_subjects = json.loads(json.dumps(fixture["subjects"]))
        next(s for s in drifted_subjects if s["id"] == "c")["binary_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "peer c binary_sha256 drifted"):
            run.load_peer_baseline(out, args, fixture["host"], drifted_subjects)
        changed = json.loads(json.dumps(fixture["subjects"]))
        next(s for s in changed if s["id"] == "c")["flags"] = ["-O0"]
        with self.assertRaisesRegex(ValueError, "peer c flags drifted"):
            run.load_peer_baseline(out, args, fixture["host"], changed)


if __name__ == "__main__":
    unittest.main()
