"""Deterministic unit and dry-run tests for Keynote2 R4 diagnostic harness support."""

import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import keynote2_policy as policy_mod
import keynote2_r4 as r4
import keynote2_run as k2
import keynote2_split as split
import keynote2_stdb as stdb

SUITE = Path(__file__).resolve().parents[1]
TOOLS = SUITE / "tools"
PATCHES = SUITE / "engines/keynote2/patches"
BACKEND_PATCH = SUITE / "engines/keynote2/backend-queues.patch"
K2_BUILD_NODE_MODULES = Path("/tmp/store-bench-build/keynote2/node_modules")


def make_hirsel_receipt(proc_idx, proc_count, clients, *, op_seed=r4.DEFAULT_OP_SEED,
                        recovery="recovered", refill_mode="stock", dup_client=False,
                        dup_inst=False, unactivated=False, missing_envelope=False,
                        dup_digest=False, samples=100, completed_total=100, admitted=None,
                        failed=0, slot_mean=16.0, slot_max=32, drain_debt_rem=0,
                        end_waiting=0, max_waiting=0):
    per_proc = clients // proc_count
    offset = proc_idx * per_proc
    cids = list(range(offset, offset + per_proc))
    if dup_client and proc_idx > 0:
        cids[0] = 0
    workers = []
    for j, cid in enumerate(cids):
        workers.append({
            "client_id": cid,
            "connector": "hirsel",
            "activated": not (unactivated and j == 0),
            "state": "Connecting" if (unactivated and j == 0) else "Ready",
            "registered": True,
            "caller_id": f"caller-{cid}",
            "installation_id": "inst-dup" if dup_inst else f"inst-{cid}",
            "storage": "matched",
            "null_place": False,
            "recovery": recovery,
            "url": "ws://127.0.0.1:4110/hirsel",
            "envelope": None if missing_envelope else {
                "epoch": "1", "frame_max": 262144, "item_max": 65536, "argument_max": 65536,
            },
        })
    result = {
        "samples": samples,
        "completed_total": completed_total,
        "failed": failed,
        "failures": {},
        "warmup_failures": {},
        "registration": {
            "pid": 10000 + proc_idx,
            "process_index": proc_idx,
            "process_count": proc_count,
            "worker_offset": offset,
            "worker_count": per_proc,
            "total_workers": clients,
            "client_ids": cids,
            "op_seed": op_seed,
            "op_stream_mode": "disjoint",
            "stream_digest": "a" * 64 if dup_digest else hashlib.sha256(f"slice-{proc_idx}".encode()).hexdigest(),
            "refill_mode": refill_mode,
            "workers": workers,
        },
        "slot_occupancy": {
            "total_slots": per_proc * 40,
            "mean_occupied": slot_mean,
            "utilization": slot_mean / (per_proc * 40),
            "max_occupied": slot_max,
        },
        "drain": {
            "debt_start": 4,
            "acked_in_drain": completed_total - samples,
            "failed_in_drain": 0,
            "debt_remaining": drain_debt_rem,
            "duration_ms": 1.25,
        },
        "ws_stats": {
            "frames_sent": 100,
            "bytes_sent": 8000,
            "frames_recv": 100,
            "bytes_recv": 4000,
        },
    }
    if admitted is not None:
        result["admitted"] = admitted
        result["backlog"] = {
            "max_waiting": max_waiting,
            "end_waiting": end_waiting,
            "first_half_mean": 0.0,
            "second_half_mean": 0.0,
        }
    return {"connector": "hirsel", "result": result}


def make_stdb_receipt(proc_idx, proc_count, clients, *, op_seed=r4.DEFAULT_OP_SEED,
                      confirmed=True, dup_identity=False, refill_mode="stock"):
    per_proc = clients // proc_count
    offset = proc_idx * per_proc
    cids = list(range(offset, offset + per_proc))
    workers = [{
        "client_id": cid,
        "connector": "spacetimedb",
        "activated": True,
        "registered": True,
        "identity": "0xdeadbeef" if dup_identity else f"0x{cid + 1:064x}",
        "connection_id": f"0x{cid + 1:032x}",
        "module": stdb.DATABASE,
        "url": "ws://127.0.0.1:3300",
        "compression": "none",
        "confirmed_reads": confirmed,
        "envelope": {"compression": "none", "confirmed_reads": confirmed},
    } for cid in cids]
    return {
        "connector": "spacetimedb",
        "stdb_confirmed_reads": confirmed,
        "result": {
            "samples": 100,
            "completed_total": 100,
            "failed": 0,
            "failures": {},
            "warmup_failures": {},
            "registration": {
                "pid": 20000 + proc_idx,
                "process_index": proc_idx,
                "process_count": proc_count,
                "worker_offset": offset,
                "worker_count": per_proc,
                "total_workers": clients,
                "client_ids": cids,
                "op_seed": op_seed,
                "op_stream_mode": "disjoint",
                "stream_digest": hashlib.sha256(f"stdb-slice-{proc_idx}".encode()).hexdigest(),
                "refill_mode": refill_mode,
                "workers": workers,
            },
        },
    }


class R4PartitionAndMemoryTests(unittest.TestCase):
    def test_1_2_4_process_client_partitioning(self):
        for procs, expected_per_proc in ((1, 32), (2, 16), (4, 8)):
            with self.subTest(procs=procs):
                slices = r4.partition_workers(32, procs)
                self.assertEqual(len(slices), procs)
                all_ids = []
                for idx, sl in enumerate(slices):
                    self.assertEqual(sl["process_index"], idx)
                    self.assertEqual(sl["worker_count"], expected_per_proc)
                    self.assertEqual(sl["worker_offset"], idx * expected_per_proc)
                    self.assertEqual(len(sl["client_ids"]), expected_per_proc)
                    all_ids.extend(sl["client_ids"])
                self.assertEqual(all_ids, list(range(32)))

    def test_total_2gib_memory_cap_splitting(self):
        two_gib = 2 * 1024 ** 3
        one_gib = 1 * 1024 ** 3
        half_gib = 512 * 1024 ** 2
        self.assertEqual(r4.split_client_memory("2G", 1), (two_gib, two_gib, two_gib))
        self.assertEqual(r4.split_client_memory("2G", 2), (one_gib, one_gib, two_gib))
        self.assertEqual(r4.split_client_memory("2G", 4), (half_gib, one_gib, two_gib))
        for procs in (1, 2, 4):
            per_proc, data_limit, total = r4.split_client_memory("2G", procs)
            self.assertEqual(per_proc * procs, two_gib)
            self.assertEqual(total, two_gib)
            self.assertGreaterEqual(data_limit, one_gib)
        with self.assertRaises(ValueError):
            r4.split_client_memory("2G", 3)

    def test_schedule_partition_conserves_offered_count(self):
        for total_measured in (0, 1, 31, 32, 33, 1000, 99999):
            for procs in (1, 2, 4):
                slices = r4.partition_workers(32, procs)
                per_proc = [
                    r4.process_offered_count(total_measured, s["worker_offset"], s["worker_count"], 32)
                    for s in slices
                ]
                self.assertEqual(sum(per_proc), total_measured)
                self.assertLessEqual(max(per_proc) - min(per_proc), 32 // procs)


class R4RegistrationValidationTests(unittest.TestCase):
    def test_valid_1_2_4_hirsel_and_stdb_registrations(self):
        for procs in (1, 2, 4):
            per = 32 // procs
            h_receipts = [make_hirsel_receipt(i, procs, 32, recovery="recovered") for i in range(procs)]
            h_audits = [[{"opens": [{"path": "127.0.0.1:4110/hirsel", "protocol": "", "extensions": "",
                                     "query": {}, "count": per + 1}]}] for _ in range(procs)]
            verified = r4.validate_registrations(
                "fair", h_receipts, h_audits, expected_clients=32, expected_processes=procs,
                transfer_unrecovered=False, expected_refill_mode="stock",
            )
            self.assertTrue(verified["verified"])
            self.assertEqual(len(verified["per_process"]), procs)
            self.assertEqual(verified["queue_topology"], "default-fifo")

            s_receipts = [make_stdb_receipt(i, procs, 32) for i in range(procs)]
            s_audits = [[{"opens": [{"path": f"127.0.0.1:3300/v1/database/{stdb.DATABASE}/subscribe",
                                     "protocol": stdb.WS_PROTOCOL, "extensions": "",
                                     "query": {"compression": "None", "confirmed": "true"},
                                     "count": per + 1}]}] for _ in range(procs)]
            verified_s = r4.validate_registrations(
                "spacetimedb", s_receipts, s_audits, expected_clients=32, expected_processes=procs,
                expected_refill_mode="stock",
            )
            self.assertTrue(verified_s["verified"])
            self.assertEqual(verified_s["queue_topology"], "reducer-stream")

    def test_registration_fail_fast_checks(self):
        ok_audits = [[{"opens": [{"path": "127.0.0.1:4110/hirsel", "protocol": "", "extensions": "",
                                  "query": {}, "count": 17}]}] for _ in range(2)]
        # Duplicate client ID across processes
        r_dup_cid = [make_hirsel_receipt(0, 2, 32), make_hirsel_receipt(1, 2, 32, dup_client=True)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_dup_cid, ok_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=False)

        # Duplicate op stream digest across processes
        r_dup_digest = [make_hirsel_receipt(0, 2, 32, dup_digest=True), make_hirsel_receipt(1, 2, 32, dup_digest=True)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_dup_digest, ok_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=False)

        # Duplicate installation_id across processes
        r_dup_inst = [make_hirsel_receipt(0, 2, 32, dup_inst=True), make_hirsel_receipt(1, 2, 32, dup_inst=True)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_dup_inst, ok_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=False)

        # Unactivated worker
        r_unact = [make_hirsel_receipt(0, 2, 32), make_hirsel_receipt(1, 2, 32, unactivated=True)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_unact, ok_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=False)

        # Wrong recovery mode (send-once receiving recovered binding)
        r_wrong_rec = [make_hirsel_receipt(0, 2, 32, recovery="recovered"), make_hirsel_receipt(1, 2, 32, recovery="recovered")]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("send-once", r_wrong_rec, ok_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=True)

        # Missing envelope
        r_no_env = [make_hirsel_receipt(0, 2, 32), make_hirsel_receipt(1, 2, 32, missing_envelope=True)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_no_env, ok_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=False)

        # Missing WebSocket audit in process 1
        bad_audits = [ok_audits[0], []]
        r_ok = [make_hirsel_receipt(0, 2, 32), make_hirsel_receipt(1, 2, 32)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_ok, bad_audits, expected_clients=32, expected_processes=2, transfer_unrecovered=False)

        # Mismatched op_seed
        r_bad_seed = [make_hirsel_receipt(0, 2, 32, op_seed=123), make_hirsel_receipt(1, 2, 32, op_seed=456)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("fair", r_bad_seed, ok_audits, expected_clients=32, expected_processes=2, expected_op_seed=123, transfer_unrecovered=False)

        # Duplicate SpacetimeDB identity
        s_audits = [[{"opens": [{"path": f"127.0.0.1:3300/v1/database/{stdb.DATABASE}/subscribe",
                                 "protocol": stdb.WS_PROTOCOL, "extensions": "",
                                 "query": {"compression": "None", "confirmed": "true"},
                                 "count": 17}]}] for _ in range(2)]
        s_dup = [make_stdb_receipt(0, 2, 32, dup_identity=True), make_stdb_receipt(1, 2, 32, dup_identity=True)]
        with self.assertRaises(r4.RegistrationError):
            r4.validate_registrations("spacetimedb", s_dup, s_audits, expected_clients=32, expected_processes=2)


class R4ScheduledAndSummaryTests(unittest.TestCase):
    def test_multi_process_scheduled_metrics_and_sustainability(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p0 = d / "driver-0.latency"
            p1 = d / "driver-1.latency"
            # 100 offered over 1s (50 per proc): 98 in-window, 2 in drain, 1 late > 1ms, 0 unsent, 0 failed
            recs0 = [(i * 10_000_000, i * 10_000_000 + 200_000, i * 10_000_000 + 1_200_000, 0) for i in range(50)]
            recs1 = [(i * 10_000_000 + 5_000_000,
                      i * 10_000_000 + 5_000_000 + (2_500_000 if i == 49 else 100_000),
                      i * 10_000_000 + 5_000_000 + (4_000_000 if i == 49 else 1_100_000), 0)
                     for i in range(50)]
            p0.write_bytes(b"".join(struct.pack("<4Q", *r) for r in recs0))
            p1.write_bytes(b"".join(struct.pack("<4Q", *r) for r in recs1))
            receipts = [
                make_hirsel_receipt(0, 2, 32, refill_mode="scheduled", samples=49, completed_total=50, admitted=50),
                make_hirsel_receipt(1, 2, 32, refill_mode="scheduled", samples=49, completed_total=50, admitted=50),
            ]
            agg = r4.aggregate_r4_metrics(
                receipts, seconds=1.0, total_clients=32, max_depth=40,
                rate=100, offered=100, latency_paths=[p0, p1],
            )
            sched = agg["scheduled"]
            self.assertTrue(sched["sustainable"])
            self.assertEqual(sched["offered"], 100)
            self.assertEqual(sched["admitted"], 100)
            self.assertEqual(sched["acked"], 100)
            self.assertEqual(sched["unsent"], 0)
            self.assertEqual(sched["acked_in_drain"], 2)
            self.assertEqual(sched["late_arrivals_gt_1ms"], 1)
            self.assertEqual(sched["late_arrivals_gt_5ms"], 0)
            self.assertIsNotNone(sched["latency_ns"]["p99"])
            self.assertIsNotNone(sched["latency_ns"]["p999"])
            self.assertAlmostEqual(agg["slot_occupancy"]["mean_occupied"], 32.0)
            self.assertEqual(agg["drain"]["debt_remaining"], 0)

            # Unsent arrivals or remaining drain debt marks unsustainable
            receipts_bad = [
                make_hirsel_receipt(0, 2, 32, refill_mode="scheduled", samples=49, completed_total=50, admitted=50, end_waiting=3),
                make_hirsel_receipt(1, 2, 32, refill_mode="scheduled", samples=49, completed_total=50, admitted=50, drain_debt_rem=1),
            ]
            agg_bad = r4.aggregate_r4_metrics(
                receipts_bad, seconds=1.0, total_clients=32, max_depth=40,
                rate=100, offered=105, latency_paths=[p0, p1],
            )
            self.assertFalse(agg_bad["scheduled"]["sustainable"])
            self.assertEqual(agg_bad["scheduled"]["unsent"], 5)
            self.assertEqual(agg_bad["drain"]["debt_remaining"], 1)

    def test_transport_overlay_aggregation_and_summary(self):
        def make_counters(proc_idx, *, identity=False):
            return {
                "format": "hirsel.transport-counters.v1",
                "mode": "send-once",
                "depth": 40,
                "client_count": 16,
                "window_ms": 1000.0 + proc_idx,
                "sockets": {"opened": 0, "closed": 0},
                "outbound": {
                    "frames": 100, "bytes": 40000, "ws_bytes": 40800,
                    "by_tag": {"Call": 90, "Window": 10},
                    "call": {
                        "frames": 90, "total": 720, "min": 2 + proc_idx, "max": 32 + proc_idx,
                        "histogram": {"1": 10, "2-4": 20, "5-8": 30, "9-16": 30},
                        "bytes": 39520,
                        "by_lead_kind": {"OnceStart": 90},
                        "identity": {
                            "decoded_frames": 90 if identity else None,
                            "undecoded_frames": 0 if identity else None,
                            "queue_items": 720 if identity else None,
                            "key_bytes": 14400 if identity else None,
                            "repeat_in_frame": 12 if identity else None,
                            "repeat_from_previous_frame": 34 if identity else None,
                            "repeat_key_bytes": 920 if identity else None,
                            "client_identity_hashes": None,
                            "client_key_normalizations": None,
                        },
                    },
                    "window": {"frames": 10, "bytes": 480},
                    "flush_paths": None,
                },
                "inbound": {
                    "frames": 100, "bytes": 20000, "ws_bytes": 20400,
                    "by_tag": {"Batch": 90, "Credit": 10},
                    "batch": {
                        "frames": 90, "total": 720, "min": 1, "max": 40,
                        "histogram": {"1": 5, "5-8": 45, "9-16": 40},
                        "bytes": 19600, "queue_rows": 720, "done_rows": 0, "local_done_rows": 0,
                        "rows_by_result": {"OnceDecided": 720},
                        "round_present": 3 + proc_idx,
                    },
                    "reset": {"frames": 0, "rows": 0},
                    "window": {"frames": 0, "bytes": 0, "refused": 0},
                    "grants": {
                        "welcome": 0, "credit_frames": 10, "batch_credit": 90,
                        "calls": {"min": 40, "max": 80, "last": 64},
                        "bytes": {"min": 16384, "max": 65536, "last": 32768},
                    },
                    "queue_ready": {"Owned": 0},
                },
                "lost_or_unknown": {"total": 0, "inbound": {"malformed": 0}, "outbound": {"truncated": 0}},
            }

        def make_overlay(client_idx):
            return {
                "format": "hirsel.transport-overlay.v1",
                "depth": 40,
                "window_ms": 1000.0,
                "slots": {
                    "submits": 100, "completes": 100, "active_now": 0,
                    "effective_occupancy": {"mean": 0.5, "max": 1.0},
                    "phases": {
                        "staged": {"now": 0, "mean": 2.0, "max": 8},
                        "in_flight": {"now": 0, "mean": 16.0, "max": 32},
                        "replied": {"now": 0, "mean": 1.5, "max": 4},
                        "unattributed": {"now": 0, "mean": 0.5, "max": 2},
                    },
                },
                "segments": {
                    name: {
                        "count": 100, "sum_us": 10000.0 * (client_idx + 1),
                        "min_us": 50.0, "max_us": 500.0, "mean_us": 100.0 * (client_idx + 1),
                        "histogram": {"100-250": 100}, "unknown": 0,
                    }
                    for name in ("idle_gap_us", "dispatch_delay_us", "in_flight_wire_us", "post_recv_resolve_us")
                },
                "unattributed": {
                    "call_frames": 0, "call_items": 0, "reply_frames": 0,
                    "reply_rows": 0, "foreign_socket_frames": 0,
                },
                "flush": {
                    "call_frames": 30,
                    "by_reason": {"deferred_turn": 25, "post_credit_refill": 5},
                    "internal_credit_branch": "unknown",
                    "head_wait_us": {
                        "after_small_call": {
                            "count": 20, "sum_us": 30000.0, "min_us": 1050.0, "max_us": 2400.0,
                            "mean_us": 1500.0, "histogram": {"1000-2500": 20}, "unknown": 0,
                        },
                        "other": {
                            "count": 10, "sum_us": 1500.0, "min_us": 80.0, "max_us": 300.0,
                            "mean_us": 150.0, "histogram": {"100-250": 10}, "unknown": 0,
                        },
                    },
                    "coalesce_width": 8,
                    "timer_depth_gate": "unknown",
                },
                "unobserved": {"client_queue_to_encode_us": None, "server_turnaround_us": None},
                "misuse": {"slot_out_of_range": 0, "double_submit": 0, "complete_without_submit": 0},
            }

        mc_off = r4.aggregate_transport_counters([make_counters(0, identity=False), make_counters(1, identity=False)])
        self.assertEqual(mc_off["client_count"], 32)
        self.assertEqual(mc_off["outbound"]["call"]["frames"], 180)
        self.assertEqual(mc_off["outbound"]["call"]["min"], 2)
        self.assertEqual(mc_off["outbound"]["call"]["max"], 33)
        self.assertEqual(mc_off["inbound"]["batch"]["round_present"], 7)
        self.assertEqual(mc_off["inbound"]["grants"]["credit_frames"], 20)
        self.assertIsNone(mc_off["outbound"]["call"]["identity"]["decoded_frames"])

        mc_on = r4.aggregate_transport_counters([make_counters(0, identity=True), make_counters(1, identity=True)])
        self.assertEqual(mc_on["outbound"]["call"]["identity"]["decoded_frames"], 180)
        self.assertEqual(mc_on["outbound"]["call"]["identity"]["repeat_in_frame"], 24)

        mo = r4.aggregate_transport_overlays([
            {"process_index": 0, "client_overlays": [make_overlay(0), make_overlay(1)]},
            {"process_index": 1, "client_overlays": [make_overlay(2)]},
        ])
        self.assertEqual(mo["client_count"], 3)
        self.assertEqual(mo["flush"]["head_wait_us"]["after_small_call"]["count"], 60)
        self.assertAlmostEqual(mo["flush"]["head_wait_us"]["after_small_call"]["mean_us"], 1500.0)
        self.assertEqual(mo["flush"]["head_wait_us"]["other"]["count"], 30)
        self.assertAlmostEqual(mo["flush"]["head_wait_us"]["other"]["mean_us"], 150.0)
        self.assertAlmostEqual(mo["slots"]["phases"]["staged"]["mean"], 6.0)
        self.assertAlmostEqual(mo["slots"]["phases"]["in_flight"]["mean"], 48.0)

        summary = r4.transport_overlay_summary(mc_off, mo)
        self.assertEqual(summary["round_present"], 7)
        self.assertEqual(summary["credit_refills"]["post_credit_refill_flushes"], 15)
        with tempfile.TemporaryDirectory() as td:
            md_path = Path(td) / "SUMMARY.md"
            cell = {
                "diagnostic": True, "diagnostic_label": r4.DIAGNOSTIC_LABEL,
                "arm": "send-once", "processes": 1, "clients": 32, "inflight": "40",
                "refill_mode": "stock", "tps": 80_000.0, "p50_ms": 14.0, "p99_ms": 28.0, "p999_ms": 35.0,
                "failed": 0,
                "registration": {"verified": True, "per_process": [{"ws_connections": 33}]},
                "reopen": {"ok": True},
                "transport_overlay": {
                    "enabled": True, "identity": False,
                    "counters_file": "transport_counters.json", "overlay_file": "transport_overlay.json",
                    "summary": summary,
                },
            }
            (Path(td) / "cell.json").write_text(json.dumps(cell))
            subprocess.run([SUITE.parent / "target/r4", "summarize", "cell.json", "--out", "SUMMARY.md"],
                           cwd=td, check=True, capture_output=True)
            md = md_path.read_text()
            self.assertIn("4725d Client Transport Overlay & Counters", md)
            self.assertIn("60 / 1,500.0", md)
            self.assertIn("30 / 150.0", md)


class R4DriverDryRunTests(unittest.TestCase):
    def patched_driver(self, root):
        pin = k2.manifest_pin()
        clone = Path(pin["path"])
        if not clone.exists() or not K2_BUILD_NODE_MODULES.exists():
            self.skipTest("pinned keynote2 clone or node_modules not available locally")

        work = root / "keynote2"
        work.mkdir()
        archive = subprocess.Popen(
            ["git", "-C", str(clone), "archive", pin["commit"], "templates/keynote-2/"],
            stdout=subprocess.PIPE,
        )
        try:
            subprocess.run(["tar", "-x", "-C", str(work), "--strip-components=2"],
                           stdin=archive.stdout, check=True)
        finally:
            archive.stdout.close()
        self.assertEqual(archive.wait(), 0)
        for p in sorted(PATCHES.glob("*.patch")):
            subprocess.run(["git", "apply", "--whitespace=nowarn", "-p1", str(p)], cwd=work, check=True)
        subprocess.run(["git", "apply", "--check", "-p1", str(BACKEND_PATCH)], cwd=work, check=True)
        (work / "node_modules").symlink_to(K2_BUILD_NODE_MODULES, target_is_directory=True)
        return work

    def test_stock_deadlines_and_acknowledgements(self):
        with tempfile.TemporaryDirectory() as td:
            work = self.patched_driver(Path(td))
            # Advance the measurement clock on issue. The connector leaves one
            # call hanging, rejects another and finishes the last in drain.
            (work / "stock.ts").write_text("""
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import hdr from 'hdr-histogram-js';
import { runOne } from './src/core/runner.ts';
import { rpc_single_call } from './src/scenario_recipes/rpc_single_call.ts';
import { reducer_single } from './src/scenario_recipes/reducer_single.ts';

let now = 0;
performance.now = () => now;
for (const depth of [1, 40]) {
  const streams = [];
  for (const [name, scenario] of [['hirsel', rpc_single_call], ['spacetimedb', reducer_single]]) {
    now = 0;
    const issued = [], credited = [];
    let finish;
    const connector = {
      name, async open() {}, async close() {},
      call(method, args) {
        assert.equal(method, 'transfer');
        assert.equal(args.amount, name === 'hirsel' ? 1 : 1n);
        issued.push([args.from_id ?? args.from, args.to_id ?? args.to]);
        ++now;
        if (now === 1) queueMicrotask(() => assert.equal(issued.length, depth));
        if (now === 2) return new Promise(() => {});
        if (now === 3) return Promise.reject(new Error('refused'));
        if (now === 40) {
          if (depth === 40) return new Promise(resolve => { finish = resolve; });
          ++now;
        }
        return Promise.resolve();
      },
    };
    const result = await runOne({
      connector, scenario, seconds: 0.04, concurrency: 1, accounts: 16, alpha: 0,
      runtimeConfig: {
        benchPipelined: depth > 1, maxInflightPerWorker: depth,
        opTimeoutMs: 20, minOpTimeoutMs: 20, tailSlackMs: 0, precomputedTransferPairs: 8,
      },
      onTransfer(from, to) {
        credited.push([from, to]);
        if (credited.length === 37 && finish) { ++now; finish(); }
      },
    });
    assert.equal(issued.length, 40);
    assert.deepEqual(issued.slice(8), issued.slice(0, 32));
    streams.push(issued);
    assert.deepEqual(credited, issued.filter((_, i) => i !== 1 && i !== 2));
    assert.equal(result.completed_total, 38);
    assert.equal(result.samples, 37);
    assert.equal(result.timeSeries[0].samples, 37);
    assert.equal(result.failed, 2);
    assert.deepEqual(result.failures, {
      'Error: refused': 1,
      [`Error: [runOne] ${name} scenario N->N timed out after Nms`]: 1,
    });
    assert.equal(result.collision_ops, 80);
    assert.equal(result.collision_count, depth === 1 ? 0 : 80 - new Set(issued.flat()).size);
    const hist = hdr.decodeFromCompressedBase64(result.hdr_base64);
    assert.equal(hist.totalCount, 37);
    assert.equal(result.max_ms, depth);
    const expected = hdr.build({ numberOfSignificantValueDigits: 3 });
    for (let i = 0; i < 39; ++i) {
      if (i !== 1 && i !== 2) expected.recordValue(depth === 1 ? 1000 : (40 - i) * 1000);
    }
    for (const [field, q] of [['p50_ms', 50], ['p95_ms', 95], ['p99_ms', 99], ['p999_ms', 99.9]]) {
      const ms = expected.getValueAtPercentile(q) / 1000;
      assert.equal(result[field], ms);
      assert.equal(hist.getValueAtPercentile(q) / 1000, ms);
      if (q <= 99) assert.equal(result.timeSeries[0][field], ms);
    }
  }
  assert.deepEqual(streams[0], streams[1]);
}
""")
            subprocess.run(["node", "--import", "tsx", "stock.ts"], cwd=work, check=True,
                           env=k2.node_env({"WARMUP_SECONDS": "0"}), timeout=15)

    def test_patches_and_mock_runner_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            work = self.patched_driver(Path(td))

            # Dry-run runner.ts across 1 vs 2 processes (disjoint op streams, completion refill,
            # scheduled arrivals, idle baseline) with a fast mock connector.
            dry = work / "dry_run.ts"
            dry.write_text("""
import { writeFileSync } from 'node:fs';
import { runOne } from './src/core/runner.ts';

const mode = process.argv[2];
const outPath = process.argv[3];
const accounts = 1000;
const pairsLog: Array<[number, number, number]> = [];
const deltas = new Float64Array(accounts);
let opened = 0;

function makeConnector(idx = -1): any {
  const id = ++opened;
  return {
    name: 'mock-hirsel',
    async open() {},
    async close() {},
    async call() {},
    async verify() {},
    registration() {
      return {
        connector: 'hirsel',
        activated: true,
        state: 'Ready',
        registered: true,
        caller_id: `caller-${process.env.SB_SPLIT_WORKER_OFFSET}-${idx}`,
        installation_id: `inst-${process.pid}-${id}-${idx}`,
        storage: 'matched',
        null_place: false,
        recovery: 'recovered',
        url: 'ws://127.0.0.1:4110/hirsel',
        envelope: { epoch: '1', frame_max: 262144, item_max: 65536, argument_max: 65536 },
      };
    },
    async createWorker({ index }: { index: number }) {
      const w = makeConnector(index);
      delete w.createWorker;
      return w;
    },
  };
}

const scenario = async (_conn: any, from: number, to: number, _amount: number) => {
  if (pairsLog.length < 32) pairsLog.push([from, to, 1]);
  await Promise.resolve();
};

const result = await runOne({
  connector: makeConnector(),
  scenario,
  seconds: mode === 'idle' ? 0.2 : 0.35,
  concurrency: Number(process.env.SB_CONCURRENCY),
  accounts,
  alpha: 0,
  runtimeConfig: {
    benchPipelined: mode !== 'off',
    maxInflightPerWorker: 4,
    opTimeoutMs: 5000,
    minOpTimeoutMs: 250,
    tailSlackMs: 500,
    precomputedTransferPairs: 3200,
    poolMax: 64,
    logErrors: false,
    verifyTransactions: false,
  },
  onTransfer: (from, to) => {
    --deltas[from];
    ++deltas[to];
  },
});

writeFileSync(`${outPath}.deltas`, Buffer.from(deltas.buffer));
writeFileSync(outPath, JSON.stringify({ connector: 'hirsel', result, pairs: pairsLog }));
""")
            base_env = {
                **k2.node_env({}),
                "SB_R4_DIAGNOSTIC": "1",
                "SB_R4_STAGE_TRACE": "1",
                "SB_OP_STREAM_MODE": "disjoint",
                "SB_OP_SEED": str(r4.DEFAULT_OP_SEED),
                "SB_SPLIT_TOTAL_WORKERS": "32",
                "WARMUP_SECONDS": "0",
            }
            def run_dry(mode_arg, out_json, env):
                proc = subprocess.run(
                    ["node", "--import", "tsx", str(dry), mode_arg, str(out_json)],
                    cwd=work, env=env, capture_output=True, text=True,
                )
                if proc.returncode != 0:
                    self.fail(f"dry_run {mode_arg} failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

            # 1) 2-process completion refill dry-run + stage histogram merge + account conservation
            docs = []
            for idx in range(2):
                out_json = Path(td) / f"comp-{idx}.json"
                env = {
                    **base_env,
                    "SB_CONCURRENCY": "16",
                    "SB_SPLIT_WORKER_OFFSET": str(idx * 16),
                    "SB_PROCESS_INDEX": str(idx),
                    "SB_PROCESS_COUNT": "2",
                    "SB_REFILL_MODE": "completion",
                    "SB_OUT": str(out_json),
                }
                run_dry("completion", out_json, env)
                docs.append(json.loads(out_json.read_text()))

            merged = json.loads(subprocess.check_output(
                ["node", str(TOOLS / "keynote2_split_hist.cjs"), str(work),
                 str(Path(td) / "comp-0.json"), str(Path(td) / "comp-1.json")], text=True,
            ))
            self.assertEqual(merged["samples"], sum(d["result"]["samples"] for d in docs))
            self.assertGreater(merged["samples"], 0)
            self.assertIn("stages", merged)
            for st in ("planned_to_launch", "launch_to_dispatch", "dispatch_to_socket",
                       "socket_to_receipt", "receipt_to_next_launch", "service"):
                self.assertIn(st, merged["stages"])
                self.assertGreater(merged["stages"][st]["samples"], 0)
            # Non-overlapping slices across processes
            self.assertNotEqual(docs[0]["result"]["registration"]["stream_digest"],
                                docs[1]["result"]["registration"]["stream_digest"])
            self.assertEqual(
                docs[0]["result"]["registration"]["client_ids"] + docs[1]["result"]["registration"]["client_ids"],
                list(range(32)),
            )
            with patch.object(k2, "ACCOUNTS", 1000):
                digest = split.ack_checksum([Path(td) / "comp-0.json", Path(td) / "comp-1.json"])
                self.assertEqual(len(digest), 64)

            # 2) 2-process scheduled-arrival dry-run
            sched_path, offered = k2.fixed_schedule(Path(td), 200, 0, 0.35, seed=k2.ARRIVAL_SEED)
            s_docs = []
            lat_paths = []
            for idx in range(2):
                out_json = Path(td) / f"sched-{idx}.json"
                lat_path = Path(td) / f"sched-{idx}.latency"
                lat_paths.append(lat_path)
                env = {
                    **base_env,
                    "SB_CONCURRENCY": "16",
                    "SB_SPLIT_WORKER_OFFSET": str(idx * 16),
                    "SB_PROCESS_INDEX": str(idx),
                    "SB_PROCESS_COUNT": "2",
                    "SB_ARRIVAL_SCHEDULE": str(sched_path),
                    "SB_ARRIVAL_RECORDS": str(lat_path),
                    "SB_OUT": str(out_json),
                }
                run_dry("scheduled", out_json, env)
                s_docs.append(json.loads(out_json.read_text()))
            agg = r4.aggregate_r4_metrics(
                s_docs, seconds=0.35, total_clients=32, max_depth=4,
                rate=200, offered=offered, latency_paths=lat_paths,
            )
            self.assertEqual(agg["scheduled"]["offered"], offered)
            self.assertGreater(agg["scheduled"]["acked"], 0)
            self.assertEqual(agg["drain"]["debt_remaining"], 0)
            self.assertEqual(
                agg["scheduled"]["acked"] + agg["scheduled"]["unsent"] + agg["scheduled"]["admitted_without_timely_ok"],
                offered,
            )

            # 3) Idle-connected baseline dry-run
            idle_json = Path(td) / "idle-0.json"
            env_idle = {
                **base_env,
                "SB_CONCURRENCY": "32",
                "SB_SPLIT_WORKER_OFFSET": "0",
                "SB_PROCESS_INDEX": "0",
                "SB_PROCESS_COUNT": "1",
                "SB_IDLE_BASELINE": "1",
                "SB_OUT": str(idle_json),
            }
            run_dry("idle", idle_json, env_idle)
            idle_doc = json.loads(idle_json.read_text())
            self.assertTrue(idle_doc["result"]["idle_baseline"])
            self.assertEqual(idle_doc["result"]["samples"], 0)
            self.assertEqual(idle_doc["result"]["slot_occupancy"]["mean_occupied"], 0)
            self.assertEqual(len(idle_doc["result"]["registration"]["workers"]), 32)

    def test_zero_clean_import_and_4725d_overlay_wiring_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = self.patched_driver(root)

            # 1) Static zero-clean-import check on hirsel.ts
            hirsel_src = (work / "src/connectors/hirsel.ts").read_text()
            for line in hirsel_src.splitlines():
                if line.lstrip().startswith("import "):
                    self.assertNotIn("transport-counters", line)
                    self.assertNotIn("transport-overlay", line)

            # 2) Build a minimal fake HIRSEL_SDK + 4725d overlay directory to test:
            #    (a) clean run imports ZERO overlay code and passes NO socket option to Client.open
            #    (b) opt-in overlay run wires TransportCounters + TransportOverlay, calls
            #        overlay.socket(counters.socket()), overlay.wrapCall(slot, ...), post-warmup
            #        reset(), and emits transport_counters.json + transport_overlay.json.
            sdk = root / "fake-sdk"
            (sdk / "client" / "protocol").mkdir(parents=True)
            (sdk / "main").mkdir(parents=True)
            (sdk / "client" / "browser.js").write_text("export function openBrowserSocket() { return {}; }\n")
            (sdk / "client" / "protocol" / "codec.js").write_text("export const frameDefinitions = {};\n")
            (sdk / "client" / "memory.js").write_text("export class MemoryStorage {}\n")
            (sdk / "client" / "node.js").write_text("export class NodeStorage {}\n")
            (sdk / "main" / "entries.js").write_text("""
export const want = [{
  identity: new TextEncoder().encode('/main/transfer(from_id,to_id,amount)'),
  recovery: { tag: 'Some', value: { tag: 'Unrecovered' } },
}];
export const kind = {};
export const identity = { target: 'test', n_place: 1n };
export function bind(client) {
  return {
    call: {
      modules: {
        main: {
          entries: {
            async transfer(args) {
              await client._sendTransfer(args);
              return { tag: 'Returned', value: { tag: 'Ok', value: null } };
            },
          },
        },
      },
    },
  };
}
""")
            (sdk / "client" / "live.js").write_text("""
let nextId = 1;
export const openLog = [];
export class Client {
  static async open(opts) {
    openLog.push({ hasSocket: Object.prototype.hasOwnProperty.call(opts, 'socket'), socketType: typeof opts.socket });
    const sock = typeof opts.socket === 'function' ? opts.socket('ws://fake/hirsel') : null;
    const c = new Client(nextId++, sock);
    return c;
  }
  constructor(id, sock) {
    this.state = 'Ready';
    this.caller = `caller-${id}`;
    this.installationId = `inst-${id}`;
    this.window = { epoch: 1n, frameMax: 262144, itemMax: 65536, argumentMax: 65536 };
    this._sock = sock;
  }
  async whenReady() {}
  async _sendTransfer(_args) {
    if (this._sock && typeof this._sock.send === 'function') {
      this._sock.send(new Uint8Array([1, 0, 0, 0, 1, 0, 0, 0]));
    }
    await Promise.resolve();
  }
  async close() {
    this._sock?.close?.();
  }
}
""")

            overlay_src = root / "overlay-4725d"
            overlay_src.mkdir()
            import_marker = root / "overlay-imported.flag"
            (overlay_src / "transport-counters.js").write_text(f"""
import {{ writeFileSync }} from 'node:fs';
import './browser.js';
import './protocol/codec.js';
writeFileSync({json.dumps(str(import_marker))}, 'counters\\n', {{ flag: 'a' }});
export class TransportCounters {{
  constructor(opts) {{
    this.opts = opts;
    this.resets = 0;
    this.frames = 0;
  }}
  socket(inner) {{
    const self = this;
    return (url) => {{
      const base = inner ? inner(url) : {{ send() {{}}, close() {{}} }};
      return {{
        send(data) {{
          self.frames++;
          return base.send(data);
        }},
        close() {{ return base.close?.(); }},
      }};
    }};
  }}
  reset() {{
    this.resets++;
    this.frames = 0;
  }}
  snapshot() {{
    const idOn = Boolean(this.opts.identity);
    return {{
      format: 'hirsel.transport-counters.v1',
      mode: this.opts.mode,
      depth: this.opts.depth,
      client_count: this.opts.clientCount,
      window_ms: 100.0,
      resets: this.resets,
      sockets: {{ opened: 0, closed: 0 }},
      outbound: {{
        frames: this.frames, bytes: this.frames * 353, ws_bytes: this.frames * 361,
        by_tag: {{ Call: this.frames }},
        call: {{
          frames: this.frames, total: this.frames, min: this.frames ? 1 : null, max: this.frames ? 1 : null,
          histogram: {{ '1': this.frames }},
          bytes: this.frames * 353,
          by_lead_kind: {{ OnceStart: this.frames }},
          identity: {{
            decoded_frames: idOn ? this.frames : null,
            undecoded_frames: idOn ? 0 : null,
            queue_items: idOn ? this.frames : null,
            key_bytes: idOn ? this.frames * 20 : null,
            repeat_in_frame: idOn ? 0 : null,
            repeat_from_previous_frame: idOn ? Math.max(0, this.frames - 1) : null,
            repeat_key_bytes: idOn ? Math.max(0, this.frames - 1) * 20 : null,
            client_identity_hashes: null,
            client_key_normalizations: null,
          }},
        }},
        window: {{ frames: 0, bytes: 0 }},
        flush_paths: null,
      }},
      inbound: {{
        frames: this.frames, bytes: this.frames * 96, ws_bytes: this.frames * 98,
        by_tag: {{ Batch: this.frames }},
        batch: {{
          frames: this.frames, total: this.frames, min: this.frames ? 1 : null, max: this.frames ? 1 : null,
          histogram: {{ '1': this.frames }},
          bytes: this.frames * 96, queue_rows: this.frames, done_rows: 0, local_done_rows: 0,
          rows_by_result: {{ OnceDecided: this.frames }},
          round_present: 0,
        }},
        reset: {{ frames: 0, rows: 0 }},
        window: {{ frames: 0, bytes: 0, refused: 0 }},
        grants: {{
          welcome: 0, credit_frames: 2, batch_credit: this.frames,
          calls: {{ min: 40, max: 40, last: 40 }},
          bytes: {{ min: 65536, max: 65536, last: 65536 }},
        }},
        queue_ready: {{ Owned: 0 }},
      }},
      lost_or_unknown: {{ total: 0, inbound: {{}}, outbound: {{}} }},
    }};
  }}
}}
""")
            (overlay_src / "transport-overlay.js").write_text(f"""
import {{ writeFileSync }} from 'node:fs';
import './browser.js';
import './protocol/codec.js';
writeFileSync({json.dumps(str(import_marker))}, 'overlay\\n', {{ flag: 'a' }});
export class TransportOverlay {{
  constructor(opts) {{
    this.depth = opts.depth;
    this.resets = 0;
    this.submits = 0;
    this.completes = 0;
    this.wrappedSlots = new Set();
    this.sentFrames = 0;
  }}
  socket(inner) {{
    const self = this;
    return (url) => {{
      const base = inner ? inner(url) : {{ send() {{}}, close() {{}} }};
      return {{
        send(data) {{
          self.sentFrames++;
          return base.send(data);
        }},
        close() {{ return base.close?.(); }},
      }};
    }};
  }}
  async wrapCall(slot, fn) {{
    if (slot < 0 || slot >= this.depth) throw new Error('slot out of range');
    this.wrappedSlots.add(slot);
    this.submits++;
    try {{
      return await fn();
    }} finally {{
      this.completes++;
    }}
  }}
  reset() {{
    this.resets++;
    this.submits = 0;
    this.completes = 0;
    this.sentFrames = 0;
  }}
  snapshot() {{
    const zeroStats = {{ count: 0, sum_us: 0, min_us: null, max_us: null, mean_us: null, histogram: {{}}, unknown: 0 }};
    return {{
      format: 'hirsel.transport-overlay.v1',
      depth: this.depth,
      window_ms: 100.0,
      resets: this.resets,
      slots: {{
        submits: this.submits,
        completes: this.completes,
        active_now: 0,
        effective_occupancy: {{ mean: 0.25, max: 1.0 }},
        phases: {{
          staged: {{ now: 0, mean: 0.5, max: 2 }},
          in_flight: {{ now: 0, mean: 0.5, max: 2 }},
          replied: {{ now: 0, mean: 0.0, max: 1 }},
          unattributed: {{ now: 0, mean: 0.0, max: 0 }},
        }},
      }},
      segments: {{
        idle_gap_us: zeroStats,
        dispatch_delay_us: zeroStats,
        in_flight_wire_us: zeroStats,
        post_recv_resolve_us: zeroStats,
      }},
      unattributed: {{ call_frames: 0, call_items: 0, reply_frames: 0, reply_rows: 0, foreign_socket_frames: 0 }},
      flush: {{
        call_frames: this.sentFrames,
        by_reason: {{ same_turn_submit: this.sentFrames, post_credit_refill: 0, deferred_turn: 0, unknown: 0 }},
        internal_credit_branch: 'unknown',
        head_wait_us: {{
          after_small_call: {{
            count: Math.max(0, this.sentFrames - 1),
            sum_us: Math.max(0, this.sentFrames - 1) * 1200,
            min_us: this.sentFrames > 1 ? 1200 : null,
            max_us: this.sentFrames > 1 ? 1200 : null,
            mean_us: this.sentFrames > 1 ? 1200 : null,
            histogram: {{ '1000-2500': Math.max(0, this.sentFrames - 1) }},
            unknown: 0,
          }},
          other: {{
            count: this.sentFrames > 0 ? 1 : 0,
            sum_us: this.sentFrames > 0 ? 120 : 0,
            min_us: this.sentFrames > 0 ? 120 : null,
            max_us: this.sentFrames > 0 ? 120 : null,
            mean_us: this.sentFrames > 0 ? 120 : null,
            histogram: {{ '100-250': this.sentFrames > 0 ? 1 : 0 }},
            unknown: 0,
          }},
        }},
        coalesce_width: 8,
        timer_depth_gate: 'unknown',
      }},
      unobserved: {{ client_queue_to_encode_us: null, server_turnaround_us: null }},
      misuse: {{ slot_out_of_range: 0, double_submit: 0, complete_without_submit: 0 }},
    }};
  }}
}}
""")

            # Stage overlay into a scratch dir and verify sdk/client is NOT mutated
            staged = r4.stage_transport_overlay(overlay_src, sdk, root / "staged-overlay")
            self.assertEqual(staged, root / "staged-overlay")
            self.assertTrue((staged / "transport-counters.js").is_file())
            self.assertTrue((staged / "transport-overlay.js").is_file())
            self.assertTrue((staged / "protocol").is_symlink())
            self.assertFalse((sdk / "client" / "transport-overlay.js").exists())

            driver_ts = work / "overlay_dry.ts"
            driver_ts.write_text("""
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import hirsel from './src/connectors/hirsel.ts';
import { runOne } from './src/core/runner.ts';

const outPath = process.argv[2];
const result = await runOne({
  connector: hirsel(),
  scenario: async (conn: any, from: number, to: number, amount: number) => {
    await conn.call('transfer', { from_id: from, to_id: to, amount });
  },
  seconds: 0.15,
  concurrency: Number(process.env.SB_CONCURRENCY),
  accounts: 100,
  alpha: 0,
  runtimeConfig: {
    benchPipelined: true,
    maxInflightPerWorker: Number(process.env.MAX_INFLIGHT_PER_WORKER),
    opTimeoutMs: 5000,
    minOpTimeoutMs: 250,
    tailSlackMs: 500,
    precomputedTransferPairs: 400,
    poolMax: 16,
    logErrors: false,
    verifyTransactions: false,
  },
});
const liveMod = await import(pathToFileURL(join(process.env.HIRSEL_SDK!, 'client/live.js')).href);
writeFileSync(outPath, JSON.stringify({
  result,
  openLog: liveMod.openLog,
  hasOverlayGlobal: Boolean((globalThis as any).__k2TransportOverlay),
}));
""")

            # (a) Clean / non-overlay run: zero overlay imports, no socket passed, no overlay JSONs
            clean_out = root / "clean.json"
            clean_env = {
                **k2.node_env({}),
                "HIRSEL_SDK": str(sdk),
                "HIRSEL_STORAGE": "matched",
                "SB_CONCURRENCY": "2",
                "SB_SPLIT_TOTAL_WORKERS": "2",
                "SB_SPLIT_WORKER_OFFSET": "0",
                "MAX_INFLIGHT_PER_WORKER": "4",
                "BENCH_PIPELINED": "1",
                "WARMUP_SECONDS": "0.05",
                "SB_R4_DIAGNOSTIC": "1",
                "SB_OUT": str(clean_out),
            }
            proc = subprocess.run(
                ["node", "--import", "tsx", str(driver_ts), str(clean_out)],
                cwd=work, env=clean_env, capture_output=True, text=True,
            )
            if proc.returncode != 0:
                self.fail(f"clean overlay dry run failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            clean_doc = json.loads(clean_out.read_text())
            self.assertFalse(import_marker.exists(), "clean run must import zero 4725d overlay code")
            self.assertFalse(clean_doc["hasOverlayGlobal"])
            self.assertTrue(all(not e["hasSocket"] for e in clean_doc["openLog"]))
            self.assertFalse(Path(f"{clean_out}.transport_counters.json").exists())
            self.assertFalse(Path(f"{clean_out}.transport_overlay.json").exists())

            # (b) Opt-in 4725d overlay twin (identity=0 and identity=1)
            for id_flag in ("0", "1"):
                ov_out = root / f"ov-{id_flag}.json"
                ov_env = {
                    **clean_env,
                    "SB_OUT": str(ov_out),
                    "SB_R4_TRANSPORT_OVERLAY": str(staged),
                    "SB_R4_OVERLAY_MODE": "send-once",
                    "SB_R4_OVERLAY_IDENTITY": id_flag,
                }
                proc = subprocess.run(
                    ["node", "--import", "tsx", str(driver_ts), str(ov_out)],
                    cwd=work, env=ov_env, capture_output=True, text=True,
                )
                if proc.returncode != 0:
                    self.fail(f"overlay dry run (identity={id_flag}) failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
                ov_doc = json.loads(ov_out.read_text())
                self.assertTrue(import_marker.exists())
                self.assertTrue(ov_doc["hasOverlayGlobal"])
                # Root connector (index 0) has no socket; both worker clients (index 1, 2) receive socket factory
                self.assertEqual([e["hasSocket"] for e in ov_doc["openLog"]], [False, True, True])
                counters_json = json.loads(Path(f"{ov_out}.transport_counters.json").read_text())
                overlay_json = json.loads(Path(f"{ov_out}.transport_overlay.json").read_text())
                self.assertEqual(counters_json["format"], "hirsel.transport-counters.v1")
                self.assertEqual(counters_json["mode"], "send-once")
                self.assertEqual(counters_json["depth"], 4)
                self.assertEqual(counters_json["client_count"], 2)
                self.assertEqual(counters_json["resets"], 1)  # post-warmup reset called exactly once
                self.assertGreater(counters_json["outbound"]["call"]["frames"], 0)
                self.assertEqual(counters_json["inbound"]["batch"]["round_present"], 0)
                if id_flag == "0":
                    self.assertIsNone(counters_json["outbound"]["call"]["identity"]["decoded_frames"])
                else:
                    self.assertGreater(counters_json["outbound"]["call"]["identity"]["decoded_frames"], 0)

                self.assertEqual(len(overlay_json["client_overlays"]), 2)
                for co in overlay_json["client_overlays"]:
                    self.assertEqual(co["format"], "hirsel.transport-overlay.v1")
                    self.assertEqual(co["depth"], 4)
                    self.assertEqual(co["resets"], 1)
                    self.assertGreater(co["slots"]["submits"], 0)
                    self.assertEqual(co["slots"]["submits"], co["slots"]["completes"])
                    self.assertIn("after_small_call", co["flush"]["head_wait_us"])
                    self.assertIn("other", co["flush"]["head_wait_us"])
                    self.assertEqual(set(co["slots"]["phases"].keys()), {"staged", "in_flight", "replied", "unattributed"})

                agg_c = r4.aggregate_transport_counters([counters_json])
                agg_o = r4.aggregate_transport_overlays([overlay_json])
                summary = r4.transport_overlay_summary(agg_c, agg_o)
                self.assertGreater(summary["head_wait_us"]["after_small_call"]["count"], 0)
                self.assertGreater(summary["head_wait_us"]["other"]["count"], 0)


class R4PolicyBoundaryTests(unittest.TestCase):
    def test_diagnostic_vs_qualification_client_split_never_falls_back_to_16g(self):
        qual = policy_mod.policy_for_mode(policy_mod.QUALIFICATION, memory_max="2G", multi_process=True)
        for procs in (1, 2, 4):
            per, data, total = qual.validate_client_split("2G", procs, strict_limits=False)
            self.assertEqual(per * procs, 2 << 30)
            self.assertEqual(total, 2 << 30)
            self.assertLessEqual(data, 2 << 30)
        with self.assertRaises(policy_mod.PolicyViolation):
            qual.validate_client_split("4G", 2, strict_limits=False)

        diag = policy_mod.policy_for_mode(policy_mod.DIAGNOSTIC, memory_max="4G", multi_process=True)
        per, data, total = diag.validate_client_split("4G", 2, strict_limits=False)
        self.assertEqual((per, total), (2 << 30, 4 << 30))
        self.assertEqual(data, 2 << 30)
        with self.assertRaises(policy_mod.PolicyViolation):
            diag.validate_client_split("4G", 2, strict_limits=True)
        with self.assertRaises(policy_mod.PolicyViolation):
            diag.validate_client_split("12G", 2, strict_limits=False)

    def test_resolve_cell_policy_blocks_cross_mode_bleed_and_cap_raise(self):
        diag_env = policy_mod.policy_for_mode(policy_mod.DIAGNOSTIC, memory_max="4G").to_env()
        qual_env = policy_mod.policy_for_mode(policy_mod.QUALIFICATION, memory_max="2G").to_env()

        with self.assertRaisesRegex(policy_mod.PolicyViolation, "policy mode mismatch"):
            policy_mod.resolve_cell_policy(
                mode=policy_mod.QUALIFICATION, memory_max="2G", env=diag_env
            )
        with self.assertRaisesRegex(policy_mod.PolicyViolation, "policy mode mismatch"):
            policy_mod.resolve_cell_policy(
                mode=policy_mod.DIAGNOSTIC, memory_max="2G", env=qual_env
            )
        with self.assertRaises(policy_mod.PolicyViolation):
            policy_mod.resolve_cell_policy(
                mode=policy_mod.DIAGNOSTIC, memory_max="12G", env=diag_env
            )
        resolved = policy_mod.resolve_cell_policy(
            mode=policy_mod.DIAGNOSTIC, memory_max="2G", strict_limits=True, env=diag_env
        )
        self.assertEqual(resolved.mode, policy_mod.DIAGNOSTIC)
        self.assertEqual(resolved.process_max_bytes, 2 << 30)
        self.assertEqual(resolved.parent_max_bytes, 4 << 30)


if __name__ == "__main__":
    unittest.main()
