#!/usr/bin/env python3
"""Matched interleaved timing harness for the data-structures benchmark suite.

The harness intentionally runs one timed process at a time.  Every child is
pinned to the same logical CPU, languages are rotated within each benchmark
case, and only the drivers' internally reported operation time is scored.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import html
import json
import math
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULT_DIR = ROOT / "results" / "linux-x86_64"
RAW_JSONL = RESULT_DIR / "raw-timing.jsonl"
TIMINGS_JSON = RESULT_DIR / "timings.json"
SUMMARY_MD = RESULT_DIR / "summary.md"
REPORT_HTML = RESULT_DIR / "report.html"

DS_ORDER = [
    "btree",
    "dlist",
    "hashmap",
    "heap",
    "radix",
    "rbtree",
    "rtree",
    "skiplist",
    "unionfind",
]
OFFICIAL_SIZES = {
    "btree": 4_000_000,
    "dlist": 3_000_000,
    "hashmap": 2_000_000,
    "heap": 3_000_000,
    "radix": 1_500_000,
    "rbtree": 1_500_000,
    "rtree": 400_000,
    "skiplist": 1_250_000,
    "unionfind": 4_000_000,
}
LANGS = ["c", "cpp", "rust", "zig", "go", "hirsel"]
LANG_LABEL = {
    "c": "C",
    "cpp": "C++",
    "rust": "Rust",
    "zig": "Zig",
    "go": "Go",
    "hirsel": "Hirsel",
}
REPS = 3
WARMUP = 1
DRIVER_TIMEOUT_S = 1800


def load_cases() -> dict[str, list[str]]:
    cases: dict[str, list[str]] = {}
    for ds in DS_ORDER:
        path = ROOT / "benchmarks" / ds / "lang" / "rust" / "driver.rs"
        text = path.read_text()
        match = re.search(r"const\s+CASES\s*:\s*\[[^\]]+\]\s*=\s*\[(.*?)\];", text, re.S)
        if not match:
            raise SystemExit(f"error: cannot find CASES in {path}")
        found = re.findall(r'"([^"]+)"', match.group(1))
        if len(found) != 10 or len(set(found)) != 10:
            raise SystemExit(f"error: expected 10 distinct cases in {path}, got {found!r}")
        cases[ds] = found
    return cases


def read_cpu_times() -> dict[int, tuple[int, int]]:
    out: dict[int, tuple[int, int]] = {}
    for line in Path("/proc/stat").read_text().splitlines():
        if not line.startswith("cpu") or line.startswith("cpu "):
            continue
        parts = line.split()
        cpu = int(parts[0][3:])
        values = [int(x) for x in parts[1:]]
        idle = values[3] + values[4]
        total = sum(values)
        out[cpu] = (idle, total)
    return out


def parse_cpu_list(text: str) -> list[int]:
    cpus: set[int] = set()
    for part in text.strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = int(start_text), int(end_text)
            if end < start:
                raise ValueError(f"invalid CPU range {part!r}")
            cpus.update(range(start, end + 1))
        else:
            cpus.add(int(part))
    return sorted(cpus)


def read_smt_siblings(cpu: int) -> list[int]:
    path = Path("/sys/devices/system/cpu") / f"cpu{cpu}" / "topology" / "thread_siblings_list"
    siblings = parse_cpu_list(path.read_text())
    if cpu not in siblings:
        raise ValueError(f"{path}: incomplete CPU topology")
    return siblings


def measure_cpu_busy(interval_s: float) -> dict[int, float]:
    first = read_cpu_times()
    time.sleep(interval_s)
    second = read_cpu_times()
    busy: dict[int, float] = {}
    for cpu in sorted(set(first) & set(second)):
        idle_delta = second[cpu][0] - first[cpu][0]
        total_delta = second[cpu][1] - first[cpu][1]
        busy[cpu] = 0.0 if total_delta <= 0 else max(0.0, min(1.0, 1.0 - idle_delta / total_delta))
    return busy


def choose_quiet_core(interval_s: float = 1.0) -> tuple[int, dict[int, float], dict[str, Any]]:
    busy = measure_cpu_busy(interval_s)
    affinity = sorted(os.sched_getaffinity(0))
    groups: dict[tuple[int, ...], list[int]] = {}
    for cpu in affinity:
        siblings = tuple(read_smt_siblings(cpu))
        groups.setdefault(siblings, []).append(cpu)

    candidates = []
    for siblings, members in groups.items():
        available_cpus = sorted(set(members))
        measurable_cpus = [cpu for cpu in available_cpus if cpu in busy]
        sibling_busy = {cpu: busy[cpu] for cpu in siblings if cpu in busy}
        if not measurable_cpus or len(sibling_busy) != len(siblings):
            continue
        busy_values = list(sibling_busy.values())
        candidates.append(
            {
                "core": min(measurable_cpus, key=lambda cpu: (busy[cpu], -cpu)),
                "siblings": list(siblings),
                "available_cpus": available_cpus,
                "sibling_busy_fraction": sibling_busy,
                "missing_sibling_measurements": [cpu for cpu in siblings if cpu not in busy],
                "max_busy": max(busy_values),
                "mean_combined_busy": sum(busy_values) / len(busy_values),
            }
        )
    if not candidates:
        raise SystemExit("error: no CPU in the current affinity mask can be benchmarked")

    # A busy SMT sibling shares the physical core's front end and execution
    # resources with the pinned benchmark.  Therefore score physical cores by
    # their worst sibling first, not merely by the logical CPU we will pin.
    selected = min(
        candidates,
        key=lambda candidate: (candidate["max_busy"], candidate["mean_combined_busy"], -candidate["core"]),
    )
    candidates.sort(key=lambda candidate: candidate["siblings"])
    selection = {
        "method": "lowest maximum SMT sibling busy fraction; ties use mean combined sibling busy, then higher logical CPU number",
        "sample_interval_seconds": interval_s,
        "core": selected["core"],
        "selected_physical_core": selected,
        "physical_core_candidates": candidates,
    }
    return int(selected["core"]), busy, selection


def physical_core_candidate(selection: dict[str, Any], cpu: int) -> dict[str, Any]:
    for candidate in selection["physical_core_candidates"]:
        if cpu in candidate["available_cpus"]:
            return candidate
    raise SystemExit(f"error: no physical-core selection information for logical CPU {cpu}")


def format_candidate_utilization(candidate: dict[str, Any]) -> str:
    parts = []
    for cpu in candidate["siblings"]:
        fraction = candidate["sibling_busy_fraction"].get(cpu)
        if fraction is None:
            parts.append(f"CPU {cpu} busy=unknown idle=unknown")
        else:
            parts.append(f"CPU {cpu} busy={fraction:.1%} idle={1.0 - fraction:.1%}")
    return ", ".join(parts)


def format_core_selection(core: int, selection: dict[str, Any]) -> str:
    candidate = physical_core_candidate(selection, core)
    siblings = ",".join(str(cpu) for cpu in candidate["siblings"])
    return (
        f"physical core SMT siblings {siblings}: {format_candidate_utilization(candidate)}; "
        f"max sibling busy={candidate['max_busy']:.1%}, "
        f"mean combined sibling busy={candidate['mean_combined_busy']:.1%}"
    )


def metadata_smt_utilization(metadata: dict[str, Any]) -> str:
    busy = metadata["selected_core_smt_busy_fraction_1s"]
    idle = metadata["selected_core_smt_idle_fraction_1s"]
    parts = []
    for cpu in metadata["selected_core_smt_siblings"]:
        key = str(cpu)
        if key in busy and key in idle:
            parts.append(f"CPU {cpu} {busy[key]:.1%} busy/{idle[key]:.1%} idle")
        else:
            parts.append(f"CPU {cpu} utilization unknown")
    return ", ".join(parts)


def loadavg() -> list[float]:
    return [round(x, 3) for x in os.getloadavg()]


def json_rows(output: str, source: str) -> list[dict[str, Any]]:
    rows = []
    for lineno, line in enumerate(output.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("row is not an object")
            for key in ("case", "n", "rep", "warmup", "ops", "ns", "checksum", "verify"):
                if key not in row:
                    raise ValueError(f"missing key {key}")
        except Exception as exc:
            raise ValueError(f"{source}, line {lineno}: {exc}") from exc
        rows.append(row)
    return rows


def executable(ds: str, lang: str) -> Path:
    return ROOT / "build" / ds / lang / "driver"


def validate_timed_rows(rows: list[dict[str, Any]], ds: str, case: str, n: int) -> list[dict[str, Any]]:
    if len(rows) != REPS + WARMUP:
        raise ValueError(f"expected {REPS + WARMUP} rows, got {len(rows)}")
    timed = []
    for row in rows:
        if row["case"] != case or row["n"] != n:
            raise ValueError(f"row case/n mismatch: {row!r}")
        if row["warmup"] is False:
            timed.append(row)
    if len(timed) != REPS:
        raise ValueError(f"expected {REPS} timed rows, got {len(timed)}")
    if sorted(int(row["rep"]) for row in rows) != list(range(REPS + WARMUP)):
        raise ValueError(f"unexpected rep indices: {[row['rep'] for row in rows]!r}")
    return timed


def run_one(
    ds: str,
    case: str,
    lang: str,
    n: int,
    core: int,
    physical_core: dict[str, Any],
) -> dict[str, Any]:
    exe = executable(ds, lang)
    cmd = ["taskset", "-c", str(core), str(exe), case, str(n), str(REPS), str(WARMUP)]
    started_wall = time.monotonic()
    started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    record: dict[str, Any] = {
        "ds": ds,
        "case": case,
        "lang": lang,
        "n": n,
        "reps": REPS,
        "warmup": WARMUP,
        "core": core,
        "core_smt_siblings": physical_core["siblings"],
        "initial_core_smt_busy_fraction_1s": json_fraction_map(physical_core["sibling_busy_fraction"]),
        "initial_core_smt_idle_fraction_1s": json_fraction_map(physical_core["sibling_busy_fraction"], invert=True),
        "started_at": started_at,
        "command": cmd,
    }
    try:
        proc = subprocess.run(
            cmd,
            cwd=exe.parent,
            text=True,
            capture_output=True,
            timeout=DRIVER_TIMEOUT_S,
            check=False,
        )
        record["wall_ms"] = round((time.monotonic() - started_wall) * 1000.0, 3)
        record["returncode"] = proc.returncode
        record["stderr_tail"] = proc.stderr[-2000:]
        record["stdout_lines"] = len(proc.stdout.splitlines())
        if proc.returncode != 0:
            record["error"] = f"driver exited {proc.returncode}"
            return record
        try:
            rows = json_rows(proc.stdout, f"{ds}/{case}/{lang}")
            timed = validate_timed_rows(rows, ds, case, n)
        except ValueError as exc:
            record["error"] = str(exc)
            record["stdout_tail"] = proc.stdout[-2000:]
            return record
        record["rows"] = [
            {
                "rep": int(row["rep"]),
                "warmup": bool(row["warmup"]),
                "ops": int(row["ops"]),
                "ns": int(row["ns"]),
                "checksum": str(row["checksum"]),
                "verify": str(row["verify"]),
            }
            for row in rows
        ]
        record["timed"] = [
            {
                "rep": int(row["rep"]),
                "ops": int(row["ops"]),
                "ns": int(row["ns"]),
                "checksum": str(row["checksum"]),
                "verify": str(row["verify"]),
            }
            for row in timed
        ]
        record["median_ns"] = int(statistics.median(row["ns"] for row in timed))
        record["ok"] = True
        return record
    except subprocess.TimeoutExpired as exc:
        record["wall_ms"] = round((time.monotonic() - started_wall) * 1000.0, 3)
        record["error"] = f"driver timed out after {DRIVER_TIMEOUT_S}s"
        record["stdout_tail"] = (exc.stdout or "")[-2000:] if isinstance(exc.stdout, str) else ""
        record["stderr_tail"] = (exc.stderr or "")[-2000:] if isinstance(exc.stderr, str) else ""
        return record
    except OSError as exc:
        record["wall_ms"] = round((time.monotonic() - started_wall) * 1000.0, 3)
        record["error"] = f"cannot execute driver: {exc}"
        return record


def identity(exe: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    try:
        build = json.loads(exe.with_name("build.json").read_text())
    except (OSError, ValueError):
        build = {}
    flags = build.get("build_flags") if isinstance(build, dict) and build.get("binary_sha256") == digest else None
    return {
        "binary_sha256": digest,
        "build_flags": flags,
        "host": [platform.node(), metadata["kernel"], metadata["machine"], metadata["cpu_model"]],
        "core_smt_siblings": metadata["selected_core_smt_siblings"],
        "topology": [[cpu, read_smt_siblings(cpu)] for cpu in sorted(os.sched_getaffinity(0))],
    }


def valid_cached(record: dict[str, Any], ds: str, case: str, lang: str, n: int, core: int,
                 current: dict[str, Any]) -> bool:
    flags = current.get("build_flags")
    return (
        record.get("ok") is True
        and record.get("ds") == ds
        and record.get("case") == case
        and record.get("lang") == lang
        and record.get("n") == n
        and record.get("reps") == REPS
        and record.get("warmup") == WARMUP
        and record.get("core") == core
        and isinstance(current.get("binary_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", current["binary_sha256"]) is not None
        and isinstance(flags, list) and bool(flags) and all(isinstance(f, str) and f for f in flags)
        and isinstance(current.get("host"), list) and len(current["host"]) == 4
        and all(isinstance(v, str) and v and v != "unknown" for v in current["host"])
        and all(current.get(k) and record.get(k) == current[k]
                for k in ("binary_sha256", "build_flags", "host", "topology", "core_smt_siblings"))
        and isinstance(record.get("initial_core_smt_busy_fraction_1s"), dict)
        and isinstance(record.get("timed"), list)
        and len(record["timed"]) == REPS
    )


def append_raw(record: dict[str, Any]) -> None:
    with RAW_JSONL.open("a") as f:
        f.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")


def load_cached() -> dict[tuple[str, str, str], dict[str, Any]]:
    cached: dict[tuple[str, str, str], dict[str, Any]] = {}
    if not RAW_JSONL.exists():
        return cached
    for line in RAW_JSONL.read_text().splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        key = (str(record.get("ds")), str(record.get("case")), str(record.get("lang")))
        cached[key] = record
    return cached


def fingerprint(row: dict[str, Any]) -> tuple[int, str, str]:
    return int(row["ops"]), str(row["checksum"]), str(row["verify"])


def verify_fingerprints(runs: list[dict[str, Any]], cases: dict[str, list[str]]) -> dict[str, Any]:
    by_key = {(r["ds"], r["case"], r["lang"]): r for r in runs}
    group_details = []
    groups_checked = 0
    timed_rows_checked = 0
    mismatching_rows = 0
    missing = []
    for ds in DS_ORDER:
        for case in cases[ds]:
            groups_checked += 1
            entries = []
            for lang in LANGS:
                record = by_key.get((ds, case, lang))
                if record is None or record.get("ok") is not True:
                    missing.append({"ds": ds, "case": case, "lang": lang})
                    continue
                for row in record["timed"]:
                    timed_rows_checked += 1
                    entries.append((lang, int(row["rep"]), fingerprint(row)))
            variants: dict[tuple[int, str, str], list[str]] = collections.defaultdict(list)
            for lang, rep, fp in entries:
                variants[fp].append(f"{lang}/rep{rep}")
            if len(variants) > 1:
                modal_count = max(len(v) for v in variants.values())
                bad_rows = sum(len(v) for v in variants.values() if len(v) != modal_count)
                if len(variants) == len(entries):
                    bad_rows = len(entries)
                mismatching_rows += bad_rows
                group_details.append(
                    {
                        "ds": ds,
                        "case": case,
                        "variant_count": len(variants),
                        "variants": [
                            {
                                "ops": fp[0],
                                "checksum": fp[1],
                                "verify": fp[2],
                                "runs": holders,
                            }
                            for fp, holders in sorted(variants.items(), key=lambda item: (-len(item[1]), item[0]))
                        ],
                    }
                )
    mismatch_groups = len(group_details)
    ok = mismatch_groups == 0 and not missing
    return {
        "ok": ok,
        "groups_checked": groups_checked,
        "timed_rows_checked": timed_rows_checked,
        "mismatch_groups": mismatch_groups,
        "mismatching_rows": mismatching_rows,
        "missing_runs": missing,
        "mismatches": group_details,
    }


def successful_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in runs if r.get("ok") is True]


def geomean(values: list[float]) -> float | None:
    if not values or any(v <= 0 or not math.isfinite(v) for v in values):
        return None
    return math.exp(sum(math.log(v) for v in values) / len(values))


def compute_scores(runs: list[dict[str, Any]], cases: dict[str, list[str]]) -> dict[str, Any]:
    ok = successful_runs(runs)
    medians: dict[str, dict[str, dict[str, float]]] = {lang: {ds: {} for ds in DS_ORDER} for lang in LANGS}
    for record in ok:
        medians[record["lang"]][record["ds"]][record["case"]] = record["median_ns"] / 1e6

    ds_geo: dict[str, dict[str, float | None]] = {lang: {} for lang in LANGS}
    ds_fastest: dict[str, float | None] = {}
    ds_ratio: dict[str, dict[str, float | None]] = {lang: {} for lang in LANGS}
    for lang in LANGS:
        for ds in DS_ORDER:
            vals = [medians[lang][ds].get(case) for case in cases[ds]]
            ds_geo[lang][ds] = geomean([v for v in vals if v is not None]) if all(v is not None for v in vals) else None
    for ds in DS_ORDER:
        vals = [ds_geo[lang][ds] for lang in LANGS if ds_geo[lang][ds] is not None]
        ds_fastest[ds] = min(vals) if vals else None
        for lang in LANGS:
            value = ds_geo[lang][ds]
            ds_ratio[lang][ds] = None if value is None or ds_fastest[ds] is None else value / ds_fastest[ds]

    overall: dict[str, float | None] = {}
    for lang in LANGS:
        vals = [ds_geo[lang][ds] for ds in DS_ORDER]
        overall[lang] = geomean([v for v in vals if v is not None]) if all(v is not None for v in vals) else None
    present = [v for v in overall.values() if v is not None]
    fastest_overall = min(present) if present else None
    overall_ratio = {
        lang: None if overall[lang] is None or fastest_overall is None else overall[lang] / fastest_overall
        for lang in LANGS
    }
    hirsel_vs_peer = {}
    for peer in ["c", "cpp", "rust", "zig", "go"]:
        hirsel_vs_peer[f"hirsel/{peer}"] = (
            None
            if overall.get("hirsel") is None or overall.get(peer) is None
            else overall["hirsel"] / overall[peer]
        )

    per_ds_hirsel_vs_peer: dict[str, dict[str, float | None]] = {}
    for ds in DS_ORDER:
        per_ds_hirsel_vs_peer[ds] = {}
        for peer in ["c", "cpp", "rust", "zig", "go"]:
            per_ds_hirsel_vs_peer[ds][f"hirsel/{peer}"] = (
                None
                if ds_geo["hirsel"][ds] is None or ds_geo[peer][ds] is None
                else ds_geo["hirsel"][ds] / ds_geo[peer][ds]
            )

    return {
        "case_medians_ms": medians,
        "ds_geomean_ms": ds_geo,
        "ds_fastest_ms": ds_fastest,
        "ds_ratio_vs_fastest": ds_ratio,
        "overall_geomean_ms": overall,
        "overall_fastest_ms": fastest_overall,
        "overall_ratio_vs_fastest": overall_ratio,
        "overall_hirsel_divided_by_peer": hirsel_vs_peer,
        "per_ds_hirsel_divided_by_peer": per_ds_hirsel_vs_peer,
    }


def count_lines(path: Path) -> int:
    with path.open("r", errors="replace") as f:
        return sum(1 for _ in f)


def compute_loc() -> dict[str, dict[str, dict[str, int]]]:
    out: dict[str, dict[str, dict[str, int]]] = {}
    ext = {"c": ".c", "cpp": ".cpp", "rust": ".rs", "zig": ".zig", "go": ".go", "hirsel": ".hirsel"}
    for ds in DS_ORDER:
        out[ds] = {}
        for lang in LANGS:
            driver = ROOT / "benchmarks" / ds / "lang" / lang / f"driver{ext[lang]}"
            sol_dir = ROOT / "benchmarks" / ds / "solutions" / "gemini-4-neon_high" / lang
            solution_files = sorted(p for p in sol_dir.iterdir() if p.is_file() and p.name != "generation.log")
            out[ds][lang] = {
                "solution": sum(count_lines(p) for p in solution_files),
                "driver": count_lines(driver),
                "solution_files": len(solution_files),
            }
    return out


def command_version(cmd: list[str], lines: int = 1) -> str:
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, timeout=10)
        text = (proc.stdout or proc.stderr).strip().splitlines()
        return " | ".join(text[:lines]) if text else f"exit {proc.returncode}"
    except Exception as exc:
        return f"unavailable: {exc}"


def toolchain_versions() -> dict[str, str]:
    zig = ROOT / ".toolchains" / "zig" / "zig"
    go = ROOT / ".toolchains" / "go" / "bin" / "go"
    hirsel = Path(os.environ.get("HIRSEL", "hirsel"))
    return {
        "c": command_version(["clang", "--version"]),
        "cpp": command_version(["clang++", "--version"]),
        "rust": command_version(["rustc", "--version"]),
        "zig": command_version([str(zig if zig.exists() else "zig"), "version"]),
        "go": command_version([str(go if go.exists() else "go"), "version"]),
        "hirsel": command_version([str(hirsel), "--version"], lines=2),
    }


def json_fraction_map(values: dict[int, float], invert: bool = False) -> dict[str, float]:
    return {
        str(cpu): round((1.0 - fraction) if invert else fraction, 5)
        for cpu, fraction in sorted(values.items())
    }


def json_physical_core_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "siblings": candidate["siblings"],
        "available_cpus": candidate["available_cpus"],
        "preferred_logical_cpu": candidate["core"],
        "sibling_busy_fraction_1s": json_fraction_map(candidate["sibling_busy_fraction"]),
        "sibling_idle_fraction_1s": json_fraction_map(candidate["sibling_busy_fraction"], invert=True),
        "missing_sibling_measurements": candidate["missing_sibling_measurements"],
        "max_busy_fraction_1s": round(candidate["max_busy"], 5),
        "mean_combined_busy_fraction_1s": round(candidate["mean_combined_busy"], 5),
    }


def host_metadata(
    core: int,
    busy: dict[int, float],
    selection: dict[str, Any],
    started: dt.datetime,
) -> dict[str, Any]:
    cpu_model = "unknown"
    for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
        if line.startswith("model name"):
            cpu_model = line.split(":", 1)[1].strip()
            break
    mem_total_kib = None
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            mem_total_kib = int(line.split()[1])
            break
    selected_physical = physical_core_candidate(selection, core)
    selected_busy = busy.get(core, 0.0)
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "kernel": platform.release(),
        "python": platform.python_version(),
        "cpu_model": cpu_model,
        "logical_cpus_total": len(read_cpu_times()),
        "logical_cpus_available": len(os.sched_getaffinity(0)),
        "memory_total_kib": mem_total_kib,
        "selected_core": core,
        "selected_core_smt_siblings": selected_physical["siblings"],
        "selected_core_busy_fraction_1s": round(selected_busy, 5),
        "selected_core_idle_fraction_1s": round(1.0 - selected_busy, 5),
        "selected_core_smt_busy_fraction_1s": json_fraction_map(selected_physical["sibling_busy_fraction"]),
        "selected_core_smt_idle_fraction_1s": json_fraction_map(selected_physical["sibling_busy_fraction"], invert=True),
        "selected_physical_core_max_busy_fraction_1s": round(selected_physical["max_busy"], 5),
        "selected_physical_core_mean_combined_busy_fraction_1s": round(selected_physical["mean_combined_busy"], 5),
        "quietest_sampled_core": selection["core"],
        "quietest_sampled_core_smt_siblings": selection["selected_physical_core"]["siblings"],
        "cpu_busy_fraction_1s": {str(k): round(v, 5) for k, v in sorted(busy.items())},
        "physical_core_selection": {
            "method": selection["method"],
            "sample_interval_seconds": selection["sample_interval_seconds"],
            "candidates": [json_physical_core_candidate(c) for c in selection["physical_core_candidates"]],
        },
        "loadavg_start": loadavg(),
        "started_at": started.isoformat(),
    }


def fmt_ms(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 100:
        return f"{value:,.1f}"
    if value >= 10:
        return f"{value:,.2f}"
    return f"{value:,.3f}"


def fmt_ratio(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}x"


def ranking_rows(scores: dict[str, Any]) -> list[tuple[str, float, float]]:
    rows = []
    for lang in LANGS:
        value = scores["overall_geomean_ms"].get(lang)
        ratio = scores["overall_ratio_vs_fastest"].get(lang)
        if value is not None and ratio is not None:
            rows.append((lang, value, ratio))
    rows.sort(key=lambda row: row[1])
    return rows


def write_markdown(
    scores: dict[str, Any],
    verification: dict[str, Any],
    metadata: dict[str, Any],
    cases: dict[str, list[str]],
    loc: dict[str, dict[str, dict[str, int]]],
    toolchains: dict[str, str],
    elapsed_s: float,
) -> None:
    lines: list[str] = []
    lines.append("# ben-chmarks.com/gemini-neon data-structures — Linux x86-64 results")
    lines.append("")
    lines.append(f"Generated: `{metadata['finished_at']}`")
    lines.append("")
    lines.append("## Overall ranking")
    lines.append("")
    lines.append("| rank | language | overall geometric mean | ratio vs fastest |")
    lines.append("|---:|---|---:|---:|")
    for idx, (lang, value, ratio) in enumerate(ranking_rows(scores), 1):
        lines.append(f"| {idx} | {LANG_LABEL[lang]} | {fmt_ms(value)} ms | {ratio:.2f}x |")
    lines.append("")
    lines.append("Hirsel time divided by each peer overall: " + ", ".join(
        f"**Hirsel/{LANG_LABEL[peer]} = {fmt_ratio(scores['overall_hirsel_divided_by_peer'].get('hirsel/' + peer))}**"
        for peer in ["c", "cpp", "rust", "zig", "go"]
    ))
    lines.append("")
    lines.append("## Data-structure geometric means")
    lines.append("")
    header = "| data structure | " + " | ".join(LANG_LABEL[x] for x in LANGS) + " |"
    lines.append(header)
    lines.append("|---|" + "---:|" * len(LANGS))
    for ds in DS_ORDER:
        cells = []
        for lang in LANGS:
            ms = scores["ds_geomean_ms"][lang][ds]
            ratio = scores["ds_ratio_vs_fastest"][lang][ds]
            cells.append(f"{fmt_ms(ms)} ms ({fmt_ratio(ratio)})")
        lines.append(f"| `{ds}` | " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("Ratios in parentheses are relative to the fastest language for that data structure.")
    lines.append("")
    lines.append("## Verification")
    lines.append("")
    status = "PASS" if verification["ok"] else "FLAGGED"
    lines.append(
        f"- Fingerprint verification: **{status}** — {verification['timed_rows_checked']} timed rows in "
        f"{verification['groups_checked']} `(data structure, case)` groups; "
        f"{verification['mismatch_groups']} groups with mismatches."
    )
    lines.append(f"- Missing or failed runs: **{len(verification['missing_runs'])}**")
    if verification["mismatch_groups"]:
        lines.append("- Mismatch details are in `timings.json` under `verification.mismatches`.")
    lines.append("")
    lines.append("## Method, host, and caveats")
    lines.append("")
    lines.append(
        f"- Driver CLI: `<case|all> <n> <reps> <warmup>` in all six languages; this run used `{REPS}` timed reps after `{WARMUP}` warmup rep for each process."
    )
    lines.append(
        "- Languages were run one process at a time and interleaved per `(data structure, case)` with rotating language order. Every process was pinned with "
        f"`taskset -c {metadata['selected_core']}`."
    )
    lines.append(
        f"- Host: {metadata['cpu_model']}, {metadata['logical_cpus_total']} logical CPUs "
        f"({metadata['logical_cpus_available']} available to this harness), kernel `{metadata['kernel']}`. "
        f"Load average at start `{metadata['loadavg_start']}`, at end `{metadata['loadavg_end']}`. "
        f"Selected CPU {metadata['selected_core']} was {metadata['selected_core_busy_fraction_1s']:.1%} busy in the initial 1s sample; "
        f"physical-core SMT utilization was {metadata_smt_utilization(metadata)}."
    )
    lines.append(
        "- This host was shared with other agent/build work during the run. Rotation and pinning reduce bias, but the absolute times should be treated as shared-host measurements rather than isolated-lab numbers."
    )
    lines.append(
        "- Hirsel uses 0 `unsafe` with bounds/overflow/admission checks enabled; the C/C++/Rust/Zig benchmark rules permit `unsafe` or raw-pointer implementations."
    )
    lines.append(f"- Wall clock for the measured harness run: {elapsed_s / 60:.1f} minutes.")
    lines.append("")
    lines.append("## Official benchmark sizes")
    lines.append("")
    lines.append("| data structure | n | cases |")
    lines.append("|---|---:|---|")
    for ds in DS_ORDER:
        lines.append(f"| `{ds}` | {OFFICIAL_SIZES[ds]:,} | {len(cases[ds])} |")
    lines.append("")
    lines.append("## Solution LOC")
    lines.append("")
    lines.append("| data structure | " + " | ".join(LANG_LABEL[x] for x in LANGS) + " |")
    lines.append("|---|" + "---:|" * len(LANGS))
    for ds in DS_ORDER:
        lines.append(f"| `{ds}` | " + " | ".join(str(loc[ds][lang]["solution"]) for lang in LANGS) + " |")
    lines.append("")
    lines.append("Physical lines in solution files (C includes its header; generation logs excluded).")
    lines.append("")
    lines.append("## Toolchains")
    lines.append("")
    for lang in LANGS:
        lines.append(f"- **{LANG_LABEL[lang]}**: `{toolchains[lang]}`")
    lines.append("")
    lines.append(f"Machine-readable data: `timings.json`. HTML report: `report.html`.")
    SUMMARY_MD.write_text("\n".join(lines) + "\n")


def html_bar_width(value: float, maximum: float) -> float:
    if maximum <= 0:
        return 0.0
    return max(2.0, min(100.0, value / maximum * 100.0))


def write_html(
    scores: dict[str, Any],
    verification: dict[str, Any],
    metadata: dict[str, Any],
    cases: dict[str, list[str]],
    loc: dict[str, dict[str, dict[str, int]]],
    toolchains: dict[str, str],
    elapsed_s: float,
) -> None:
    rank = ranking_rows(scores)
    max_overall = max((value for _, value, _ in rank), default=1.0)
    e = html.escape

    def lang_cell(lang: str) -> str:
        cls = " class=\"hirsel-name\"" if lang == "hirsel" else ""
        return f"<td{cls}>{e(LANG_LABEL[lang])}</td>"

    ranking_html = []
    for idx, (lang, value, ratio) in enumerate(rank, 1):
        width = html_bar_width(value, max_overall)
        classes = "bar hirsel-bar" if lang == "hirsel" else "bar"
        first = " <span class=\"badge\">fastest</span>" if idx == 1 else ""
        ranking_html.append(
            f"<tr class=\"{'hirsel-row' if lang == 'hirsel' else ''}\"><td>{idx}</td>{lang_cell(lang)}"
            f"<td class=\"num\">{fmt_ms(value)} ms</td><td class=\"num\">{ratio:.2f}x</td>"
            f"<td class=\"barcell\"><div class=\"{classes}\" style=\"width:{width:.2f}%\"></div></td><td>{first}</td></tr>"
        )

    matrix_rows = []
    for ds in DS_ORDER:
        cells = []
        fastest_lang = min(
            (lang for lang in LANGS if scores["ds_geomean_ms"][lang][ds] is not None),
            key=lambda lang: scores["ds_geomean_ms"][lang][ds],
            default=None,
        )
        for lang in LANGS:
            ms = scores["ds_geomean_ms"][lang][ds]
            ratio = scores["ds_ratio_vs_fastest"][lang][ds]
            cls = []
            if lang == "hirsel":
                cls.append("hirsel-cell")
            if lang == fastest_lang:
                cls.append("fastest-cell")
            cls_attr = f" class=\"{' '.join(cls)}\"" if cls else ""
            cells.append(f"<td{cls_attr}><strong>{fmt_ms(ms)}</strong><span class=\"ratio\">{fmt_ratio(ratio)}</span></td>")
        matrix_rows.append(f"<tr><th><code>{ds}</code></th>{''.join(cells)}</tr>")

    case_tables = []
    for ds in DS_ORDER:
        rows = []
        for case in cases[ds]:
            cells = []
            for lang in LANGS:
                value = scores["case_medians_ms"][lang][ds].get(case)
                cls = " class=\"hirsel-cell num\"" if lang == "hirsel" else " class=\"num\""
                cells.append(f"<td{cls}>{fmt_ms(value)}</td>")
            rows.append(f"<tr><th><code>{e(case)}</code></th>{''.join(cells)}</tr>")
        case_tables.append(
            f"<details><summary><code>{ds}</code> per-case medians (ms)</summary>"
            f"<table><thead><tr><th>case</th>{''.join(f'<th>{e(LANG_LABEL[x])}</th>' for x in LANGS)}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></details>"
        )

    loc_rows = []
    for ds in DS_ORDER:
        loc_rows.append(
            f"<tr><th><code>{ds}</code></th>" + "".join(
                f"<td class=\"num{' hirsel-cell' if lang == 'hirsel' else ''}\">{loc[ds][lang]['solution']}</td>"
                for lang in LANGS
            ) + "</tr>"
        )

    ratio_items = "".join(
        f"<li>Hirsel/{e(LANG_LABEL[peer])}: <strong>{fmt_ratio(scores['overall_hirsel_divided_by_peer'].get('hirsel/' + peer))}</strong></li>"
        for peer in ["c", "cpp", "rust", "zig", "go"]
    )
    toolchain_items = "".join(
        f"<li><strong>{e(LANG_LABEL[lang])}</strong> <code>{e(toolchains[lang])}</code></li>" for lang in LANGS
    )
    size_items = "".join(
        f"<li><code>{ds}</code>: n = {OFFICIAL_SIZES[ds]:,}</li>" for ds in DS_ORDER
    )

    verification_status = "PASS" if verification["ok"] else "FLAGGED"
    verification_class = "pass" if verification["ok"] else "fail"
    mismatch_note = ""
    if verification["mismatch_groups"]:
        mismatch_note = f"<p class=\"failtext\">{verification['mismatch_groups']} fingerprint groups differ; see timings.json for exact variants.</p>"

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Hirsel data-structures benchmark — Linux x86-64</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #f7f8fb; --panel: #ffffff; --text: #17202a; --muted: #607080;
  --border: #d9e0e8; --accent: #2563eb; --accent-soft: #dbeafe;
  --hirsel: #7c3aed; --hirsel-soft: #ede9fe; --good: #047857; --bad: #b91c1c;
  --bar: #60a5fa; --code: #eef2f7;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0c1117; --panel: #151c24; --text: #e6edf3; --muted: #93a4b5;
    --border: #2b3947; --accent: #60a5fa; --accent-soft: #142a45;
    --hirsel: #c4b5fd; --hirsel-soft: #2d2352; --good: #34d399; --bad: #f87171;
    --bar: #3b82f6; --code: #0f1620;
  }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 32px; background: var(--bg); color: var(--text); font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.45; }}
main {{ max-width: 1180px; margin: 0 auto; }}
h1 {{ margin: 0 0 6px; font-size: 2rem; letter-spacing: -0.025em; }}
h2 {{ margin: 34px 0 12px; font-size: 1.28rem; }}
p.subtitle {{ margin: 0 0 22px; color: var(--muted); }}
section, details {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 18px; margin: 14px 0; box-shadow: 0 1px 2px rgb(0 0 0 / 0.04); }}
details {{ padding: 12px 16px; }}
summary {{ cursor: pointer; font-weight: 650; }}
table {{ width: 100%; border-collapse: collapse; margin: 8px 0; font-variant-numeric: tabular-nums; }}
th, td {{ padding: 8px 9px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: middle; }}
th {{ font-weight: 650; }}
td.num, th.num {{ text-align: right; }}
tr:last-child td, tr:last-child th {{ border-bottom: 0; }}
code {{ background: var(--code); border-radius: 5px; padding: 0.1em 0.32em; }}
.barcell {{ width: 34%; }}
.bar {{ height: 13px; border-radius: 999px; background: linear-gradient(90deg, var(--bar), var(--accent)); min-width: 2px; }}
.hirsel-bar {{ background: linear-gradient(90deg, #a78bfa, var(--hirsel)); }}
.hirsel-row td, .hirsel-cell {{ background: var(--hirsel-soft); }}
.hirsel-name {{ color: var(--hirsel); font-weight: 750; }}
.fastest-cell {{ outline: 2px solid var(--good); outline-offset: -2px; }}
.badge {{ display: inline-block; border-radius: 999px; padding: 2px 8px; font-size: 0.78rem; color: var(--good); border: 1px solid currentColor; }}
.ratio {{ display: block; color: var(--muted); font-size: 0.82rem; margin-top: 2px; }}
.pass {{ color: var(--good); font-weight: 750; }}
.fail, .failtext {{ color: var(--bad); font-weight: 700; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 14px; }}
.small {{ color: var(--muted); font-size: 0.9rem; }}
ul.compact {{ margin: 8px 0; padding-left: 22px; }}
footer {{ color: var(--muted); margin-top: 26px; font-size: 0.86rem; }}
@media (max-width: 760px) {{ body {{ padding: 14px; }} section {{ overflow-x: auto; }} }}
</style>
</head>
<body>
<main>
<h1>Hirsel data-structures benchmark</h1>
<p class="subtitle">ben-chmarks.com/gemini-neon workloads · Linux x86-64 · generated {e(metadata['finished_at'])}</p>

<section>
<h2>Overall ranking</h2>
<table>
<thead><tr><th>rank</th><th>language</th><th class="num">overall geomean</th><th class="num">ratio vs fastest</th><th>relative time</th><th></th></tr></thead>
<tbody>{''.join(ranking_html)}</tbody>
</table>
<ul class="compact">{ratio_items}</ul>
<p class="small">Overall score is the geometric mean of the nine per-data-structure geometric means, weighted equally.</p>
</section>

<section>
<h2>9 × 6 geometric-mean matrix</h2>
<table>
<thead><tr><th>data structure</th>{''.join(f'<th>{e(LANG_LABEL[x])}</th>' for x in LANGS)}</tr></thead>
<tbody>{''.join(matrix_rows)}</tbody>
</table>
<p class="small">Each cell is the geometric mean of that data structure's 10 case medians, with the ratio against that row's fastest language underneath. Green outline marks fastest; purple marks Hirsel.</p>
</section>

<section>
<h2>Verification and fairness</h2>
<p>Fingerprint verification: <span class="{verification_class}">{verification_status}</span> — {verification['timed_rows_checked']} timed rows across {verification['groups_checked']} groups; {verification['mismatch_groups']} mismatching groups; {len(verification['missing_runs'])} missing/failed runs.</p>
{mismatch_note}
<ul>
<li>All six languages execute the exact same PRNG-generated workloads and are checked by identical <code>(ops, checksum, verify)</code> fingerprints for every timed repetition.</li>
<li>One process runs at a time. Language order rotates within every <code>(data structure, case)</code> pair so host-load noise is distributed symmetrically.</li>
<li>Every timed binary is pinned to logical CPU <code>{metadata['selected_core']}</code> via <code>taskset</code>; that CPU was {metadata['selected_core_busy_fraction_1s']:.1%} busy during the initial one-second sample, with physical-core SMT utilization {e(metadata_smt_utilization(metadata))}.</li>
<li>Driver convention is identical across all six languages: <code>&lt;case|all&gt; &lt;n&gt; &lt;reps&gt; &lt;warmup&gt;</code>. This run used {REPS} timed repetitions after {WARMUP} warmup repetition per process.</li>
<li>Hirsel uses 0 <code>unsafe</code> with bounds/overflow/admission checks enabled, whereas the C/C++/Rust/Zig benchmark rules permit <code>unsafe</code> or raw-pointer implementations.</li>
</ul>
</section>

<div class="grid">
<section>
<h2>Host</h2>
<ul>
<li>{e(metadata['cpu_model'])}</li>
<li>Kernel <code>{e(metadata['kernel'])}</code>, machine <code>{e(metadata['machine'])}</code></li>
<li>{metadata['logical_cpus_total']} logical CPUs total; {metadata['logical_cpus_available']} available to this harness</li>
<li>Load average at start <code>{metadata['loadavg_start']}</code>; at end <code>{metadata['loadavg_end']}</code></li>
<li>Measured harness wall time: {elapsed_s / 60:.1f} minutes</li>
</ul>
<p class="small">Caveat: this was a shared host with other agent/build work. Pinning and rotation reduce systematic bias, but these are not isolated-lab absolute timings.</p>
</section>
<section>
<h2>Official sizes</h2>
<ul>{size_items}</ul>
</section>
</div>

<h2>Per-case medians</h2>
{''.join(case_tables)}

<section>
<h2>Solution lines of code</h2>
<table>
<thead><tr><th>data structure</th>{''.join(f'<th>{e(LANG_LABEL[x])}</th>' for x in LANGS)}</tr></thead>
<tbody>{''.join(loc_rows)}</tbody>
</table>
<p class="small">Physical lines in solution files; C includes its header and generation logs are excluded.</p>
</section>

<section>
<h2>Toolchains</h2>
<ul>{toolchain_items}</ul>
</section>

<footer>Self-contained report generated by <code>tools/bench_all.py</code>. Machine-readable data is in <code>timings.json</code>.</footer>
</main>
</body>
</html>
"""
    REPORT_HTML.write_text(page)


def atomic_write_json(path: Path, value: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-resume", action="store_true", help="ignore and replace cached raw timing rows")
    parser.add_argument(
        "--core",
        type=int,
        default=None,
        help="logical CPU to pin to (default: logical CPU on the quietest physical core in a 1s sample)",
    )
    parser.add_argument(
        "--dry-run-core",
        action="store_true",
        help="print the selected core and SMT sibling utilization without running benchmarks or writing results",
    )
    args = parser.parse_args()

    started_dt = dt.datetime.now(dt.timezone.utc)
    started = time.monotonic()

    print("[setup] sampling CPU busy state for 1s...", flush=True)
    sampled_core, busy, selection = choose_quiet_core()
    core = sampled_core if args.core is None else args.core
    if core not in os.sched_getaffinity(0):
        raise SystemExit(f"error: requested core {core} is outside the current affinity mask")
    metadata = host_metadata(core, busy, selection, started_dt)
    origin = "quietest sampled" if args.core is None else f"explicit override; quietest sampled was {sampled_core}"
    print(
        f"[setup] selected logical CPU {core} "
        f"({metadata['selected_core_busy_fraction_1s']:.1%} busy, {origin}); "
        f"{format_core_selection(core, selection)}; loadavg={metadata['loadavg_start']}",
        flush=True,
    )
    if args.dry_run_core:
        print("[dry-run-core] no benchmark processes started and no result files written", flush=True)
        return 0

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    if args.no_resume and RAW_JSONL.exists():
        RAW_JSONL.unlink()

    cases = load_cases()
    for ds in DS_ORDER:
        for lang in LANGS:
            exe = executable(ds, lang)
            if not exe.is_file() or not os.access(exe, os.X_OK):
                raise SystemExit(f"error: missing executable {exe}")

    cached = {} if args.no_resume else load_cached()
    records_by_key: dict[tuple[str, str, str], dict[str, Any]] = dict(cached)
    physical_core = physical_core_candidate(selection, core)
    total = sum(len(cases[ds]) for ds in DS_ORDER) * len(LANGS)
    done = 0
    for ds_index, ds in enumerate(DS_ORDER):
        n = OFFICIAL_SIZES[ds]
        for case_index, case in enumerate(cases[ds]):
            rotation = (ds_index + case_index) % len(LANGS)
            order = LANGS[rotation:] + LANGS[:rotation]
            for lang in order:
                key = (ds, case, lang)
                done += 1
                exe = executable(ds, lang)
                current = identity(exe, metadata)
                if key in cached and valid_cached(cached[key], ds, case, lang, n, core, current):
                    record = cached[key]
                    print(
                        f"[{done:3d}/{total}] cached {ds}/{case}/{lang}: "
                        f"median {record['median_ns'] / 1e6:.1f} ms",
                        flush=True,
                    )
                    continue
                record = run_one(ds, case, lang, n, core, physical_core)
                if identity(exe, metadata) != current:
                    raise RuntimeError(f"build or host changed during timing: {exe}")
                record.update(current)
                append_raw(record)
                records_by_key[key] = record
                if record.get("ok") is True:
                    print(
                        f"[{done:3d}/{total}] {ds}/{case}/{lang}: "
                        f"median {record['median_ns'] / 1e6:.1f} ms "
                        f"(wall {record['wall_ms'] / 1000:.1f}s)",
                        flush=True,
                    )
                else:
                    print(
                        f"[{done:3d}/{total}] ERROR {ds}/{case}/{lang}: {record.get('error')}",
                        flush=True,
                    )

    runs = list(records_by_key.values())
    # Restrict scoring to the current canonical matrix if a cache ever contains extras.
    wanted = {
        (ds, case, lang)
        for ds in DS_ORDER
        for case in cases[ds]
        for lang in LANGS
    }
    runs = [r for r in runs if (r["ds"], r["case"], r["lang"]) in wanted]

    verification = verify_fingerprints(runs, cases)
    scores = compute_scores(runs, cases)
    loc = compute_loc()
    toolchains = toolchain_versions()
    finished_dt = dt.datetime.now(dt.timezone.utc)
    elapsed_s = time.monotonic() - started
    metadata["finished_at"] = finished_dt.isoformat()
    metadata["loadavg_end"] = loadavg()
    metadata["elapsed_seconds"] = round(elapsed_s, 3)

    output = {
        "metadata": metadata,
        "config": {
            "benchmark": "ben-chmarks.com/gemini-neon data-structures",
            "sizes": OFFICIAL_SIZES,
            "languages": LANGS,
            "cases": cases,
            "reps": REPS,
            "warmup": WARMUP,
            "driver_cli": "<case|all> <n> <reps> <warmup>",
            "driver_timeout_seconds": DRIVER_TIMEOUT_S,
            "interleaving": "sequential; language order rotates by (data-structure index + case index) mod 6",
            "pinning": f"taskset -c {core}",
        },
        "verification": verification,
        "scores": scores,
        "loc": loc,
        "toolchains": toolchains,
        "runs": sorted(runs, key=lambda r: (r["ds"], r["case"], LANGS.index(r["lang"]))),
    }
    atomic_write_json(TIMINGS_JSON, output)
    write_markdown(scores, verification, metadata, cases, loc, toolchains, elapsed_s)
    write_html(scores, verification, metadata, cases, loc, toolchains, elapsed_s)

    print("\nOverall ranking:", flush=True)
    for idx, (lang, value, ratio) in enumerate(ranking_rows(scores), 1):
        print(f"  {idx}. {LANG_LABEL[lang]:7s} {fmt_ms(value):>10s} ms  {ratio:.2f}x", flush=True)
    print(
        f"verification: {'PASS' if verification['ok'] else 'FLAGGED'}; "
        f"mismatch_groups={verification['mismatch_groups']}; missing={len(verification['missing_runs'])}",
        flush=True,
    )
    print(f"wrote {TIMINGS_JSON}", flush=True)
    print(f"wrote {SUMMARY_MD}", flush=True)
    print(f"wrote {REPORT_HTML}", flush=True)
    return 0 if verification["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
