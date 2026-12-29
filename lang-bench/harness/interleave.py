#!/usr/bin/env python3
"""Interleaved substrate benchmark harness.

Runs every selected language once per round in a shuffled order, compares the
sink lines with the Rust reference on every run, and writes a JSON record only
when every sink matches. Standard library only; no network access.

Usage is documented in benchmarks/substrate/README.md. The output schema is
described by schema.json next to this file.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

SEED_ENV_VARS = ("WORD_SEED_MUL", "AC_HAY_SEED", "BT_SEED", "RM_ITERS")

METRICS = (
    "ac_build_ns",
    "ac_scan_ns",
    "ahash_ns",
    "fxhash_ns",
    "bt_insert_ns",
    "bt_get_ns",
    "bt_remove_ns",
    "bt_iter_ns",
)
OPTIONAL_METRICS = ("ac_packed_ns",)
SINKS = ("ac_hits", "hash_sink", "bt_sink")
SINK_PARTS = {"ac_hits": (1,), "hash_sink": (2,), "bt_sink": (3,)}
# Goose reports the dense and packed scan counts as "dense:packed".
TWO_PART_AC_HITS = ("Goose", "Goose-pure")

SCHEMA_VERSION = 1

# Binary names are relative to --bin-dir. Build commands are in ENVIRONMENT.md.
LANGUAGES = {
    "Rust": [["rust"]],
    "Hirsel": [["hirsel"]],
    "Blood": [["blood"]],
    "Rattle": [["rattle"]],
    "Rattle-unproved": [["rattle-unproved"]],
    "Goose": [["goose-ac"], ["goose-hash"], ["goose-btree"]],
    "Goose-pure": [["goose-ac_pure"], ["goose-hash_pure"], ["goose-btree"]],
    "V": [["v", "bench"]],
    "Osprey": [["osprey-ac", "bench"], ["osprey-hash", "bench"], ["osprey-btree", "bench"]],
    "Strata": [["strata"]],
    "Strata-inlined": [["strata", "--hash-variant", "inlined"]],
    "Cleverlang": [["clever-o3"]],
    "Cleverlang-O2": [["clever-o2"]],
}
DEFAULT_LANGUAGES = ("Rust", "Blood", "Goose", "Goose-pure")


class HarnessError(Exception):
    """A configuration, run, or sink-check failure. No output is written."""


def parse_language_selection(text: str) -> list[str]:
    names = [part.strip() for part in text.split(",") if part.strip()]
    if not names:
        raise HarnessError("no languages selected")
    unknown = [name for name in names if name not in LANGUAGES]
    if unknown:
        known = ", ".join(LANGUAGES)
        raise HarnessError(f"unknown language(s): {', '.join(unknown)}; known: {known}")
    if len(set(names)) != len(names):
        raise HarnessError("duplicate language in selection")
    return names


def resolve_languages(names: list[str], bin_dir: str, allow_missing: bool) -> tuple[list[str], list[str]]:
    """Return (available_languages, missing_descriptions).

    A requested binary that is absent or not executable is an error unless
    --allow-missing is given. Rust is always required because it is the sink
    oracle.
    """
    available: list[str] = []
    missing: list[str] = []
    for name in names:
        absent = [
            command[0]
            for command in LANGUAGES[name]
            if not os.access(os.path.join(bin_dir, command[0]), os.X_OK)
        ]
        if absent:
            missing.append(f"{name} ({', '.join(absent)})")
        else:
            available.append(name)
    if missing and (not allow_missing or ("Rust" in names and "Rust" not in available)):
        raise HarnessError(
            "missing benchmark binaries in --bin-dir: "
            + "; ".join(missing)
            + ". Build them or pass --allow-missing to run only the languages present (Rust is required)."
        )
    return available, missing


def round_orders(languages: list[str], rounds: int, seed: int) -> list[list[str]]:
    """Shuffled language order per round; deterministic for a fixed seed."""
    rng = random.Random(seed)
    names = list(languages)
    return [rng.sample(names, k=len(names)) for _ in range(rounds)]


def parse_output(text: str, language: str) -> tuple[dict[str, int], dict[str, list[int]]]:
    metrics: dict[str, int] = {}
    sinks: dict[str, list[int]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "," not in line:
            continue
        key, raw_value = (part.strip() for part in line.split(",", 1))
        value = raw_value.strip()
        if key in METRICS or key in OPTIONAL_METRICS:
            if key in metrics:
                raise HarnessError(f"{language}: duplicate metric {key}")
            if not value.isdigit():
                raise HarnessError(f"{language}: invalid value for {key}: {value!r}")
            metrics[key] = int(value)
        elif key in SINKS:
            if key in sinks:
                raise HarnessError(f"{language}: duplicate sink {key}")
            parts = value.split(":")
            allowed = SINK_PARTS[key]
            if key == "ac_hits" and language in TWO_PART_AC_HITS:
                allowed = (1, 2)
            if len(parts) not in allowed or not all(part.isdigit() for part in parts):
                raise HarnessError(f"{language}: invalid value for {key}: {value!r}")
            sinks[key] = [int(part) for part in parts]
    return metrics, sinks


def run_language(
    language: str,
    commands: list[list[str]],
    bin_dir: str,
    env: dict[str, str],
    timeout: float,
    pin_cpu: int | None,
    cwd: str,
) -> tuple[dict[str, int], dict[str, list[int]]]:
    metrics: dict[str, int] = {}
    sinks: dict[str, list[int]] = {}
    for command in commands:
        argv = [os.path.join(bin_dir, command[0]), *command[1:]]
        if pin_cpu is not None:
            argv = ["taskset", "-c", str(pin_cpu), *argv]
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                cwd=cwd,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise HarnessError(f"{language}: {command[0]} timed out after {timeout:g}s") from exc
        except OSError as exc:
            raise HarnessError(f"{language}: cannot run {command[0]}: {exc}") from exc
        if completed.returncode != 0:
            tail = completed.stderr.strip()[-400:]
            raise HarnessError(
                f"{language}: {command[0]} exited {completed.returncode}: {tail}"
            )
        run_metrics, run_sinks = parse_output(completed.stdout, language)
        for key, value in run_metrics.items():
            if key in metrics:
                raise HarnessError(f"{language}: duplicate metric {key} across binaries")
            metrics[key] = value
        for key, value in run_sinks.items():
            if key in sinks:
                raise HarnessError(f"{language}: duplicate sink {key} across binaries")
            sinks[key] = value
    missing_metrics = [name for name in METRICS if name not in metrics]
    missing_sinks = [name for name in SINKS if name not in sinks]
    if missing_metrics or missing_sinks:
        raise HarnessError(
            f"{language}: missing output rows: " + ", ".join(missing_metrics + missing_sinks)
        )
    return metrics, sinks


def check_sinks(rows: list[dict]) -> dict[str, list[int]]:
    """Compare every row with the Rust reference; raise on any mismatch."""
    rust_rows = [row for row in rows if row["lang"] == "Rust"]
    if not rust_rows:
        raise HarnessError("no Rust reference row")
    reference = rust_rows[0]["sinks"]
    mismatches: list[str] = []
    for row in rust_rows[1:]:
        if row["sinks"] != reference:
            mismatches.append(
                f"Rust reference changed at round {row['round']}: {row['sinks']} != {reference}"
            )
    for row in rows:
        if row["lang"] == "Rust":
            continue
        for sink in SINKS:
            want = reference[sink]
            got = row["sinks"][sink]
            if sink == "ac_hits":
                ok = got[0] == want[0] and all(part == got[0] for part in got)
            else:
                ok = got == want
            if not ok:
                mismatches.append(
                    f"{sink} mismatch: {row['lang']} round {row['round']} got {got} want {want}"
                )
    if mismatches:
        raise HarnessError("sink check failed:\n" + "\n".join(mismatches))
    return reference


def median_metrics(rows: list[dict], language: str) -> dict[str, float]:
    medians: dict[str, float] = {}
    for metric in METRICS + OPTIONAL_METRICS:
        values = [
            row["metrics_ns"][metric]
            for row in rows
            if row["lang"] == language and metric in row["metrics_ns"]
        ]
        if values:
            medians[metric] = float(statistics.median(values))
    return medians


def ratio_vs_rust(rows: list[dict], language: str, metric: str) -> float | None:
    """Median runtime of language divided by the Rust median; None if absent."""
    rust = median_metrics(rows, "Rust").get(metric)
    other = median_metrics(rows, language).get(metric)
    if rust is None or other is None or rust <= 0:
        return None
    return other / rust


def print_summary(rows: list[dict], languages: list[str], reference: dict[str, list[int]]) -> None:
    rounds = len({row["round"] for row in rows})
    medians = {name: median_metrics(rows, name) for name in languages}
    print(f"median ms over {rounds} interleaved rounds; ratio = median / Rust median")
    print(
        "sinks match Rust on every run: "
        + ", ".join(
            f"{sink}={':'.join(str(part) for part in reference[sink])}" for sink in SINKS
        )
    )
    optional = [
        metric
        for metric in OPTIONAL_METRICS
        if any(metric in row["metrics_ns"] for row in rows)
    ]
    header = f"{'metric':<14}" + "".join(f"{' ' + name:>26}" for name in languages)
    print(header)
    for metric in list(METRICS) + optional:
        cells = [f"{metric:<14}"]
        rust_median = medians["Rust"].get(metric)
        for name in languages:
            median = medians[name].get(metric)
            if median is None:
                cells.append(f"{'n/a':>26}")
            elif name == "Rust" or not rust_median:
                cells.append(f"{median / 1e6:>23.2f} ms")
            else:
                cells.append(f"{median / 1e6:>15.2f} ms {median / rust_median:>6.2f}x")
        print("".join(cells))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bin-dir", required=True, help="directory holding the built benchmark binaries")
    parser.add_argument(
        "--languages",
        default=",".join(DEFAULT_LANGUAGES),
        help="comma separated language names (default: %(default)s)",
    )
    parser.add_argument("--rounds", type=int, default=7, help="rounds per session (default: 7)")
    parser.add_argument("--seed", type=int, default=None, help="shuffle seed; recorded in the output")
    parser.add_argument("--pin-cpu", type=int, default=None, help="Linux taskset CPU number")
    parser.add_argument(
        "--load-gate",
        type=float,
        default=None,
        help="abort before a round when 1-minute load exceeds this value (published runs used 4.0)",
    )
    parser.add_argument("--timeout", type=float, default=600.0, help="seconds per binary run")
    parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="run the languages whose binaries exist; Rust is always required",
    )
    parser.add_argument("--out", default="interleave.json", help="JSON output path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.rounds < 1:
        raise HarnessError("--rounds must be at least 1")
    if args.timeout <= 0:
        raise HarnessError("--timeout must be positive")
    if os.name != "posix":
        raise HarnessError("this harness supports POSIX systems only")
    if args.pin_cpu is not None:
        if not sys.platform.startswith("linux") or shutil.which("taskset") is None:
            raise HarnessError("--pin-cpu needs Linux and taskset")

    names = parse_language_selection(args.languages)
    bin_dir = str(Path(args.bin_dir).resolve())
    languages, dropped = resolve_languages(names, bin_dir, args.allow_missing)
    for entry in dropped:
        print(f"warning: skipped missing language: {entry}", file=sys.stderr)
    if "Rust" not in languages:
        raise HarnessError("Rust is required as the sink reference")

    seed_env: dict[str, str] = {}
    for name in SEED_ENV_VARS:
        if name in os.environ:
            value = os.environ[name]
            if not value.isdigit():
                raise HarnessError(f"{name} must be a decimal integer, got {value!r}")
            seed_env[name] = value

    shuffle_seed = args.seed if args.seed is not None else int.from_bytes(os.urandom(8), "big")
    orders = round_orders(languages, args.rounds, shuffle_seed)

    rows: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="substrate-harness-") as workspace:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": workspace,
            "TMPDIR": workspace,
            "LANG": "C",
            "LC_ALL": "C",
            **seed_env,
        }
        for round_index, order in enumerate(orders):
            load = round(os.getloadavg()[0], 6)
            if args.load_gate is not None and load > args.load_gate:
                raise HarnessError(
                    f"load {load:.2f} exceeds --load-gate {args.load_gate:g} before round {round_index}"
                )
            for language in order:
                before = round(os.getloadavg()[0], 6)
                metrics, sinks = run_language(
                    language,
                    LANGUAGES[language],
                    bin_dir,
                    env,
                    args.timeout,
                    args.pin_cpu,
                    workspace,
                )
                after = round(os.getloadavg()[0], 6)
                rows.append(
                    {
                        "round": round_index,
                        "lang": language,
                        "load1": before,
                        "load1_after": after,
                        "metrics_ns": metrics,
                        "sinks": sinks,
                    }
                )
                print(
                    f"round {round_index} {language} load {before:.2f} to {after:.2f}",
                    file=sys.stderr,
                )

    reference = check_sinks(rows)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "config": {
            "rounds": args.rounds,
            "shuffle_seed": shuffle_seed,
            "pin_cpu": args.pin_cpu,
            "load_gate": args.load_gate,
            "timeout_s": args.timeout,
            "languages": languages,
            "allow_missing": bool(args.allow_missing),
            "seed_env": seed_env,
            "commands": {name: LANGUAGES[name] for name in languages},
        },
        "environment": {
            "platform": sys.platform,
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "rows": rows,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = out_path.with_name(out_path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, out_path)

    print_summary(rows, languages, reference)
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except HarnessError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
