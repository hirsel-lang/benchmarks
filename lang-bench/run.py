#!/usr/bin/env python3
"""Build, verify bit-for-bit parity, and benchmark Hirsel vs Rust on lang-bench/substrate.

Deterministic entrypoint suitable for both interactive runs and automated
compiler-kit scoring (e.g. `hirsel-perf score-kit`).

Upstream reference: terraphim/lang-bench @ efa484a8c3424328f6a698fc8c8613776ef7789b.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HARNESS = ROOT / "harness" / "interleave.py"
RUST_DIR = ROOT / "reference" / "rust"
UPSTREAM_COMMIT = "efa484a8c3424328f6a698fc8c8613776ef7789b"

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

# Exact METHOD.md seed sets and reference sinks (Rust 1.94.1 / folded-multiply aHash 0.8.12).
SEED_SETS: tuple[tuple[str, dict[str, str], dict[str, str]], ...] = (
    (
        "default",
        {
            "WORD_SEED_MUL": "2654435761",
            "AC_HAY_SEED": "7",
            "BT_SEED": "11400714819323198485",
            "RM_ITERS": "100000",
        },
        {
            "ac_hits": "841350",
            "hash_sink": "11301470468987156445:564254278625338495",
            "bt_sink": "44189:20760:1993056232726732516",
        },
    ),
    (
        "seed_a",
        {
            "WORD_SEED_MUL": "12345",
            "AC_HAY_SEED": "99",
            "BT_SEED": "42",
            "RM_ITERS": "70000",
        },
        {
            "ac_hits": "841920",
            "hash_sink": "10051075873315552006:300594504347704601",
            "bt_sink": "44383:14626:13089318882954355711",
        },
    ),
    (
        "seed_b",
        {
            "WORD_SEED_MUL": "99991",
            "AC_HAY_SEED": "4242",
            "BT_SEED": "987654321",
            "RM_ITERS": "50000",
        },
        {
            "ac_hits": "843700",
            "hash_sink": "16841788470046538033:11850651856068733779",
            "bt_sink": "43876:10797:10978404095042816444",
        },
    ),
)


def default_hirsel_bin() -> str:
    env_bin = os.environ.get("HIRSEL")
    if env_bin:
        return env_bin
    kit_bin = Path.home() / ".cache" / "hirsel" / "compiler-kit" / "hirsel"
    if kit_bin.is_file() and os.access(kit_bin, os.X_OK):
        return str(kit_bin)
    return "hirsel"


def capture_version(argv: list[str]) -> str:
    try:
        res = subprocess.run(argv, capture_output=True, text=True, check=True)
        return " | ".join(line.strip() for line in res.stdout.splitlines() if line.strip())
    except Exception:
        return "unknown"


def parse_sinks(stdout: str) -> dict[str, str]:
    sinks: dict[str, str] = {}
    for line in stdout.splitlines():
        if "," not in line:
            continue
        k, v = (p.strip() for p in line.split(",", 1))
        if k in ("ac_hits", "hash_sink", "bt_sink"):
            sinks[k] = v
    return sinks


def build_hirsel(hirsel: str, target_cpu: str, out_path: Path) -> None:
    cmd = [
        hirsel,
        "build",
        ".",
        "--release",
        "--target-cpu",
        target_cpu,
        "--locked",
        "--offline",
        "--local",
        "-o",
        str(out_path),
    ]
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def build_rust(rust_target_cpu: str, out_path: Path) -> None:
    env = dict(os.environ)
    target_suffix = "stock" if not rust_target_cpu or rust_target_cpu == "stock" else rust_target_cpu
    target_dir = RUST_DIR / "target" / target_suffix
    env["CARGO_TARGET_DIR"] = str(target_dir)
    if target_suffix == "stock":
        env.pop("RUSTFLAGS", None)
    else:
        existing = env.get("RUSTFLAGS", "").strip()
        flag = f"-C target-cpu={rust_target_cpu}"
        env["RUSTFLAGS"] = f"{existing} {flag}".strip() if existing else flag
    subprocess.run(
        ["cargo", "build", "--release", "--locked", "--bin", "bench"],
        cwd=str(RUST_DIR),
        env=env,
        check=True,
    )
    shutil.copy2(target_dir / "release" / "bench", out_path)


def verify_seed_sets(rust_bin: Path, hirsel_bin: Path) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for name, seed_env, expected in SEED_SETS:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C", "LC_ALL": "C", **seed_env}
        rust_out = subprocess.run([str(rust_bin)], capture_output=True, text=True, env=env, check=True)
        hirsel_out = subprocess.run([str(hirsel_bin)], capture_output=True, text=True, env=env, check=True)
        rust_sinks = parse_sinks(rust_out.stdout)
        hirsel_sinks = parse_sinks(hirsel_out.stdout)
        if rust_sinks != expected:
            raise RuntimeError(f"seed {name}: Rust sinks {rust_sinks} != METHOD.md {expected}")
        if hirsel_sinks != rust_sinks:
            raise RuntimeError(f"seed {name}: Hirsel sinks {hirsel_sinks} != Rust {rust_sinks}")
        results.append({"seed_set": name, "env": seed_env, "sinks": hirsel_sinks, "match": True})
    return results


def summarize_interleave(payload: dict) -> dict[str, object]:
    rows = payload["rows"]
    metrics_out: dict[str, dict[str, float]] = {}
    ratios: list[float] = []
    for metric in METRICS:
        rust_vals = [r["metrics_ns"][metric] for r in rows if r["lang"] == "Rust"]
        hirsel_vals = [r["metrics_ns"][metric] for r in rows if r["lang"] == "Hirsel"]
        r_med = float(statistics.median(rust_vals))
        h_med = float(statistics.median(hirsel_vals))
        ratio = h_med / r_med
        ratios.append(ratio)
        metrics_out[metric] = {
            "rust_median_ns": r_med,
            "hirsel_median_ns": h_med,
            "ratio_vs_rust": round(ratio, 6),
        }
    geomean = math.exp(sum(math.log(r) for r in ratios) / len(ratios))
    return {
        "metrics": metrics_out,
        "geomean_ratio_vs_rust": round(geomean, 6),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hirsel", default=default_hirsel_bin(), help="Hirsel compiler binary")
    parser.add_argument("--target-cpu", default="x86-64-v3", help="Hirsel --target-cpu (default: x86-64-v3)")
    parser.add_argument(
        "--rust-target-cpu",
        default="x86-64-v3",
        help="Rust -C target-cpu value, or 'stock' for default cargo --release (default: x86-64-v3)",
    )
    parser.add_argument("--rust-bin", type=Path, default=None, help="Use a pre-built Rust reference binary")
    parser.add_argument("--hirsel-bin", type=Path, default=None, help="Use a pre-built Hirsel binary")
    parser.add_argument("--rounds", type=int, default=11, help="Interleaved rounds (default: 11)")
    parser.add_argument("--seed", type=int, default=12345, help="Interleave shuffle seed (default: 12345)")
    parser.add_argument("--pin-cpu", type=int, default=None, help="Linux taskset CPU number")
    parser.add_argument("--load-gate", type=float, default=None, help="Optional 1m load gate for interleave.py")
    parser.add_argument("--skip-verify", action="store_true", help="Skip 3-seed bit-for-bit check before timing")
    parser.add_argument("--verify-only", action="store_true", help="Build and verify all 3 seed sets, then exit")
    parser.add_argument("--out", type=Path, default=None, help="Write raw interleave.py JSON to this path")
    parser.add_argument(
        "--summary-json",
        type=str,
        default=None,
        help="Write machine-readable summary JSON to this path (or '-' for stdout)",
    )
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="lang-bench-run-") as tmp:
        tmp_path = Path(tmp)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        rust_bin = bin_dir / "rust"
        hirsel_bin = bin_dir / "hirsel"

        if args.rust_bin is not None:
            shutil.copy2(args.rust_bin, rust_bin)
        else:
            build_rust(args.rust_target_cpu, rust_bin)

        if args.hirsel_bin is not None:
            shutil.copy2(args.hirsel_bin, hirsel_bin)
        else:
            build_hirsel(args.hirsel, args.target_cpu, hirsel_bin)

        seed_verification: list[dict[str, object]] = []
        if not args.skip_verify:
            seed_verification = verify_seed_sets(rust_bin, hirsel_bin)
            print(
                f"verified bit-for-bit Rust parity across all {len(seed_verification)} METHOD.md seed sets",
                file=sys.stderr,
            )

        if args.verify_only:
            if args.summary_json:
                doc = {
                    "suite": "lang-bench/substrate",
                    "upstream_commit": UPSTREAM_COMMIT,
                    "seed_verification": seed_verification,
                }
                rendered = json.dumps(doc, indent=2) + "\n"
                if args.summary_json == "-":
                    sys.stdout.write(rendered)
                else:
                    Path(args.summary_json).write_text(rendered, encoding="utf-8")
            return 0

        raw_out = args.out if args.out is not None else tmp_path / "interleave.json"
        cmd = [
            sys.executable,
            str(HARNESS),
            "--bin-dir",
            str(bin_dir),
            "--languages",
            "Rust,Hirsel",
            "--rounds",
            str(args.rounds),
            "--seed",
            str(args.seed),
            "--out",
            str(raw_out),
        ]
        if args.pin_cpu is not None:
            cmd.extend(["--pin-cpu", str(args.pin_cpu)])
        if args.load_gate is not None:
            cmd.extend(["--load-gate", str(args.load_gate)])
        subprocess.run(cmd, check=True)

        payload = json.loads(raw_out.read_text(encoding="utf-8"))
        summary = summarize_interleave(payload)
        summary_doc = {
            "suite": "lang-bench/substrate",
            "upstream_commit": UPSTREAM_COMMIT,
            "hirsel_version": capture_version([args.hirsel, "--version"]),
            "rustc_version": capture_version(["rustc", "--version"]),
            "hirsel_target_cpu": args.target_cpu,
            "rust_target_cpu": args.rust_target_cpu,
            "rounds": args.rounds,
            "shuffle_seed": args.seed,
            "pin_cpu": args.pin_cpu,
            "seed_verification": seed_verification,
            **summary,
        }
        print(f"geomean ratio vs Rust (8 metrics): {summary['geomean_ratio_vs_rust']:.3f}x")
        if args.summary_json:
            rendered = json.dumps(summary_doc, indent=2) + "\n"
            if args.summary_json == "-":
                sys.stdout.write(rendered)
            else:
                Path(args.summary_json).parent.mkdir(parents=True, exist_ok=True)
                Path(args.summary_json).write_text(rendered, encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
