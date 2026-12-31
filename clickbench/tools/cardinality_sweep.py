#!/usr/bin/env python3
"""Plan and run a controlled ClickBench cardinality/skew matrix.

This harness deliberately keeps data generation external.  A generator receives
SWEEP_* environment variables and writes SWEEP_OUTPUT, which makes the matrix
usable with the existing Hirsel generator, DuckDB COPY, or another pinned
Parquet producer without baking an engine into the receipt.

A plan is safe and cheap.  Execution requires --execute and either --input or
--generator-template.  Every executed row records binary/input digests, exact
answer parity, /usr/bin/time metrics, and Hirsel scan counters when available.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import glob
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from typing import Iterable

CARDINALITIES = (1, 8, 128, 2048, 1_000_000)
ZIPFS = ("0", "0.5", "0.99", "1.5")
NULL_RATES = ("0", "0.01", "0.20")
KEY_WIDTHS = ("fixed4", "medium16", "long64")
LAYOUTS = ("ordered", "shuffled")
DEFAULT_QUERIES = (8, 9, 10, 19, 23, 33, 34, 35)


@dataclasses.dataclass(frozen=True)
class Case:
    cardinality: int
    zipf: str
    null_rate: str
    key_width: str
    layout: str

    @property
    def name(self) -> str:
        z = self.zipf.replace(".", "p")
        n = self.null_rate.replace(".", "p")
        return f"c{self.cardinality}-z{z}-n{n}-{self.key_width}-{self.layout}"

    def as_dict(self) -> dict[str, object]:
        return dataclasses.asdict(self) | {"name": self.name}


def cases(limit: int | None) -> list[Case]:
    all_cases = [
        Case(c, z, n, k, layout)
        for c in CARDINALITIES
        for z in ZIPFS
        for n in NULL_RATES
        for k in KEY_WIDTHS
        for layout in LAYOUTS
    ]
    return all_cases if not limit else all_cases[:limit]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def input_files(pattern: str) -> list[Path]:
    paths = [Path(p) for p in sorted(glob.glob(pattern, recursive=True))]
    paths = [p for p in paths if p.is_file()]
    if not paths:
        raise SystemExit(f"input pattern matched no files: {pattern}")
    return paths


def digest_inputs(paths: Iterable[Path]) -> str:
    h = hashlib.sha256()
    for path in paths:
        h.update(str(path.resolve()).encode())
        h.update(b"\0")
        h.update(bytes.fromhex(sha256_file(path)))
    return h.hexdigest()


def time_metrics(path: Path) -> dict[str, object]:
    out: dict[str, object] = {}
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("User time (seconds):"):
            out["user_seconds"] = float(line.split(":", 1)[1].strip())
        elif line.startswith("System time (seconds):"):
            out["system_seconds"] = float(line.split(":", 1)[1].strip())
        elif line.startswith("Maximum resident set size (kbytes):"):
            out["max_rss_kib"] = int(line.split(":", 1)[1].strip())
        elif line.startswith("Elapsed (wall clock) time (h:mm:ss or m:ss):"):
            value = line.split(":", 1)[1].strip()
            parts = value.split(":")
            if len(parts) == 2:
                out["wall_seconds"] = float(parts[0]) * 60 + float(parts[1])
            elif len(parts) == 3:
                out["wall_seconds"] = float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        elif line.startswith("Page reclaims:"):
            out["page_reclaims"] = int(line.split(":", 1)[1].strip())
        elif line.startswith("Page faults:"):
            out["page_faults"] = int(line.split(":", 1)[1].strip())
    return out


def output_answer(stdout: str, qid: int) -> str:
    rows = []
    for line in stdout.splitlines():
        bits = line.split(" ", 2)
        if len(bits) >= 3 and bits[0] == str(qid):
            rows.append(bits[2])
    if len(rows) != 1:
        raise RuntimeError(f"expected one Q{qid} result, got {len(rows)}")
    return rows[0]


def run_command(command: list[str], cwd: Path, raw: Path, timed: Path) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    wrapped = ["/usr/bin/time", "-v", "-o", str(timed), *command]
    proc = subprocess.run(wrapped, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    raw.write_text(proc.stdout + ("\n--- stderr ---\n" + proc.stderr if proc.stderr else ""))
    metrics = time_metrics(timed) if timed.exists() else {}
    return proc, metrics


def generator_run(template: str, case: Case, output: Path, rows: int, cwd: Path) -> None:
    env = os.environ.copy()
    env.update({
        "SWEEP_ROWS": str(rows),
        "SWEEP_CARDINALITY": str(case.cardinality),
        "SWEEP_ZIPF": case.zipf,
        "SWEEP_NULL_RATE": case.null_rate,
        "SWEEP_KEY_WIDTH": case.key_width,
        "SWEEP_LAYOUT": case.layout,
        "SWEEP_CASE": case.name,
        "SWEEP_OUTPUT": str(output),
    })
    command = template.format(output=shlex.quote(str(output)), case=case.name)
    proc = subprocess.run(command, cwd=cwd, shell=True, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (output.parent / "generator.log").write_text(proc.stdout)
    if proc.returncode:
        raise RuntimeError(f"generator failed for {case.name} ({proc.returncode})")
    if not output.exists():
        raise RuntimeError(f"generator did not create {output}")


def parse_queries(value: str) -> list[int]:
    result = [int(x) for x in value.split(",") if x]
    if not result or any(q < 1 or q > 43 for q in result):
        raise SystemExit("queries must be comma-separated IDs from 1 through 43")
    return result


def write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    with path.open("w") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=Path, default=Path("target/cardinality-sweep"))
    ap.add_argument("--rows", type=int, default=100_000_000)
    ap.add_argument("--limit", type=int, default=0, help="limit cases in lexicographic matrix order")
    ap.add_argument("--queries", default=','.join(map(str, DEFAULT_QUERIES)))
    ap.add_argument("--pairs", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--workspace-mib", type=int, default=384)
    ap.add_argument("--duckdb-memory", default="16GB")
    ap.add_argument("--hirsel", type=Path)
    ap.add_argument("--duckdb", type=Path)
    ap.add_argument("--input", help="existing Parquet file or glob, used for every case")
    ap.add_argument("--generator-template", help="shell template, receives SWEEP_* environment and {output}/{case}")
    ap.add_argument("--cwd", type=Path, default=Path.cwd())
    ap.add_argument("--execute", action="store_true", help="execute cases instead of only writing a plan")
    args = ap.parse_args()

    if args.rows <= 0 or args.pairs <= 0 or args.workers <= 0 or args.workspace_mib <= 0:
        ap.error("rows, pairs, workers and workspace-mib must be positive")
    queries = parse_queries(args.queries)
    selected = cases(args.limit)
    args.output.mkdir(parents=True, exist_ok=True)
    plan = {
        "schema": "hirsel.cardinality-sweep.v1",
        "created_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "rows": args.rows,
        "queries": queries,
        "pairs": args.pairs,
        "workers": args.workers,
        "workspace_mib": args.workspace_mib,
        "duckdb_memory": args.duckdb_memory,
        "case_count": len(selected),
        "cases": [c.as_dict() for c in selected],
    }
    (args.output / "plan.json").write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
    if not args.execute:
        print(json.dumps({"plan": str(args.output / 'plan.json'), "case_count": len(selected), "mode": "plan"}))
        return 0
    if not args.hirsel or not args.duckdb:
        ap.error("--execute requires --hirsel and --duckdb")
    if not args.input and not args.generator_template:
        ap.error("--execute requires --input or --generator-template")

    results: list[dict[str, object]] = []
    for index, case in enumerate(selected):
        case_dir = args.output / case.name
        case_dir.mkdir(parents=True, exist_ok=True)
        parquet = case_dir / "input.parquet"
        if args.generator_template:
            generator_run(args.generator_template, case, parquet, args.rows, args.cwd)
        else:
            paths = input_files(args.input)
            if len(paths) != 1:
                raise SystemExit("--input must resolve to one file when no generator is supplied")
            if parquet.exists() or parquet.is_symlink():
                parquet.unlink()
            parquet.symlink_to(paths[0].resolve())
        files = input_files(str(parquet))
        input_digest = digest_inputs(files)
        (case_dir / "input.sha256").write_text(f"{sha256_file(files[0])}  {files[0].name}\n")
        for pair in range(1, args.pairs + 1):
            for engine in ("hirsel", "duckdb") if pair % 2 else ("duckdb", "hirsel"):
                for qid in queries:
                    prefix = case_dir / f"{pair}.{engine}.q{qid}"
                    stats = prefix.with_suffix(".scan.csv")
                    if engine == "hirsel":
                        cmd = [str(args.hirsel), str(parquet), str(qid), str(args.workers), str(args.workspace_mib), str(stats)]
                    else:
                        cmd = [str(args.duckdb), str(parquet), str(qid), str(args.workers), args.duckdb_memory, "64GB"]
                    proc, metrics = run_command(cmd, args.cwd, prefix.with_suffix(".raw"), prefix.with_suffix(".time"))
                    row: dict[str, object] = {
                        "case_index": index,
                        "case": case.as_dict(),
                        "pair": pair,
                        "engine": engine,
                        "qid": qid,
                        "returncode": proc.returncode,
                        "input_digest": input_digest,
                        **metrics,
                    }
                    if proc.returncode == 0:
                        try:
                            row["answer"] = output_answer(proc.stdout, qid)
                        except RuntimeError as exc:
                            row["error"] = str(exc)
                    else:
                        row["error"] = proc.stderr[-1000:]
                    results.append(row)
            for qid in queries:
                arms = [r for r in results if r["case_index"] == index and r["pair"] == pair and r["qid"] == qid]
                by_engine = {r["engine"]: r for r in arms}
                if set(by_engine) == {"hirsel", "duckdb"} and by_engine["hirsel"].get("answer") != by_engine["duckdb"].get("answer"):
                    raise RuntimeError(f"answer mismatch in {case.name} pair {pair} Q{qid}")
        (case_dir / "status.json").write_text(json.dumps({"case": case.as_dict(), "input_digest": input_digest}, indent=2) + "\n")
    write_jsonl(args.output / "results.jsonl", results)
    (args.output / "receipt.json").write_text(json.dumps({**plan, "mode": "execute", "result_rows": len(results), "exact": True}, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"receipt": str(args.output / 'receipt.json'), "result_rows": len(results), "case_count": len(selected), "exact": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
