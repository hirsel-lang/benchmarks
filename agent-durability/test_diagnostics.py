import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from matrix import LASH_STRICT, cell_trace, add_completions, cells, key, smoke_cells
from scoreboard import diagnostics
from store_image import FRAME_HEADER, inventory, manifest_fields

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("lash_driver", ROOT / "lash-driver/run.py")
lash_driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lash_driver)


def frame(tag, payload):
    return FRAME_HEADER.pack(tag, 1, len(payload), 0) + payload


def header(role, family=0):
    return frame(1, struct.pack("<8sIBBB41x", b"HIRSTORE", 25, role, 0, family))


class DiagnosticsTests(unittest.TestCase):
    def test_inventory_decodes_checkpoint_and_pack_classes(self):
        manifest = bytearray(383)
        struct.pack_into("<Q", manifest, 0, 3)
        struct.pack_into("<QQ", manifest, 48, 9, 8)
        struct.pack_into("<IIH4sIQQ", manifest, 220, 1, 0, 4, b"main", 0, 0, 240)
        raw = header(1) + frame(0x31, manifest)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, contents in {
                "MANIFEST.a": raw, "MANIFEST.b": raw, "j-9": header(2), "j-9.end": header(4),
                "p-11": header(3, 0), "p-12": header(3, 1), "p-13": header(3, 2), "LOCK": b"",
            }.items():
                (root / name).write_bytes(contents)
            info = inventory(root)
        self.assertEqual((info["first_live"], info["prev_first"], info["checkpoint_version"]), (9, 8, 240))
        self.assertEqual(info["file_families"]["manifest"], {"count": 2, "bytes": len(raw) * 2})
        for family in ("page_pack", "blob_pack", "inventory_pack", "journal", "journal_end"):
            self.assertEqual(info["file_families"][family], {"count": 1, "bytes": 72})

    def test_indexed_manifest_reads_main_after_checkpoint_envelope(self):
        manifest = bytearray(439)
        struct.pack_into("<QQ", manifest, 48, 9, 8)
        struct.pack_into("<IQQI32s", manifest, 220, 0x58444943, 13, 4096, 48, b"x" * 32)
        struct.pack_into("<IIH4sIQQ", manifest, 276, 1, 0, 4, b"main", 0, 0, 241)
        info = manifest_fields(header(1) + frame(0x31, manifest))
        self.assertEqual(info["checkpoint_version"], 241)
        self.assertEqual(info["checkpoint_index_pack"], 13)

    def test_resume_uses_open_return_snapshot_and_original_scoring_interval(self):
        r = lash_driver.Reopen()
        r.closed_unix_ms = 9_000
        r.open_unix_ms = 80_000
        r.times = dict(open_start=1_000, open_return=2_000, bind_start=2_300, first_request=3_000)
        r.samples = {
            "before-open": dict(read_bytes=100, write_bytes=60, rchar=10),
            "open-return": dict(read_bytes=120, write_bytes=60, rchar=41),
            "model": dict(read_bytes=120, write_bytes=68, rchar=42),
        }
        r.deadlines["tool"] = [79_999, 80_000, 80_001]
        report = r.report()
        self.assertEqual(report["image_age_ms"], 71_000)
        self.assertEqual(report["io_at_open_return"], dict(read_bytes=20, write_bytes=0, rchar=30))
        self.assertEqual(report["io_at_first_request"], dict(read_bytes=20, write_bytes=8, rchar=30))
        self.assertEqual(report["first_request_ms"], 0.0017)
        self.assertEqual(report["pending_deadlines"]["tool"],
                         dict(pending=3, due=2, earliest_unix_ms=79_999, latest_unix_ms=80_001))
        self.assertEqual(report["pending_deadlines"]["model"]["pending"], 0)

    def test_only_the_diagnostic_twin_attaches_completions(self):
        programs = []

        @contextmanager
        def capture(folder, program):
            programs.append(program.read_text())
            yield {}

        with tempfile.TemporaryDirectory() as tmp, patch("matrix.tracer", capture):
            trace = Path(tmp) / "parity.bt"
            trace.write_text("parity")
            for mode in ("run", "completions"):
                with cell_trace(dict(mode=mode, arm=LASH_STRICT), Path(tmp), trace):
                    pass
        self.assertEqual(programs, ["parity", "parity\n" + (ROOT / "completions.bt").read_text()])

    def test_completion_bytes_leave_parity_counter_intact(self):
        row = dict(mode="run", log_write_bytes=95)
        add_completions(row, {"@log": 95, "@ring_write_bytes": 60, "@ring_writes": 2,
                              "@vfs_write_bytes": 10, "@vfs_writes": 1, "@vfs_read_bytes": 40})
        self.assertEqual(row["log_write_bytes"], 95)
        self.assertEqual(row["completed_write_bytes"], 70)
        self.assertEqual(row["rw_verify_write_excess_bytes"], 25)
        self.assertEqual(row["completed_read_bytes"], 40)

    def test_matrix_retains_original_order_and_adds_matched_reopens(self):
        plan = list(cells())
        self.assertEqual(len(plan), len(set(plan)))
        self.assertEqual([c for c in plan if c[2] not in ("resume-fresh", "resume-aged", "completions")],
                         list(cells(diagnostics=False)))
        twins = [(w, n, "run", r, a) for w, n, m, r, a in plan if m == "completions"]
        self.assertEqual(twins, [c for c in plan if c[2] == "run" and c[4] == LASH_STRICT])
        for wl, n, mode, r, arm in plan:
            if mode != "resume-fresh":
                continue
            self.assertEqual((r, arm), (1, LASH_STRICT))
            self.assertEqual(plan[plan.index((wl, n, mode, r, arm)) - 1], (wl, n, "run", 1, arm))
            self.assertLess(plan.index((wl, n, "resume", 3, arm)), plan.index((wl, n, "resume-aged", r, arm)))

    def test_smoke_receipt_renders_all_modes(self):
        path = ROOT / "smoke-results.jsonl"
        rows = list(map(json.loads, path.read_text().splitlines()))
        self.assertEqual(list(map(key, rows)), list(smoke_cells()))
        self.assertFalse(any(row.get("dnf") for row in rows))
        run = rows[1]
        self.assertGreater(run["ring_write_bytes"], 0)
        self.assertEqual(run["log_write_bytes"], run["completed_write_bytes"] + run["rw_verify_write_excess_bytes"])
        fresh, original, aged = rows[2:]
        self.assertTrue(all(row["image"] == run["image"] for row in (fresh, original, aged)))
        fresh_deadlines = fresh["cold_reopen"]["pending_deadlines"]
        self.assertEqual(fresh_deadlines["tool"]["due"], 0)
        self.assertEqual(fresh_deadlines["model"]["pending"], 20)
        self.assertEqual(fresh_deadlines["summary"]["pending"], 1)
        self.assertEqual(sum(f["bytes"] for f in run["image"]["file_families"].values()),
                         run["disk_bytes_after_close"])
        self.assertEqual(aged["cold_reopen"]["pending_deadlines"]["tool"]["due"], 10)
        self.assertGreaterEqual(aged["cold_reopen"]["image_age_ms"], aged["minimum_image_age_ms"])
        for row in (fresh, original, aged):
            cold = row["cold_reopen"]
            self.assertEqual(cold["io_at_first_request"]["read_bytes"], row["resume_read_bytes"])
            self.assertGreater(cold["io_at_open_return"]["rchar"], 0)
            for report in (cold, row["warm_reopen"]):
                times = report["timestamps_mono_ns"]
                stamps = [times[k] for k in ("open_start", "open_return", "bind_start", "bind_return",
                                              "ready", "first_request")]
                self.assertEqual(stamps, sorted(stamps))
                versions = report["commit_versions"]
                self.assertGreater(versions["after_turn"], versions["opened"])
        board = diagnostics(rows, "Smoke")
        for heading in ("Fresh cold resume", "Original cold resume", "Aged cold resume",
                        "rw_verify_area B", "VFS write B", "Ring write B", "Read B at open return"):
            self.assertIn(heading, board)
