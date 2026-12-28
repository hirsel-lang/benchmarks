#!/usr/bin/env python3
"""Comprehensive local unit and dry-run tests for the §5 cold-deploy qualification harness.

Covers every §5 fail-closed gate without SSH, dedicated hosts or result-tree access:
- Passing receipt & boundary validation (exact 45.000 s, exact 2 GiB aggregate).
- Rejection of > 45.000 s full clock even when approval-only interval < 45 s.
- Rejection of retired approval-only clock_basis, approval deductions, deferred compilation.
- Rejection of > 2 GiB aggregate peak, swap > 0, OOM/kill events, escaping PIDs,
  missing cgroup evidence, and max-of-individual-peaks substitute.
- Rejection of dirty/warm deploy caches, overlapping recipe cache, app-specific
  native objects in kit/recipes, warmed workers, remote hits, preflight shortcuts.
- Rejection of failed/missing second smoke call, mismatched/empty base, missing
  or mismatched HIRMOD identities, and zero application work.
- Rejection of incomplete, inconsistent, or pin-mismatched receipts.
- Paired comparison ensuring a mean <= 45 s cannot hide any missed-deadline cell.
- Real mock cgroup v2 tree checks, host lease restoration on exception, and an
  end-to-end mocked dry run of harness.py with real HTTP smoke & HIRMOD verification.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cgroup as cg_mod
import harness
import host_lease as lease_mod


COMPILER_HEX = "1" * 64
ACTOR_RECIPE_HEX = "2" * 64
HUB_RECIPE_HEX = "3" * 64
HIRSEL_SHA_HEX = "4" * 64
BENCH_COMMIT_HEX = "5" * 40
CAND_COMMIT_HEX = "6" * 40


def make_valid_hirmod(compiler_hex: str, recipe_hex: str, payload_byte: bytes = b"\x90") -> bytes:
    """Construct a minimal valid HIRMOD\\0\\3 binary passing inspect_hirmod()."""
    header = bytearray(128)
    header[0:8] = harness.HIRMOD_MAGIC
    header[13] = 1
    header[56:88] = bytes.fromhex(compiler_hex)
    header[88:120] = bytes.fromhex(recipe_hex)

    text = payload_byte * 16
    band = b"\x01" * 8
    # nt=1, nd=1 => 10 + 6*1 + 2*1 = 18 u32 words, n = 72 bytes.
    # Rule: w[2::2] == w[3::2]
    words = [
        len(text), len(band),  # text, band
        0, 0,                  # imports count (pair)
        0, 0,                  # entries count (pair)
        0, 0,                  # CFI size (pair)
        0, 0,                  # sites size (pair)
        0, 0, 0, 0, 0, 0,      # text band (6 u32s, 3 equal pairs)
        0, 0,                  # data band (2 u32s, 1 equal pair)
    ]
    table = struct.pack(f"<{len(words)}I", *words)
    n = len(table)
    # Two non-empty sections: text (section 0, 1 block) and data (section 1, 1 block).
    count = 2
    off_text = 136 + n + 32 * count
    off_band = off_text + len(text)
    leaf0 = harness._hashed_domain(
        "hirsel.mod.v2.block",
        struct.pack("<I", 0),
        struct.pack("<I", 0),
        struct.pack("<Q", off_text),
        struct.pack("<I", len(text)),
        text,
    )
    leaf1 = harness._hashed_domain(
        "hirsel.mod.v2.block",
        struct.pack("<I", 1),
        struct.pack("<I", 0),
        struct.pack("<Q", off_band),
        struct.pack("<I", len(band)),
        band,
    )
    return bytes(header) + struct.pack("<II", n, count) + table + leaf0 + leaf1 + text + band


def make_passing_receipt(*, deploy_to_ready_s: float = 34.250, peak_bytes: int = 1_400_000_000) -> dict:
    """Build a complete, valid §5 qualifying receipt."""
    t0 = 1_000_000_000_000
    d0_begin = t0 + 12_000_000_000
    d0_end = d0_begin + 4_000_000_000
    ready_ns = t0 + int(round(deploy_to_ready_s * 1e9))
    smoke_begin = ready_ns + 50_000_000
    smoke_end = smoke_begin + 120_000_000

    actor_mod = harness.inspect_hirmod(make_valid_hirmod(COMPILER_HEX, ACTOR_RECIPE_HEX, b"\xaa"))
    hub_mod = harness.inspect_hirmod(make_valid_hirmod(COMPILER_HEX, HUB_RECIPE_HEX, b"\xbb"))
    actor_mod.update({"path": "objects/modules/actor.mod", "role": "actor", "identity_verified": True})
    hub_mod.update({"path": "objects/modules/hub.mod", "role": "hub", "identity_verified": True})

    rec = {
        "schema": harness.RECEIPT_SCHEMA,
        "mode": "qualification",
        "measured_at": "2026-12-14T14:00:00Z",
        "exit_status": 0,
        "error": None,
        "pins": {
            "baseline_commit": harness.BASELINE_SOURCE_COMMIT,
            "source_commit": CAND_COMMIT_HEX,
            "toolchain_version": "0.6.0-dev",
            "toolchain_compiler_id": COMPILER_HEX,
            "hirsel_sha256": HIRSEL_SHA_HEX,
            "benchmark_repo_commit": BENCH_COMMIT_HEX,
            "benchmark_repo_dirty": False,
            "fixture": {
                "name": harness.EXPECTED_FIXTURE_NAME,
                "workload_dir": "actor-churn/apps/hirsel",
                "permitted_children": 10000,
                "pinned_actor": True,
                "sealed_hub_secret": True,
                "opt_level": "speed",
                "source_digests": {
                    "actor/main.hirsel": "a" * 64,
                    "hub/main.hirsel": "b" * 64,
                },
                "lock_digests": {
                    "actor/hirsel.lock": "c" * 64,
                    "hub/hirsel.lock": "d" * 64,
                },
                "stack_sha256": "e" * 64,
                "hub_recipe": HUB_RECIPE_HEX,
                "actor_recipe": ACTOR_RECIPE_HEX,
            },
        },
        "machine": {
            "hostname": "turbo",
            "cpu_model": "AMD Ryzen 9 5950X 16-Core Processor",
            "reference_cpu_model": "Ryzen 9 5950X",
            "is_reference_host": True,
            "cpus_total": 32,
            "cpuset": "16-17",
            "jobs": 2,
            "kernel": "6.12.0",
            "host_lease": {
                "mode": "local-shield",
                "lock_path": "/tmp/hirsel-ccd0.lock",
                "lock_acquired": True,
                "lock_wait_s": 0.001,
                "load1_before": 0.42,
                "restored": True,
            },
        },
        "cold_start": {
            "caches_cleared": True,
            "cleared_cache_paths": ["/tmp/run/cache"],
            "deploy_cache_files_before_deploy": 0,
            "host_state_empty_before_start": True,
            "preexisting_host_files": [],
            "recipe_cache_isolated": True,
            "recipe_cache_dir": "/tmp/recipes/recipe-cache",
            "deploy_cache_dir": "/tmp/run/cache",
            "app_native_objects_in_kit": [],
            "app_native_objects_in_recipes": [],
            "preflight_before_timing": False,
            "remote_cache_hits": 0,
            "warmed_compiler_workers": 0,
            "sideloaded_artifacts": [],
            "os_page_cache": {
                "captured_at_utc": "2026-12-14T14:00:00Z",
                "drop_caches_attempted": False,
                "state": "ordinary_os_page_cache",
                "meminfo_kib": {"MemTotal": 65536000, "Cached": 4096000, "Buffers": 512000},
                "loadavg": [0.42, 0.38, 0.35],
                "psi": {},
            },
        },
        "cgroup": {
            "parent_cgroup": "/sys/fs/cgroup/user.slice/hirsel_cold_deploy_test.slice",
            "measurement_method": cg_mod.MEASUREMENT_METHOD_AGGREGATE,
            "memory_max_bytes": cg_mod.QUALIFICATION_MEMORY_MAX_BYTES,
            "swap_max_bytes": 0,
            "effective_memory_max_bytes": cg_mod.QUALIFICATION_MEMORY_MAX_BYTES,
            "effective_swap_max_bytes": 0,
            "ancestry_verified": True,
            "limits_verified_before_work": True,
            "tighter_process_limits_preserved": True,
            "peak_captured_through_smoke": True,
            "aggregate_peak_bytes": peak_bytes,
            "events_before": {"low": 0, "high": 0, "max": 0, "oom": 0, "oom_kill": 0, "oom_group_kill": 0},
            "events_after": {"low": 0, "high": 0, "max": 0, "oom": 0, "oom_kill": 0, "oom_group_kill": 0},
            "events_delta": {"low": 0, "high": 0, "max": 0, "oom": 0, "oom_kill": 0, "oom_group_kill": 0},
            "participants": [
                {"role": "dev-launcher", "pid": 1001, "parent_cgroup": "/sys/fs/cgroup/user.slice/hirsel_cold_deploy_test.slice"},
                {"role": "deploy", "pid": 1002, "parent_cgroup": "/sys/fs/cgroup/user.slice/hirsel_cold_deploy_test.slice"},
            ],
            "escaping_pids": [],
            "killed_participants": [],
        },
        "clock": {
            "clock_basis": harness.CLOCK_BASIS_FULL,
            "deadline_s": 45.0,
            "deploy_to_ready_s": deploy_to_ready_s,
            "approval_deductions_s": 0.0,
            "deferred_compilation_after_ready": False,
            "marks": {
                "deploy_begin_ns": t0,
                "deploy_end_ns": d0_begin - 1_000_000,
                "first_approval_begin_ns": d0_begin,
                "first_approval_end_ns": d0_end,
                "final_approval_end_ns": ready_ns - 500_000_000,
                "http_ready_ns": ready_ns,
                "smoke_begin_ns": smoke_begin,
                "smoke_end_ns": smoke_end,
            },
            "diagnostic": {
                "diagnostic_only": True,
                "pre_decision_s": 12.0,
                "decision_to_ready_s": round(deploy_to_ready_s - 12.0, 3),
                "first_approval_s": 4.0,
                "member_intervals_s": {"actor": 4.0, "hub": round(max(1.0, deploy_to_ready_s - 16.0), 3)},
                "approval_rounds": 2,
            },
        },
        "supplemental_timings": {
            "recipe_build_s": 14.5,
            "source_to_ready_s": round(14.5 + deploy_to_ready_s, 3),
            "isolated_receiver_s": 39.8,
            "install_s": 112.4,
            "kit_size_bytes": 420_000_000,
        },
        "work_counters": {
            "actor": {"installed_object_reads": 30273, "app_partitions_lowered": 2, "std_lowered": 0},
            "hub": {"installed_object_reads": 32555, "app_partitions_lowered": 4, "std_lowered": 0},
            "totals": {
                "installed_object_reads": 62828,
                "app_partitions_lowered": 6,
                "std_lowered": 0,
                "eligible_misses": 0,
                "native_builds_completed": 2,
                "actor_links": 1,
                "hub_links": 1,
            },
        },
        "hit_provenance": {
            "installed_library_reads": 62828,
            "linked_module_hits": 1,
            "trusted_compiler_domain": "local-installation-trusted-compiler",
            "operator_domain_hits": 1,
            "receiver_domain_hits": 1,
            "remote_hits": 0,
            "untrusted_hits": 0,
            "application_work_positive": True,
        },
        "assemblies": {
            "actor": actor_mod,
            "hub": hub_mod,
        },
        "activation": {
            "hub_generation": "gen-2",
            "phase": "ready",
            "http_status": 200,
            "listen_addr": "127.0.0.1:41234",
            "deploy_receipt_ok": True,
            "matches_deploy_receipt": True,
            "status_payload": {"phase": "ready", "generation": "gen-2"},
        },
        "smoke": {
            "passed": True,
            "actor_key": harness.SMOKE_ACTOR_KEY,
            "host_header": harness.SMOKE_HOST_HEADER,
            "first_use_latency_s": 0.082,
            "second_call_latency_s": 0.011,
            "calls": [
                {
                    "attempt": 1,
                    "expected_status": "created",
                    "http_status": 200,
                    "parsed_status": "created",
                    "base": "/actor/smoke-actor-1",
                    "body": json.dumps({"status": "created", "base": "/actor/smoke-actor-1"}),
                    "elapsed_s": 0.082,
                },
                {
                    "attempt": 2,
                    "expected_status": "exists",
                    "http_status": 200,
                    "parsed_status": "exists",
                    "base": "/actor/smoke-actor-1",
                    "body": json.dumps({"status": "exists", "base": "/actor/smoke-actor-1"}),
                    "elapsed_s": 0.011,
                },
            ],
        },
        "raw": [],
        "qualified": True,
        "refusals": [],
    }
    return rec


class TestReceiptValidationGates(unittest.TestCase):
    def test_passing_receipt_and_exact_boundaries(self):
        rec = make_passing_receipt(deploy_to_ready_s=45.000, peak_bytes=cg_mod.QUALIFICATION_MEMORY_MAX_BYTES)
        res = harness.judge("validate", rec, require_reference_machine=True, require_clean_harness=True)
        self.assertTrue(res["qualified"], res["refusals"])
        self.assertEqual(res["refusals"], [])

    def test_reject_over_45s_even_when_approval_interval_under_45s(self):
        # Full clock is 46.200 s (> 45 s), while decision_to_ready_s is 34.200 s (< 45 s).
        # Approval-only criteria are retired: this MUST FAIL.
        rec = make_passing_receipt(deploy_to_ready_s=46.200)
        self.assertLess(rec["clock"]["diagnostic"]["decision_to_ready_s"], 45.0)
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("exceeds 45.000s deadline" in r for r in res["refusals"]), res["refusals"])

    def test_reject_45_001s_boundary(self):
        rec = make_passing_receipt(deploy_to_ready_s=45.001)
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])

    def test_reject_retired_approval_only_clock_basis(self):
        rec = make_passing_receipt(deploy_to_ready_s=28.0)
        rec["clock"]["clock_basis"] = "approval_only"
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("approval-only criteria are retired" in r for r in res["refusals"]), res["refusals"])

    def test_reject_approval_deductions_and_deferred_compilation(self):
        rec = make_passing_receipt(deploy_to_ready_s=30.0)
        rec["clock"]["approval_deductions_s"] = 1.25
        rec["clock"]["deferred_compilation_after_ready"] = True
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("deductions are forbidden" in r for r in res["refusals"]))
        self.assertTrue(any("deferred compilation" in r for r in res["refusals"]))

    def test_reject_aggregate_peak_over_2gib(self):
        rec = make_passing_receipt(peak_bytes=cg_mod.QUALIFICATION_MEMORY_MAX_BYTES + 1)
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("aggregate cgroup memory.peak" in r for r in res["refusals"]), res["refusals"])

    def test_reject_max_of_individual_peaks_method(self):
        rec = make_passing_receipt()
        rec["cgroup"]["measurement_method"] = "max_of_individual_peaks"
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("max-of-individual-peaks cannot qualify" in r for r in res["refusals"]), res["refusals"])

    def test_reject_swap_oom_kill_and_escaping_scope(self):
        rec = make_passing_receipt()
        rec["cgroup"]["effective_swap_max_bytes"] = 64 * 1024 * 1024
        rec["cgroup"]["events_delta"]["oom_kill"] = 1
        rec["cgroup"]["escaping_pids"] = [{"pid": 9999, "cgroup": "/sys/fs/cgroup/other"}]
        rec["cgroup"]["killed_participants"] = [{"role": "deploy", "pid": 1002, "signal": 9}]
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("memory.swap.max" in r for r in res["refusals"]))
        self.assertTrue(any("OOM/kill" in r for r in res["refusals"]))
        self.assertTrue(any("escaping processes" in r for r in res["refusals"]))
        self.assertTrue(any("killed participants" in r for r in res["refusals"]))

    def test_reject_dirty_warm_cache_and_app_native_in_kit_or_recipes(self):
        rec = make_passing_receipt()
        rec["cold_start"]["caches_cleared"] = False
        rec["cold_start"]["deploy_cache_files_before_deploy"] = 3
        rec["cold_start"]["recipe_cache_isolated"] = False
        rec["cold_start"]["app_native_objects_in_kit"] = ["lib/churn_actor.o"]
        rec["cold_start"]["app_native_objects_in_recipes"] = ["objects/actor.hirmod"]
        rec["cold_start"]["preflight_before_timing"] = True
        rec["cold_start"]["remote_cache_hits"] = 1
        rec["cold_start"]["warmed_compiler_workers"] = 1
        rec["cold_start"]["sideloaded_artifacts"] = ["extra.so"]
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertGreaterEqual(len(res["refusals"]), 9)

    def test_reject_missing_or_failed_second_smoke_call(self):
        # Missing second call
        rec1 = make_passing_receipt()
        rec1["smoke"]["calls"] = rec1["smoke"]["calls"][:1]
        res1 = harness.judge("validate", rec1)
        self.assertFalse(res1["qualified"])
        self.assertTrue(any("exactly two HTTP" in r for r in res1["refusals"]))

        # Second call returns created instead of exists
        rec2 = make_passing_receipt()
        rec2["smoke"]["calls"][1]["body"] = json.dumps({"status": "created", "base": "/actor/smoke-actor-1"})
        res2 = harness.judge("validate", rec2)
        self.assertFalse(res2["qualified"])
        self.assertTrue(any("smoke call 2 failed" in r for r in res2["refusals"]))

        # Mismatched base across call 1 and call 2
        rec3 = make_passing_receipt()
        rec3["smoke"]["calls"][1]["body"] = json.dumps({"status": "exists", "base": "/actor/other"})
        res3 = harness.judge("validate", rec3)
        self.assertFalse(res3["qualified"])
        self.assertTrue(any("smoke call 2 failed" in r for r in res3["refusals"]))

        # Empty base
        rec4 = make_passing_receipt()
        rec4["smoke"]["calls"][0]["body"] = json.dumps({"status": "created", "base": ""})
        rec4["smoke"]["calls"][1]["body"] = json.dumps({"status": "exists", "base": ""})
        res4 = harness.judge("validate", rec4)
        self.assertFalse(res4["qualified"])

    def test_reject_incomplete_and_mismatched_receipt(self):
        # Missing supplemental timings, mismatched marks, mismatched assembly recipe, zero app work
        rec = make_passing_receipt(deploy_to_ready_s=30.0)
        rec["clock"]["deploy_to_ready_s"] = 10.0  # contradicts marks (30.0s)
        rec["assemblies"]["actor"]["recipe_id"] = "f" * 64  # mismatches fixture.actor_recipe
        rec["work_counters"]["totals"]["app_partitions_lowered"] = 0
        rec["supplemental_timings"]["isolated_receiver_s"] = None
        rec["pins"]["baseline_commit"] = "0" * 40
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertTrue(any("disagrees with marks" in r for r in res["refusals"]))
        self.assertTrue(any("installed actor module identity" in r for r in res["refusals"]))
        self.assertTrue(any("positive application compilation work" in r for r in res["refusals"]))
        self.assertTrue(any("isolated_receiver_s" in r for r in res["refusals"]))
        self.assertTrue(any("baseline_commit mismatch" in r for r in res["refusals"]))

    def test_reject_fixture_downgrade_and_diagnostic_mode(self):
        rec = make_passing_receipt()
        rec["mode"] = "diagnostic"
        rec["pins"]["fixture"]["permitted_children"] = 100
        rec["pins"]["fixture"]["pinned_actor"] = False
        rec["pins"]["fixture"]["sealed_hub_secret"] = False
        rec["pins"]["fixture"]["opt_level"] = "debug"
        res = harness.judge("validate", rec)
        self.assertFalse(res["qualified"])
        self.assertGreaterEqual(len(res["refusals"]), 5)

    def test_compare_mean_cannot_hide_missed_deadline(self):
        base = [make_passing_receipt(deploy_to_ready_s=44.0), make_passing_receipt(deploy_to_ready_s=44.5)]
        # Candidate mean is (38.0 + 46.0)/2 = 42.0 <= 45.0, but cell 1 missed 45.000s!
        cand = [make_passing_receipt(deploy_to_ready_s=38.0), make_passing_receipt(deploy_to_ready_s=46.0)]
        cmp = harness.judge("compare", {"base": base, "candidate": cand})
        self.assertLess(cmp["candidate"]["deploy_to_ready_s"]["mean"], 45.0)
        self.assertFalse(cmp["pass"])
        self.assertEqual(cmp["candidate"]["missed_deadline_count"], 1)


class TestCgroupAndColdStartEnforcement(unittest.TestCase):
    def test_mock_cgroup_v2_parent_limits_events_and_escapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cgroup"
            proc = Path(tmp) / "proc"
            parent = root / "user.slice" / "hirsel_cold_deploy_1.slice"
            child = parent / "scope-1.scope"
            other = root / "user.slice" / "escaped.scope"
            for d in (child, other):
                d.mkdir(parents=True)

            (root / "memory.max").write_text("max\n")
            (parent / "memory.max").write_text(f"{cg_mod.QUALIFICATION_MEMORY_MAX_BYTES}\n")
            (parent / "memory.swap.max").write_text("0\n")
            (parent / "memory.peak").write_text("1048576000\n")
            (parent / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n")

            verified = cg_mod.verify_parent_cgroup(
                child,
                parent_cgroup=parent,
                parent_slice="hirsel_cold_deploy_1.slice",
                require_strict_descendant=True,
                cgroup_root=root,
            )
            self.assertEqual(verified["effective_memory_max_bytes"], cg_mod.QUALIFICATION_MEMORY_MAX_BYTES)
            self.assertEqual(verified["effective_swap_max_bytes"], 0)

            # Escaped child fails closed.
            with self.assertRaises(cg_mod.CgroupPolicyError):
                cg_mod.verify_parent_cgroup(other, parent_cgroup=parent, cgroup_root=root)

            # Swap > 0 fails closed.
            (parent / "memory.swap.max").write_text("4096\n")
            with self.assertRaises(cg_mod.CgroupPolicyError):
                cg_mod.verify_parent_cgroup(child, parent_cgroup=parent, cgroup_root=root)
            (parent / "memory.swap.max").write_text("0\n")

            # Escaping PID detection via mock /proc.
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            (proc / "4242").mkdir(parents=True)
            (proc / "4242" / "cgroup").write_text("0::/user.slice/escaped.scope\n")
            (proc / "4242" / "cmdline").write_bytes(f"hirsel\x00deploy\x00{run_dir}\x00".encode())
            escapes = cg_mod.detect_escaping_pids(parent, run_dir=run_dir, cgroup_root=root, proc_root=proc)
            self.assertEqual(len(escapes), 1)
            self.assertEqual(escapes[0]["pid"], 4242)

            # Events delta check & monotonicity guard.
            before = cg_mod.read_memory_events(parent)
            (parent / "memory.events").write_text("low 0\nhigh 1\nmax 2\noom 0\noom_kill 0\noom_group_kill 0\n")
            after = cg_mod.read_memory_events(parent)
            delta = cg_mod.diff_memory_events(before, after)
            self.assertEqual(delta["max"], 2)
            self.assertEqual(delta["oom"], 0)
            with self.assertRaises(cg_mod.CgroupPolicyError):
                cg_mod.diff_memory_events(after, before)

    def test_cold_start_app_native_object_scanner_and_cache_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            kit = base / "kit"
            recipes = base / "recipes"
            rcache = base / "rcache"
            dcache = base / "dcache"
            for d in (kit / "core-packages", recipes, rcache, dcache):
                d.mkdir(parents=True)

            # Clean platform std object in kit is allowed; clean recipe metadata is allowed.
            (kit / "core-packages" / "std.o").write_bytes(b"ELF-std")
            (recipes / "recipe.bin").write_bytes(b"portable-recipe-json")
            self.assertEqual(harness.scan_for_app_native_objects(kit, is_kit=True), [])
            self.assertEqual(harness.scan_for_app_native_objects(recipes, is_kit=False), [])
            self.assertTrue(harness.verify_isolated_recipe_cache(rcache, dcache))
            self.assertFalse(harness.verify_isolated_recipe_cache(dcache / "sub", dcache))

            # Injecting HIRMOD into recipes or app-specific native object into kit fails closed.
            (recipes / "sneaky.mod").write_bytes(make_valid_hirmod(COMPILER_HEX, ACTOR_RECIPE_HEX))
            (kit / "core-packages" / "churn_actor.o").write_bytes(b"ELF-app")
            self.assertEqual(harness.scan_for_app_native_objects(recipes, is_kit=False), ["sneaky.mod"])
            self.assertEqual(harness.scan_for_app_native_objects(kit, is_kit=True), ["core-packages/churn_actor.o"])


class TestHostLeaseRestoration(unittest.TestCase):
    def test_bazelbox_drain_restores_executor_on_exception(self):
        calls: list[list[str]] = []

        def fake_run(argv, *, timeout=30, check=True):
            calls.append(list(argv))
            if argv[:2] == ["systemctl", "is-active"]:
                return subprocess.CompletedProcess(argv, 0, stdout="active\n", stderr="")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "box.lock"
            with self.assertRaises(RuntimeError):
                with lease_mod.acquire_host_lease(
                    mode="bazelbox-drain",
                    lock_path=lock,
                    run_cmd=fake_run,
                    max_load1=1000.0,
                ) as res:
                    self.assertTrue(res.lock_acquired)
                    self.assertTrue(res.executor_stopped)
                    raise RuntimeError("simulated cell failure")

        self.assertIn(["sudo", "-n", "systemctl", "stop", lease_mod.KILN_EXECUTOR_UNIT], calls)
        self.assertIn(["sudo", "-n", "systemctl", "start", lease_mod.KILN_EXECUTOR_UNIT], calls)
        self.assertIn(["systemctl", "is-active", lease_mod.KILN_EXECUTOR_UNIT], calls)


class TestEndToEndMockedHarnessDryRun(unittest.TestCase):
    def test_end_to_end_mocked_cold_deploy_passes_all_gates(self):
        """Exercise harness.py end-to-end against a fake local hirsel CLI + mock HTTP server + mock cgroup."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kit_dir = root / "kit"
            kit_dir.mkdir()
            fake_hirsel = kit_dir / "hirsel"

            # Create a tiny valid workload matching packed-deployment invariants.
            workload = root / "workload"
            for m in ("actor", "hub"):
                (workload / m).mkdir(parents=True)
                (workload / m / "main.hirsel").write_text(f"// {m}\n")
                (workload / m / "hirsel.hdata").write_text(f"pkg_v1.Package(name: \"local/churn_{m}\")\n")
                (workload / m / "hirsel.lock").write_text(f"lock-{m}\n")

            # Prepare valid HIRMOD blobs for the fake hirsel to drop during op decide.
            actor_hirmod = make_valid_hirmod(COMPILER_HEX, ACTOR_RECIPE_HEX, b"\x11")
            hub_hirmod = make_valid_hirmod(COMPILER_HEX, HUB_RECIPE_HEX, b"\x22")
            (root / "actor.hirmod").write_bytes(actor_hirmod)
            (root / "hub.hirmod").write_bytes(hub_hirmod)

            fake_script = f"""#!/usr/bin/env python3
import http.server, json, os, pathlib, shutil, signal, sys, time

ARGS = sys.argv[1:]
ACTOR_RECIPE = "{ACTOR_RECIPE_HEX}"
HUB_RECIPE = "{HUB_RECIPE_HEX}"
COMPILER = "{COMPILER_HEX}"
ACTOR_BLOB = pathlib.Path("{root / 'actor.hirmod'}")
HUB_BLOB = pathlib.Path("{root / 'hub.hirmod'}")

def state_dir():
    return pathlib.Path(os.getcwd()) / "host"

if ARGS[:2] == ["version", "--json"]:
    print(json.dumps({{"result": {{"version": "0.6.0-mock", "compiler": COMPILER}}}}))
    sys.exit(0)

if ARGS[:1] == ["build"]:
    cs = pathlib.Path(ARGS[ARGS.index("--code-store") + 1])
    cs.mkdir(parents=True, exist_ok=True)
    member = pathlib.Path(ARGS[1]).name
    (cs / f"{{member}}.recipe").write_text(HUB_RECIPE if member == "hub" else ACTOR_RECIPE)
    print(HUB_RECIPE if member == "hub" else ACTOR_RECIPE)
    sys.exit(0)

if ARGS[:2] == ["data", "check"]:
    sys.exit(0)

if ARGS[:2] == ["secret", "recovery-public"]:
    print("rec-pub-1")
    sys.exit(0)

if ARGS[:2] in (["secret", "init"], ["secret", "set"]) or ARGS[:1] == ["login"]:
    sys.exit(0)

if ARGS[:2] == ["dev", "launcher"]:
    st = pathlib.Path(ARGS[ARGS.index("--state") + 1])
    st.mkdir(parents=True, exist_ok=True)
    (st / "operator.sock").write_text("sock")
    listen_file = st / "listen.txt"
    ready_file = st / "ready.flag"
    server = None
    seen_keys = set()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == "/hirsel/status" and ready_file.exists():
                body = json.dumps({{"phase": "ready", "generation": "gen-2"}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(503)
            self.end_headers()
        def do_POST(self):
            if self.path == "/actor":
                key = self.headers.get("x-actor-key", "")
                status = "exists" if key in seen_keys else "created"
                seen_keys.add(key)
                body = json.dumps({{"status": status, "base": f"/actor/{{key}}"}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    stop = False
    def _stop(*_):
        global stop
        stop = True
    signal.signal(signal.SIGTERM, _stop)
    while not stop:
        if server is None and listen_file.exists():
            host, port = listen_file.read_text().strip().split(":")
            server = http.server.HTTPServer((host, int(port)), Handler)
            server.timeout = 0.05
        if server is not None:
            server.handle_request()
        else:
            time.sleep(0.02)
    sys.exit(0)

if ARGS[:1] == ["deploy"]:
    for i, a in enumerate(ARGS):
        if a == "--set" and ARGS[i + 1].startswith("deploy.listen.hub="):
            listen = ARGS[i + 1].split("=", 1)[1]
            (state_dir() / "listen.txt").write_text(listen)
    print(json.dumps({{
        "result": {{
            "roots": [{{
                "operation": "op-1",
                "outcome": {{"kind": "AwaitDecision"}},
                "result": {{"plan_digest": "digest-stage-0"}},
            }}]
        }}
    }}))
    sys.exit(75)

if ARGS[:2] == ["op", "decide"]:
    decision_in = sys.stdin.read()
    mod_dir = state_dir() / "objects" / "modules"
    mod_dir.mkdir(parents=True, exist_ok=True)
    if "digest-stage-0" in decision_in:
        shutil.copy2(ACTOR_BLOB, mod_dir / "actor.mod")
        print(json.dumps({{
            "operation": "op-1",
            "outcome": {{"kind": "AwaitDecision"}},
            "result": {{
                "plan_digest": "digest-stage-1",
                "group": "actor",
                "report": {{"work": {{"installed_object_reads": 30273, "app_partitions_lowered": 2, "std_lowered": 0}}}},
            }},
        }}))
        sys.exit(75)
    shutil.copy2(HUB_BLOB, mod_dir / "hub.mod")
    (state_dir() / "ready.flag").write_text("ready")
    print(json.dumps({{
        "operation": "op-1",
        "outcome": {{"kind": "Completed"}},
        "result": {{
            "generation": "gen-2",
            "group": "hub",
            "report": {{"work": {{"installed_object_reads": 32555, "app_partitions_lowered": 4, "std_lowered": 0}}}},
            "hit_provenance": {{
                "installed_library_reads": 62828,
                "linked_module_hits": 1,
                "trusted_compiler_domain": "local-installation-trusted-compiler",
                "operator_domain_hits": 1,
                "receiver_domain_hits": 1,
                "remote_hits": 0,
                "untrusted_hits": 0,
                "application_work_positive": True,
            }},
        }},
    }}))
    sys.exit(0)

sys.exit(1)
"""
            fake_hirsel.write_text(fake_script)
            fake_hirsel.chmod(fake_hirsel.stat().st_mode | stat.S_IXUSR)

            # Set up mock cgroup v2 parent & empty mock /proc.
            cg_root = root / "sys-cgroup"
            parent_cg = cg_root / "user.slice" / "hirsel_cold_deploy_dry.slice"
            parent_cg.mkdir(parents=True)
            (parent_cg / "memory.max").write_text(f"{cg_mod.QUALIFICATION_MEMORY_MAX_BYTES}\n")
            (parent_cg / "memory.swap.max").write_text("0\n")
            (parent_cg / "memory.peak").write_text("900000000\n")
            (parent_cg / "memory.current").write_text("10000000\n")
            (parent_cg / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n")
            mock_proc = root / "mock-proc"
            mock_proc.mkdir()
            (mock_proc / "meminfo").write_text("MemTotal: 65536000 kB\nCached: 1024000 kB\nBuffers: 256000 kB\n")
            (mock_proc / "loadavg").write_text("0.20 0.15 0.10 1/100 1000\n")

            out_dir = root / "out"
            rc = harness.main([
                "run",
                "--hirsel", str(fake_hirsel),
                "--kit-root", str(kit_dir),
                "--workload", str(workload),
                "--out", str(out_dir),
                "--source-commit", CAND_COMMIT_HEX,
                "--host-mode", "none",
                "--cgroup-mode", "existing",
                "--parent-cgroup", str(parent_cg),
                "--cgroup-root", str(cg_root),
                "--proc-root", str(mock_proc),
                "--install-seconds", "98.5",
                "--isolated-receiver-seconds", "12.4",
            ])
            self.assertEqual(rc, 0)
            rec = json.loads((out_dir / "receipt.json").read_text())
            self.assertTrue(rec["qualified"], rec["refusals"])
            self.assertTrue(rec["smoke"]["passed"])
            self.assertEqual(rec["smoke"]["calls"][0]["parsed_status"], "created")
            self.assertEqual(rec["smoke"]["calls"][1]["parsed_status"], "exists")
            self.assertTrue(rec["assemblies"]["actor"]["identity_verified"])
            self.assertTrue(rec["assemblies"]["hub"]["identity_verified"])
            self.assertEqual(rec["clock"]["clock_basis"], harness.CLOCK_BASIS_FULL)
            self.assertLess(rec["clock"]["deploy_to_ready_s"], 45.0)
            self.assertEqual(rec["cgroup"]["aggregate_peak_bytes"], 900_000_000)

            # Re-validate via CLI entrypoint.
            val_rc = harness.main(["validate", str(out_dir / "receipt.json")])
            self.assertEqual(val_rc, 0)

            # Fail-closed end-to-end test: aggregate peak > 2 GiB must fail qualification (exit 1).
            (parent_cg / "memory.peak").write_text(str(cg_mod.QUALIFICATION_MEMORY_MAX_BYTES + 4096) + "\n")
            out_oom = root / "out-over-2g"
            rc_oom = harness.main([
                "run",
                "--hirsel", str(fake_hirsel),
                "--kit-root", str(kit_dir),
                "--workload", str(workload),
                "--out", str(out_oom),
                "--source-commit", CAND_COMMIT_HEX,
                "--host-mode", "none",
                "--cgroup-mode", "existing",
                "--parent-cgroup", str(parent_cg),
                "--cgroup-root", str(cg_root),
                "--proc-root", str(mock_proc),
                "--install-seconds", "98.5",
                "--isolated-receiver-seconds", "12.4",
            ])
            self.assertEqual(rc_oom, 1)
            rec_oom = json.loads((out_oom / "receipt.json").read_text())
            self.assertFalse(rec_oom["qualified"])
            self.assertTrue(any("aggregate cgroup memory.peak" in r for r in rec_oom["refusals"]))

    def test_cgroup_trampoline_verify_and_record_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cg"
            proc = Path(tmp) / "proc"
            parent = root / "user.slice" / "hirsel_cold_deploy_tramp.slice"
            scope = parent / "run.scope"
            scope.mkdir(parents=True)
            (proc / "self").mkdir(parents=True)
            (proc / "self" / "cgroup").write_text("0::/user.slice/hirsel_cold_deploy_tramp.slice/run.scope\n")
            (parent / "memory.max").write_text(f"{cg_mod.QUALIFICATION_MEMORY_MAX_BYTES}\n")
            (parent / "memory.swap.max").write_text("0\n")
            (parent / "memory.current").write_text("4096\n")
            (parent / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n")

            ev_file = Path(tmp) / "ev.json"
            cfg = {
                "cgroup_root": str(root),
                "max_memory_bytes": cg_mod.QUALIFICATION_MEMORY_MAX_BYTES,
                "max_swap_bytes": 0,
                "parent_slice": "hirsel_cold_deploy_tramp.slice",
                "evidence_file": str(ev_file),
                "require_strict_descendant": True,
            }
            verified = cg_mod.verify_trampoline_and_record(cfg, proc_root=proc)
            self.assertTrue(verified["ancestry_verified"])
            self.assertTrue(verified["limits_verified_before_work"])
            self.assertTrue(ev_file.is_file())

            # Exceeding memory.max must raise CgroupPolicyError before exec.
            (parent / "memory.max").write_text(f"{cg_mod.QUALIFICATION_MEMORY_MAX_BYTES + 1}\n")
            with self.assertRaises(cg_mod.CgroupPolicyError):
                cg_mod.verify_trampoline_and_record(cfg, proc_root=proc)


class TestRecipeBuildResidentContainment(unittest.TestCase):
    def test_recipe_build_cli_calls_disable_resident_worker(self):
        """Recipe builds run outside the 2 GiB parent cgroup, so no CLI call there may leave a resident `hirsel serve`."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workload = root / "workload"
            for member in ("hub", "actor"):
                (workload / member).mkdir(parents=True)
            calls: list[tuple[list[str], dict[str, str]]] = []

            def fake_run(args, *, env, **_kwargs):
                calls.append((list(args), dict(env)))
                recipe = HUB_RECIPE_HEX if "hub" in str(args[2]) else ACTOR_RECIPE_HEX
                return subprocess.CompletedProcess(args, 0, stdout=recipe + "\n", stderr="")

            with mock.patch.object(harness.subprocess, "run", side_effect=fake_run), \
                    mock.patch.object(harness, "_merge_code_stores"), \
                    mock.patch.object(harness, "render_g33_stack", return_value="stack\n"), \
                    mock.patch.object(harness, "collect_fixture_pins", return_value={}):
                harness.build_portable_recipes(Path("/bin/hirsel"), workload, root / "work", jobs=1)

            self.assertEqual([c[0][1] for c in calls], ["build", "build", "data"])
            for args, env in calls:
                self.assertEqual(env.get("HIRSEL_NO_RESIDENT"), "1", args)


class PortableDelivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(HERE.parent / "actor-churn"))
        try:
            import portable
            cls.driver = portable
        finally:
            sys.path.pop(0)

    def test_schedule_is_the_denominator_even_when_actors_never_open(self):
        with tempfile.TemporaryDirectory() as work:
            out = Path(work)
            def write(name, events):
                (out / name).write_text("".join(json.dumps(e) + "\n" for e in events))
            write("plan.jsonl", [{}, [0, 0, 0, [[10, 0], [20, 1]]], [1, 1, 0, [[15, 0]]]])
            write("opens.jsonl", [[0, 1, 0, 5, None]])
            write("writes.jsonl", [[0, 0, 12, 21, None], [0, 1, 20, 1021, None]])
            d = self.driver.delivery(out, 10)
            self.assertEqual([d[k] for k in ("planned", "opened", "sent", "unsent", "late")], [3, 2, 2, 1, 1])
            self.assertEqual(d["create_planned_p99_ns"], 11_000_000)
            self.assertEqual(d["create_send_p99_ns"], 9_000_000)
            self.assertFalse(self.driver.qualified(d))

    def test_counts_require_admission_and_verified_durable_state_even_below_one_percent(self):
        good = dict(planned=100, opened=100, sent=100, acknowledged=100, unsent=0, late=1,
                    errors=0, admission_errors=0, first_durable_ack_ok=True, state_verified=True)
        self.assertTrue(self.driver.qualified(good))
        for change in (dict(opened=99), dict(late=2), dict(unsent=1), dict(admission_errors=1),
                       dict(acknowledged=99), dict(first_durable_ack_ok=False), dict(state_verified=False)):
            self.assertFalse(self.driver.qualified(good | change))

    def test_recovery_requires_all_distinct_rows_with_their_acknowledged_values(self):
        with tempfile.TemporaryDirectory() as work:
            written, read = Path(work) / "written", Path(work) / "read"
            rows = [dict(key=str(i // 16), row=i % 16, acknowledged=i, recovered=i) for i in range(32)]
            written.write_text(json.dumps(rows))
            read.write_text(json.dumps(rows[::-1]))
            self.assertTrue(self.driver.verified_rows(written, read))
            for bad in (rows[:-1], rows[:-1] + [rows[0]], rows[:-1] + [rows[-1] | dict(recovered=0)]):
                read.write_text(json.dumps(bad))
                with self.assertRaises(RuntimeError):
                    self.driver.verified_rows(written, read)



# A host whose launcher starts a process in a session of its own that ignores SIGTERM.
TEARDOWN = """import os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import portable
tree = "setsid bash -c 'trap \\"\\" TERM; while :; do sleep 1; done' & exec sleep 300"
portable.subject.launcher_argv = lambda *_: ["bash", "-c", tree]
portable.subject.count_group = lambda *_: ["sleep", "300"]
portable.subject.stop_on_signal()
host = portable.Host(None, Path(sys.argv[2]), None, dict(os.environ), "0", "127.0.0.1:1")
try:
    while len([p for f in host.group.rglob("cgroup.procs") for p in f.read_text().split()]) < 3:
        time.sleep(0.02)
    print(host.group, flush=True)
    if sys.argv[3] == "error":
        raise RuntimeError("deployment failed")
    if sys.argv[3] == "wait":
        time.sleep(300)
finally:
    host.stop()
"""


@unittest.skipIf(subprocess.run(["systemctl", "--user", "show", "-p", "Version"], capture_output=True).returncode,
                 "no systemd user manager")
class HostTeardown(unittest.TestCase):
    def test_no_process_of_the_host_outlives_the_harness(self):
        for mode, number in (("return", None), ("error", None), ("wait", signal.SIGTERM), ("wait", signal.SIGKILL)):
            with self.subTest(mode=mode, signal=number), tempfile.TemporaryDirectory() as work:
                harness_run = subprocess.Popen([sys.executable, "-B", "-c", TEARDOWN, str(HERE), work, mode],
                                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                group = Path(harness_run.stdout.readline().strip())
                self.assertTrue(group.name.startswith("colddeploy"), "the host did not start")
                if number:
                    harness_run.send_signal(number)
                harness_run.wait(timeout=30)
                harness_run.stdout.close()
                deadline = time.monotonic() + (15 if number == signal.SIGKILL else 0)
                while group.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertFalse(group.exists(), f"{group} still holds processes")


if __name__ == "__main__":
    unittest.main()
