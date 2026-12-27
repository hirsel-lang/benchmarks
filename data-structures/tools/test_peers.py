#!/usr/bin/env python3
"""Run a reconstructed correctness matrix for built peer drivers.

The upstream `/run-tests` helper is not publicly fetchable.  This harness uses
the benchmark-owned drivers themselves: every invocation performs the driver's
internal verification, then checksum/verify values are compared across all five
independently generated peer implementations.  Size counts match the published
check counts (10 cases x 14 or 15 sizes), but the exact upstream size list is
not public; see STEP1-SUMMARY.md.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
DS = ["btree", "dlist", "hashmap", "heap", "radix", "rbtree", "rtree", "skiplist", "unionfind"]
LANGS = ["c", "cpp", "rust", "zig", "go"]

# Reconstructed edge-heavy progressions.  rtree's documented correctness cap
# is 10,000 and skiplist's is 50,000; the others are documented as 100,000.
FIFTEEN_TO_100K = [1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 100000]
FOURTEEN_TO_100K = [1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 100, 1000, 10000, 100000]
FOURTEEN_TO_10K = [1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000]
FIFTEEN_TO_50K = [1, 2, 3, 4, 5, 10, 16, 17, 31, 32, 33, 100, 1000, 10000, 50000]
SIZES = {
    "btree": FIFTEEN_TO_100K,
    "dlist": FOURTEEN_TO_100K,
    "hashmap": FIFTEEN_TO_100K,
    "heap": FIFTEEN_TO_100K,
    "radix": FIFTEEN_TO_100K,
    "rbtree": FIFTEEN_TO_100K,
    "rtree": FOURTEEN_TO_10K,
    "skiplist": FIFTEEN_TO_50K,
    "unionfind": FOURTEEN_TO_100K,
}

def run_peer(ds: str, lang: str, timeout: int) -> dict:
    bdir = ROOT / "build" / ds / lang
    exe = bdir / "driver"
    result = {"ds": ds, "lang": lang, "ok": False, "lines": 0, "expected_lines": len(SIZES[ds]) * 10, "invocations": [], "error": ""}
    if not exe.exists():
        result["error"] = "driver missing (build failed)"
        return result
    outdir = ROOT / "test-results" / "raw" / ds
    outdir.mkdir(parents=True, exist_ok=True)
    raw_path = outdir / f"{lang}.jsonl"
    rows = []
    started = time.monotonic()
    for n in SIZES[ds]:
        one_started = time.monotonic()
        try:
            proc = subprocess.run([str(exe), "all", str(n), "1", "0"], cwd=bdir, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
            invocation = {"n": n, "returncode": proc.returncode, "seconds": round(time.monotonic() - one_started, 3),
                          "stdout_lines": len(proc.stdout.splitlines()), "stderr": proc.stderr[-2000:]}
        except subprocess.TimeoutExpired as e:
            invocation = {"n": n, "returncode": 124, "seconds": round(time.monotonic() - one_started, 3),
                          "stdout_lines": 0, "stderr": f"timeout after {timeout}s"}
            proc = None
        result["invocations"].append(invocation)
        if proc is None or proc.returncode != 0:
            result["error"] = f"n={n}: " + invocation["stderr"][:500]
            break
        for line in proc.stdout.splitlines():
            try:
                row = json.loads(line)
                rows.append(row)
            except json.JSONDecodeError:
                result["error"] = f"n={n}: non-JSON driver output line"
                break
        if result["error"]:
            break
    result["seconds"] = round(time.monotonic() - started, 3)
    result["lines"] = len(rows)
    result["ok"] = not result["error"] and len(rows) == result["expected_lines"]
    raw_path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
    # Keep only checksum/verify in memory-sized JSON; timing ns is deliberately
    # omitted because these are correctness runs under parallel load.
    result["fingerprints"] = {f"{r['case']}|{r['n']}|{r['rep']}": [r["checksum"], r["verify"], r["ops"]] for r in rows}
    return result

def compare(results: list[dict]) -> dict:
    comparisons = {}
    for ds in DS:
        drs = [r for r in results if r["ds"] == ds and r["ok"]]
        if not drs:
            comparisons[ds] = {"status": "no successful peers", "mismatches": []}
            continue
        all_keys = set().union(*(set(r["fingerprints"]) for r in drs))
        mismatches = []
        for key in sorted(all_keys, key=lambda x: (x.split("|")[0], int(x.split("|")[1]), int(x.split("|")[2]))):
            vals = {r["lang"]: tuple(r["fingerprints"].get(key, ["<missing>", "<missing>", "<missing>"])) for r in drs}
            if len(set(vals.values())) != 1:
                mismatches.append({"key": key, "values": vals})
        comparisons[ds] = {"status": "match" if not mismatches else "mismatch", "mismatches": mismatches[:30], "mismatch_count": len(mismatches)}
        for r in drs:
            r["cross_language"] = comparisons[ds]["status"]
    return comparisons

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--only", nargs="*", default=None)
    args = ap.parse_args()
    pairs = [(ds, lang) for ds in DS for lang in LANGS]
    if args.only:
        wanted = set(args.only)
        pairs = [p for p in pairs if f"{p[0]}:{p[1]}" in wanted]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda p: run_peer(*p, args.timeout), pairs))
    comparisons = compare(results)
    for r in results:
        r.pop("fingerprints", None)
    summary = {"results": results, "comparisons": comparisons, "sizes": SIZES}
    outdir = ROOT / "test-results"
    outdir.mkdir(exist_ok=True)
    (outdir / "correctness-results.json").write_text(json.dumps(summary, indent=2) + "\n")
    for r in results:
        status = "PASS" if r["ok"] and r.get("cross_language", "match") == "match" else "FAIL"
        detail = r.get("cross_language", "")
        print(f"{r['ds']:10s} {r['lang']:5s} {status} lines={r['lines']:3d}/{r['expected_lines']:3d} {r.get('seconds', 0):.2f}s {detail} {r['error'][:100]}")
    print("comparisons:", {ds: c["status"] for ds, c in comparisons.items()})

if __name__ == "__main__":
    main()
