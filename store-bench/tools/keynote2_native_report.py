#!/usr/bin/env python3
"""Compare native keynote2 cells: Hirsel send-once against stock SpacetimeDB, and nothing else.

    keynote2_native_report.py CELL_DIR... > comparison.md

A ratio needs matched envelopes and an equal number of replicates of both engines. Recovered
cells keep replies for retries, which stock SpacetimeDB does not, so they are reported as a cost
over send-once and never as a score against SpacetimeDB. Any row that fails refuses the report.
"""

import json
from pathlib import Path
from statistics import median
import sys

ENVELOPE = ("sdk_mode", "accounts", "alpha", "clients", "seconds", "warmup", "place_cpus", "driver_cpus",
            "device", "placement", "memory_policy")
STARTS = {"send-once": "OnceStart", "recovered": "NumberedStart"}


class Incomparable(RuntimeError):
    """The cells do not support the requested comparison."""


def check(row):
    """Refuse a row that is not a complete, exact and durable measurement."""
    name = f"{row['arm']} {row['inflight']}"
    if row["failed"] or any(row["failures"]) or any(row["warmup_failures"]):
        raise Incomparable(f"{name}: failed transfers {row['failures']} {row['warmup_failures']}")
    if not row["ack_checksum"] or row["ack_checksum"] != row["balances"]["checksum"]:
        raise Incomparable(f"{name}: acknowledged transfers do not reproduce every balance")
    if not row["reopen"]["ok"] or row["reopen"]["totals"] != row["balances"]:
        raise Incomparable(f"{name}: SIGKILL reopen did not keep every balance")
    if not row["placement"]:
        raise Incomparable(f"{name}: no observed CPU and memory limits (run with --strict-limits)")
    if row["arm"] == "spacetimedb":
        transport = row.get("measured_transport") or {}
        seen = transport.get("handshakes") or []
        if transport.get("confirmed_reads") is not True or len(seen) != row["clients"]:
            raise Incomparable(f"{name}: no confirmed-read handshake for every measured connection")
    elif set(row["wire"]["starts"]) != {STARTS[row["arm"]]}:
        raise Incomparable(f"{name}: sent {row['wire']['starts']}")


def compare(rows):
    """Matched groups per depth, with the per-replicate ratios in run order."""
    if not rows:
        raise Incomparable("no cells")
    for row in rows:
        check(row)
    first = rows[0]
    for row in rows[1:]:
        for key in ENVELOPE:
            if row.get(key) != first.get(key):
                raise Incomparable(f"{row['arm']} {row['inflight']}: {key} is {row.get(key)}, "
                                   f"{first['arm']} {first['inflight']} ran with {first.get(key)}")
    depths = {}
    for row in sorted(rows, key=lambda r: r["start_ms"]):
        depths.setdefault(row["inflight"], {}).setdefault(row["arm"], []).append(row)
    out = {}
    for depth, arms in depths.items():
        for arm, cells in arms.items():
            if len({(c["driver_sha256"], c["place_sha256"]) for c in cells}) != 1:
                raise Incomparable(f"{arm} {depth}: replicates used different binaries")
        group = {"order": [r["arm"] for r in sorted(sum(arms.values(), []), key=lambda r: r["start_ms"])]}
        once, stock, recovered = (arms.get(a, []) for a in ("send-once", "spacetimedb", "recovered"))
        if once or stock:
            if len(once) != len(stock):
                raise Incomparable(f"depth {depth}: {len(once)} send-once cells against {len(stock)} SpacetimeDB cells")
            pairs = [a["tps"] / b["tps"] for a, b in zip(once, stock)]
            group["send_once_over_spacetimedb"] = {
                "tps": median(c["tps"] for c in once) / median(c["tps"] for c in stock),
                "pairs": pairs,
                "p99_ms": median(c["p99_ms"] for c in once) / median(c["p99_ms"] for c in stock)}
        if recovered and once:
            group["recovered_over_send_once"] = {
                "tps": median(c["tps"] for c in recovered) / median(c["tps"] for c in once)}
        out[depth] = group
    return out


def line(row):
    peak = row["server_memory_peak"]
    acks = row["acks_per_write"]
    cycles = f"{row['server_pmu']['cycles'] / row['samples']:,.0f}" if row["server_pmu"] else "-"
    return (f"| {row['arm']} | {row['inflight']} | {row['tps']:,.1f} | {row['p50_ms']:.3f} | {row['p99_ms']:.3f} | "
            f"{peak['rss_kib'] / 1024:.1f} | {peak['cgroup_bytes'] / 2**20:.1f} | {cycles} | "
            f"{f'{acks:.3f}' if acks else '-'} | {row['failed']} | {row['place_cpu_percent'] / 100:.2f} | "
            f"{row['driver_cpu_total_percent'] / 100:.2f} |")


HEADER = ("| Arm | Inflight | TPS | p50 ms | p99 ms | Peak RSS MiB | Cgroup peak MiB | Cycles/ack | Acks/write | "
          "Failed | Server cores | Client cores |\n|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")


def markdown(rows):
    result = compare(rows)
    ordered = sorted(rows, key=lambda r: r["start_ms"])
    parts = ["## Hirsel send-once and stock SpacetimeDB, matched", "", HEADER,
             *(line(r) for r in ordered if r["arm"] != "recovered"), ""]
    for depth, group in result.items():
        if ratio := group.get("send_once_over_spacetimedb"):
            pairs = ", ".join(f"{p:.3f}x" for p in ratio["pairs"])
            parts.append(f"- Inflight {depth}: send-once / SpacetimeDB is **{ratio['tps']:.3f}x** TPS on medians "
                         f"(pairs {pairs}) and {ratio['p99_ms']:.3f}x p99.")
    recovered = [r for r in ordered if r["arm"] == "recovered"]
    if recovered:
        parts += ["", "## Hirsel recovered FIFO (not comparable with stock SpacetimeDB)", "", HEADER,
                  *(line(r) for r in recovered), ""]
        for depth, group in result.items():
            if cost := group.get("recovered_over_send_once"):
                parts.append(f"- Inflight {depth}: recovery and one FIFO per client leave {cost['tps']:.3f}x of send-once TPS.")
    return "\n".join(parts) + "\n"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    try:
        print(markdown([json.loads((Path(d) / "cell.json").read_text()) for d in sys.argv[1:]]), end="")
    except (Incomparable, OSError) as err:
        sys.exit(f"refused: {err}")
