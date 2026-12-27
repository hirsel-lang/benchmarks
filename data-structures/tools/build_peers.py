#!/usr/bin/env python3
"""Build the downloaded peer solutions without modifying upstream sources."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
DS = ["btree", "dlist", "hashmap", "heap", "radix", "rbtree", "rtree", "skiplist", "unionfind"]
LANG_EXT = {"c": "c", "cpp": "cpp", "rust": "rs", "zig": "zig", "go": "go"}
LANGS = list(LANG_EXT)
BUILD = ROOT / "build"

def copy_upstream(ds: str, lang: str, out: Path) -> None:
    bench = ROOT / "benchmarks" / ds
    ext = LANG_EXT[lang]
    shutil.copy2(bench / "lang" / lang / f"driver.{ext}", out / f"driver.{ext}")
    sol = bench / "solutions" / "gemini-4-neon_high" / lang
    sources = [p for p in sol.iterdir() if p.name != "generation.log" and p.is_file()]
    if lang == "go":
        pkg = out / ds
        pkg.mkdir(parents=True)
        for p in sources:
            if p.suffix == ".go":
                shutil.copy2(p, pkg / p.name)
        # The upstream binding says a go.mod sits next to driver.go, but that
        # file is not publicly fetchable.  This generated module file is part
        # of the clean local harness rather than an upstream-source edit.
        (out / "go.mod").write_text("module bench\n\ngo 1.27\n")
    else:
        for p in sources:
            shutil.copy2(p, out / p.name)

def command_for(ds: str, lang: str) -> tuple[list[str], dict[str, str]]:
    env = os.environ.copy()
    if lang == "c":
        return [str(ROOT / "tools/linux-cc"), "-std=c17", "-O3", "-mcpu=native", "-flto", "-o", "driver"] + sorted(p.name for p in (BUILD / ds / lang).glob("*.c")), env
    if lang == "cpp":
        return [str(ROOT / "tools/linux-cxx"), "-std=c++20", "-O3", "-mcpu=native", "-flto", "-o", "driver"] + sorted(p.name for p in (BUILD / ds / lang).glob("*.cpp")), env
    if lang == "rust":
        return ["rustc", "--edition", "2024", "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "codegen-units=1", "-o", "driver", "driver.rs"], env
    if lang == "zig":
        zig = ROOT / ".toolchains/zig/zig"
        exe = str(zig) if zig.exists() else "zig"
        return [exe, "build-exe", "driver.zig", "-O", "ReleaseFast", "-lc", "-femit-bin=driver"], env
    if lang == "go":
        go = ROOT / ".toolchains/go/bin/go"
        exe = str(go) if go.exists() else "go"
        env["GOTOOLCHAIN"] = "local"
        return [exe, "build", "-o", "driver", "."], env
    raise AssertionError(lang)

def build_one(ds: str, lang: str) -> dict:
    out = BUILD / ds / lang
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    copy_upstream(ds, lang, out)
    cmd, env = command_for(ds, lang)
    started = time.monotonic()
    proc = subprocess.run(cmd, cwd=out, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    elapsed = time.monotonic() - started
    if proc.returncode == 0 and (out / "driver").is_file():
        (out / "build.json").write_text(json.dumps({
            "binary_sha256": hashlib.sha256((out / "driver").read_bytes()).hexdigest(),
            "build_flags": cmd,
        }) + "\n")
    return {
        "ds": ds,
        "lang": lang,
        "ok": proc.returncode == 0 and (out / "driver").exists(),
        "returncode": proc.returncode,
        "seconds": round(elapsed, 3),
        "command": cmd,
        "stdout": proc.stdout[-4000:],
        "stderr": proc.stderr[-8000:],
        "build_dir": str(out),
    }

def main() -> None:
    global BUILD
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--only", nargs="*", default=None, help="entries like btree:rust")
    ap.add_argument("--out", type=Path, default=None,
                    help="build here and write nothing else; exit 1 if a build fails")
    args = ap.parse_args()
    if args.out:
        BUILD = args.out.resolve()
    pairs = [(ds, lang) for ds in DS for lang in LANGS]
    if args.only:
        wanted = set(args.only)
        pairs = [p for p in pairs if f"{p[0]}:{p[1]}" in wanted]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda p: build_one(*p), pairs))
    if args.out:
        for r in results:
            if not r["ok"]:
                print(f"{r['ds']}:{r['lang']}: {r['stderr'] or r['stdout']}")
        raise SystemExit(any(not r["ok"] for r in results))
    out = ROOT / "test-results"
    out.mkdir(exist_ok=True)
    result_file = out / "build-results.json"
    if args.only and result_file.exists():
        try:
            prior = json.loads(result_file.read_text())
            replacement = {(r["ds"], r["lang"]): r for r in prior}
            for r in results:
                replacement[(r["ds"], r["lang"])] = r
            results_to_write = sorted(replacement.values(), key=lambda r: (r["ds"], r["lang"]))
        except Exception:
            results_to_write = results
    else:
        results_to_write = results
    result_file.write_text(json.dumps(results_to_write, indent=2) + "\n")
    for r in results:
        print(f"{r['ds']:10s} {r['lang']:5s} {'PASS' if r['ok'] else 'FAIL'} {r['seconds']:.2f}s")
        if not r["ok"]:
            print((r["stderr"] or r["stdout"]).splitlines()[:8])
    print(f"built {sum(r['ok'] for r in results)}/{len(results)}")

if __name__ == "__main__":
    main()
