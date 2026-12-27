"""Replay the keynote2 reporting and interval-sampler regressions without a live run."""
import json
from pathlib import Path
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import keynote2_run as bench
import keynote2_stdb as stdb
from keynote2_split import ack_checksum


SUITE = Path(__file__).resolve().parents[1]
PATCH = SUITE / "engines/keynote2/patches/0010-Use-elapsed-time-for-keynote2-interval-rates.patch"
CELL = "a0-off-c32"


class AccountOracleTest(unittest.TestCase):
    def test_equal_totals_do_not_hide_a_credit_to_the_wrong_account(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(bench, "ACCOUNTS", 3):
            receipt = Path(directory) / "driver-0.json"
            deltas = receipt.with_suffix(".json.deltas")
            deltas.write_bytes(struct.pack("<3d", -1, 1, 0))
            correct = ack_checksum([receipt])
            deltas.write_bytes(struct.pack("<3d", -1, 0, 1))
            self.assertNotEqual(ack_checksum([receipt]), correct)


def row(engine, round=0, **changes):
    base = dict(engine=engine, round=round, position=int(engine != "hirsel"), cell=CELL,
                alpha=0, inflight="off", clients=32, verify_ok=True, wall_s=1,
                server_cpu_s=[1], server_mem_peak=[0], interference={"verdict": "PASS"},
                result={"tps": 100 if engine == "hirsel" else 200, "p50_ms": 1,
                        "p99_ms": 2, "p999_ms": 3, "failed": 0})
    if engine.startswith("hirsel") and "readback" not in changes:
        storage = "matched" if engine == "hirsel-matched" else "memory" if engine == "hirsel-memclient" else "node"
        base["readback"] = {"store": "/tmp/hirsel-store", "client_storage": storage, "ok": True}
    base.update(changes)
    return base


PIN = bench.manifest_pin()["rust_module"]
RUST_PEER = {
    "attestation": {"host_type": "Wasm",
                    "program_hash": "0x" + bytes.fromhex(PIN["artifact"]["keccak256"])[::-1].hex()},
    "provenance": {"artifact": PIN["artifact"]},
    "transport": [{"protocol": "v3.bsatn.spacetimedb", "extensions": "",
                   "query": {"compression": "None", "confirmed": "true"}, "connections": 32}],
}


def latency_record(intended, launch_lag, completion_latency):
    return intended, intended + launch_lag, intended + completion_latency, 0


def write_latency_records(path, records):
    path.write_bytes(b"".join(struct.pack("<4Q", *record) for record in records))


def nonzero_cells(matrix):
    return {(r, c): n for r, row in enumerate(matrix) for c, n in enumerate(row) if n}


def marginals(matrix):
    return ([sum(row) for row in matrix],
            [sum(row[c] for row in matrix) for c in range(len(matrix[0]))])


class ReceiptTests(unittest.TestCase):
    def replay(self, rows, *, rounds=1, audits=None, load_start=0):
        host = dict(stamp="current", scale=1, rounds=rounds,
                    engines=list(dict.fromkeys(r["engine"] for r in rows)),
                    k2_seconds=300, k2_warmup=30, cpus="0", k2_client_cpus="1",
                    memory_max="1G", load_start=load_start)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            (out / "raw.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            if audits is not None:
                (out / "interference.json").write_text(json.dumps(audits))
            (out / "host.json").write_text(json.dumps(host))
            bench.summarize(out)
            return (out / "SUMMARY.md").read_text()

    def test_missing_verdict(self):
        rows = [row("hirsel", i) for i in range(3)]
        for r in rows:
            del r["interference"]
        audits = [dict(engine="hirsel", round=i, cell=CELL, verdict="PASS") for i in (2, 0)]
        summary = self.replay(rows, rounds=3, audits=audits)
        for round in (0, 2):
            self.assertIn(f"| hirsel | {round} | PASS |", summary)
        self.assertIn("hirsel r1 a0-off-c32: interference gate unknown", summary)
        self.assertIn("| hirsel | 100 ± 0 (100–100)", summary)

    def test_conflicting_verdict(self):
        audit = dict(engine="hirsel", round=0, cell=CELL, verdict="FAIL")
        summary = self.replay([row("hirsel")], audits=[audit])
        self.assertIn("interference gate unknown (conflicting interference verdicts)", summary)
        self.assertIn("| hirsel | dropped (see round details)", summary)

    def test_incomplete_peer_rounds(self):
        data = [row("hirsel", i) for i in range(2)]
        data.append(row("spacetimedb", client={"stdb_confirmed_reads": True}))
        summary = self.replay(data, rounds=2)
        self.assertIn("No case had complete, qualified rounds for Hirsel and a durable peer.", summary)
        self.assertNotIn("| tps |", summary)

    def test_fixed_arrival_rounds_include_misses_and_drain(self):
        rows = []
        for rnd, acked, p99 in [(0, 100, 3_000_000), (1, 99, 5_000_000), (2, 90, None)]:
            r = row("hirsel", rnd)
            r.update(cell="a0-rate250-c32", rate=250, fixed_arrival=dict(
                offered=100, admitted=99 if rnd == 2 else 100, acked=acked,
                unsent=int(rnd == 2), acked_in_drain=1, saturated=rnd == 2,
                latency_ns=dict(p50=1_000_000, p99=p99, p999=None)))
            rows.append(r)
        summary = self.replay(rows + [row("hirsel")], rounds=3)
        self.assertIn("pipelining off", summary)
        self.assertIn("| hirsel | median | 100 | 100 | 99 | 0 | 1 | 1.000 | 5.000 | — |", summary)
        self.assertIn("| hirsel | r2 SAT | 100 | 99 | 90 | 1 | 1 | 1.000 | — | — |", summary)
        self.assertNotIn("| hirsel | median |", self.replay(rows[:2], rounds=3))

    def test_fixed_arrival_saturation_uses_all_arrivals(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rate.latency"
            for acked in (95, 94):
                path.write_bytes(struct.pack("<4Q", 10, 12, 20, 0) * acked)
                m = bench.fixed_arrival_metrics(path, 100, dict(
                    samples=90, completed_total=acked, admitted=98, failed=98 - acked))
                self.assertEqual((m["admitted"], m["acked"], m["unsent"]), (98, acked, 2))
                self.assertEqual(m["acked_in_drain"], acked - 90)
                self.assertEqual(m["saturated"], acked == 94)
                self.assertEqual(m["latency_ns"]["p50"], 10)
                self.assertIsNone(m["latency_ns"]["p99"])

    def test_fixed_arrival_joint_tail_attributes_equal_marginals(self):
        first = [latency_record(0, 500_000, 50_000_000),
                 latency_record(1_000_000_000, 5_000_000, 500_000_000)]
        second = [latency_record(0, 500_000, 500_000_000),
                  latency_record(1_000_000_000, 5_000_000, 50_000_000)]
        result = dict(samples=1, completed_total=2, admitted=3, failed=1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rate.latency"
            metrics = []
            for records in (first, second):
                write_latency_records(path, records)
                metrics.append(bench.fixed_arrival_metrics(path, 4, result))

        joints = [m["latency_joint"]["launch_by_completion"] for m in metrics]
        self.assertEqual(nonzero_cells(joints[0]), {(0, 2): 1, (1, 3): 1})
        self.assertEqual(nonzero_cells(joints[1]), {(0, 3): 1, (1, 2): 1})
        self.assertNotEqual(joints[0], joints[1])
        self.assertEqual(marginals(joints[0]), marginals(joints[1]))
        m = metrics[0]
        finite = sum(map(sum, joints[0]))
        self.assertEqual(finite, m["acked"])
        self.assertEqual(m["admitted_without_timely_ok"], 1)
        self.assertEqual(finite + m["unsent"] + m["admitted_without_timely_ok"], m["offered"])
        self.assertEqual(m["acked_in_drain"], 1)

    def test_fixed_arrival_rejects_issue_before_intended(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rate.latency"
            write_latency_records(path, [(10, 9, 20, 0)])
            with self.assertRaisesRegex(ValueError, "before its intended time"):
                bench.fixed_arrival_metrics(path, 1, dict(
                    samples=1, completed_total=1, admitted=1, failed=0))

    def test_historical_label(self):
        peer = row("spacetimedb", client={"stdb_confirmed_reads": True}, readback=RUST_PEER,
                   sample_origin={"stamp": "20261127T005216Z"})
        summary = self.replay([row("hirsel"), peer])
        self.assertIn("| tps | 100.00 | spacetimedb 200.00 | 2.0× | historical baseline: 20261127T005216Z |",
                      summary)
        peer["sample_origin"]["stamp"] = "current"
        self.assertIn("| tps | 100.00 | spacetimedb 200.00 | 2.0× | Same session |",
                      self.replay([row("hirsel"), peer]))

    def test_postgres_full_page_writes(self):
        settings = dict(fsync="on", synchronous_commit="on", full_page_writes="on",
                        default_transaction_isolation="serializable", transaction_isolation="serializable")
        for full_page_writes in ("on", "off", None):
            with self.subTest(full_page_writes=full_page_writes):
                data = dict(settings, full_page_writes=full_page_writes)
                if full_page_writes is None:
                    del data["full_page_writes"]
                summary = self.replay([row("node-pg", readback={"pg_settings": data})])
                self.assertEqual("node-pg r0 a0-off-c32: durability read-back:" in summary,
                                 full_page_writes != "on")

    def test_convex_header(self):
        sqlite = [str(byte) for byte in b"SQLite format 3\x00"] + ["16", "0", "1", "1"]
        engine = SimpleNamespace(work=SUITE)
        cases = ((0, sqlite, True), (1, [], False), (0, sqlite[:19], False),
                 (0, ["0"] * 18 + ["1", "1"], False), (0, sqlite[:18] + ["2", "2"], False))
        from unittest.mock import patch
        for status, fields, valid in cases:
            with self.subTest(status=status, fields=fields):
                result = SimpleNamespace(returncode=status, stdout=" ".join(fields), stderr="unreadable")
                with patch.dict(bench.IMAGES, postgres="pinned"), patch.object(bench.base, "sh", return_value=result):
                    readback = bench.Engine.convex_readback(engine)
                summary = self.replay([row("convex", readback=readback)])
                self.assertEqual("convex r0 a0-off-c32: durability read-back:" not in summary, valid)

    def test_durability_counts_and_legacy(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "probe.trace"
            trace.with_suffix(".log").touch()
            trace.write_text("READY\n@completed[1, store, j-1]: 7\n@completed[0, store, j-1.end]: 2\n"
                             "@completed[0, store, MANIFEST.tmp]: 3\nDONE\n")
            counts = bench.durability.summarize("hirsel", trace)
        evidence = dict(acks=50, **counts)
        summary = self.replay([row("hirsel", probe=evidence, cell_probe=evidence),
                               row("hirsel", 1, probe={"acks": 50, "file_syncs_per_1k_acks": 125.25})],
                              rounds=2)
        self.assertIn("ext4-completed-durability-v1", summary)
        self.assertIn("| hirsel | 0 | round | synchronous write completion | 50 | 7 | 0 | 0 |", summary)
        self.assertIn("| hirsel | 0 | a0-off-c32 | explicit sync completion | 50 | 0 | 2 | 3 |", summary)
        self.assertIn("| hirsel | 1 | round | `file_syncs_per_1k_acks` | 125.25 |", summary)

    def test_spacetimedb_peer_admission(self):
        unconfirmed = dict(RUST_PEER, transport=[dict(RUST_PEER["transport"][0], query={"confirmed": "false"})])
        javascript = dict(RUST_PEER, attestation={"host_type": "Js", "program_hash": "0x01"})
        cases = (({"stdb_confirmed_reads": True}, RUST_PEER, True),
                 ({"stdb_confirmed_reads": False}, RUST_PEER, False),
                 ({"stdb_confirmed_reads": True}, {}, False),  # a recorded JavaScript-reducer row
                 ({"stdb_confirmed_reads": True}, javascript, False),
                 ({"stdb_confirmed_reads": True}, unconfirmed, False))
        for client, readback, admitted in cases:
            with self.subTest(client=client, readback=readback):
                summary = self.replay([row("spacetimedb", client=client, readback=readback)])
                self.assertEqual("spacetimedb r0 a0-off-c32: durability read-back:" not in summary, admitted)

    def test_spacetimedb_native_rust_protocol_separation(self):
        native_ok = dict(RUST_PEER, transport=[{
            "protocol": stdb.NATIVE_WS_PROTOCOL, "extensions": "",
            "query": {"compression": "None", "confirmed": "true"}, "connections": 32,
        }])
        native_unconfirmed = dict(native_ok, transport=[dict(native_ok["transport"][0], query={"confirmed": "false"})])
        native_missing = dict(native_ok, transport=[dict(native_ok["transport"][0], query={"compression": "None"})])
        wrong_hash = dict(native_ok, attestation={"host_type": "Wasm", "program_hash": "0x" + "00" * 32})
        javascript = dict(native_ok, attestation={"host_type": "Js", "program_hash": native_ok["attestation"]["program_hash"]})

        self.assertEqual(stdb.row_problems(native_ok, PIN, protocol=stdb.NATIVE_WS_PROTOCOL), {})
        self.assertIn("transport", stdb.row_problems(native_ok, PIN))  # Product v3 refuses native v2
        self.assertIn("transport", stdb.row_problems(RUST_PEER, PIN, protocol=stdb.NATIVE_WS_PROTOCOL))  # Native v2 refuses v3
        self.assertIn("transport", stdb.row_problems(native_unconfirmed, PIN, protocol=stdb.NATIVE_WS_PROTOCOL))
        self.assertIn("transport", stdb.row_problems(native_missing, PIN, protocol=stdb.NATIVE_WS_PROTOCOL))
        self.assertIn("attestation", stdb.row_problems(wrong_hash, PIN, protocol=stdb.NATIVE_WS_PROTOCOL))
        self.assertIn("attestation", stdb.row_problems(javascript, PIN, protocol=stdb.NATIVE_WS_PROTOCOL))

        ok_audit = [{"opens": [{"path": f"/v1/database/{stdb.DATABASE}/subscribe",
                                "protocol": stdb.NATIVE_WS_PROTOCOL, "query": {"confirmed": "true"}}]}]
        bad_audit = [{"opens": [{"path": f"/v1/database/{stdb.DATABASE}/subscribe",
                                 "protocol": stdb.NATIVE_WS_PROTOCOL, "query": {"confirmed": "false"}}]}]
        self.assertEqual(stdb.admit_transport(ok_audit, protocol=stdb.NATIVE_WS_PROTOCOL)[0]["protocol"],
                         stdb.NATIVE_WS_PROTOCOL)
        with self.assertRaises(stdb.Refused):
            stdb.admit_transport(bad_audit, protocol=stdb.NATIVE_WS_PROTOCOL)
        with self.assertRaises(stdb.Refused):
            stdb.admit_transport(ok_audit)  # Product v3 refuses native v2 audit

    def test_program_hash_convention(self):
        # Keccak-256 test vectors; the server prints the digest as a little-endian u256.
        self.assertEqual(stdb.keccak256(b"").hex(),
                         "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(stdb.keccak256(b"abc").hex(),
                         "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45")
        self.assertEqual(stdb.program_hash(b""),
                         "0x70a4855d04d8fa7b3b2782ca53b600e5c003c7dcb27d7e923c23f7860146d2c5")

    def test_hirsel_durability_readback_enforced(self):
        self.assertIn("readback", bench.readback_problems("hirsel", {}, {}))
        self.assertIn("client_storage", bench.readback_problems(
            "hirsel-matched", {"store": "/tmp/s", "client_storage": "memory"}, {}))
        self.assertEqual(bench.readback_problems(
            "hirsel", {"store": "/tmp/s", "client_storage": "node", "ok": True}, {}), {})
        self.assertEqual(bench.readback_problems(
            "hirsel-matched", {"store": "/tmp/s", "client_storage": "matched", "ok": True}, {}), {})

    def test_load_gate_thresholds(self):
        self.assertEqual(bench.base.LOAD_GATE, 0.25)
        self.assertEqual(bench.base.NOISY_LOAD, 0.25)


class IntervalTests(unittest.TestCase):
    def run_sampler(self, ticks, end_at, final_samples):
        # Project the runner hunks from the patch and execute the actual callback with a fake clock.
        runner = PATCH.read_text().split("--- a/src/core/types.ts", 1)[0]
        source = "\n".join(line[1:] for line in runner.splitlines()[2:] if line.startswith((" ", "+")))
        setup = source.split("// === per-second time-series tracking ===", 1)[1].split(
            "// Track when workers reach end of test window", 1)[0]
        finish = source.split("clearInterval(intervalTimer);", 1)[1].split("return { start", 1)[0]
        script = f"""
const start = 100;
const endAt = {end_at};
let now = start;
const performance = {{now: () => now}};
let tick;
const setInterval = callback => {{ tick = callback; }};
const hdr = {{build: () => ({{getValueAtPercentile: () => 1000, reset() {{}}}})}};
{setup}
for (const [time, samples] of {json.dumps(ticks)}) {{
  now = time;
  intervalCount += samples;
  tick();
}}
intervalCount += {final_samples};
{{
{finish}
console.log(JSON.stringify(series));
"""
        # The finish hunk contains the closing brace after clearInterval.
        result = subprocess.check_output(["node", "--input-type=module-typescript", "-"],
                                         input=script, text=True)
        return json.loads(result)

    def test_fractional_tick_uses_real_duration(self):
        series = self.run_sampler([[1350, 125]], end_at=2700, final_samples=135)
        self.assertEqual([(r.get("durationSec"), r["tSec"], r["samples"], r["tps"]) for r in series],
                         [(1.25, 1.25, 125, 100), (1.35, 2.6, 135, 100)])

    def test_late_tick_does_not_move_measured_end(self):
        series = self.run_sampler([[1100, 100], [3000, 150]], end_at=2600, final_samples=0)
        self.assertEqual([(r["tSec"], r["samples"], r["tps"]) for r in series],
                         [(1, 100, 100), (2.5, 150, 100)])


if __name__ == "__main__":
    unittest.main()
