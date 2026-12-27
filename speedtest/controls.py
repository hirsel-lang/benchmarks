#!/usr/bin/env python3
"""Build the benchLANG primes program cold, unchanged and after one edit, for workload.json.

prepare OUT HIRSEL     write the three sources with the full input into OUT
step OUT HIRSEL ENGINE STEP
                       time STEP (cold, noop or edit) in the empty working directory, run what
                       was built and print one JSON line
"""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import time

import run

MARKERS = {"hirsel": ("primes/main.hirsel", "let checksum = bench_primes(limit)"),
           "rust": ("primes.rs", "bench_primes(PRIMES_LIMIT)"),
           "clang": ("primes.c", "bench_primes(PRIMES_LIMIT)")}


def task():
    return next(t for t in run.catalog_tasks("full") if t["package"] == "benchlang/primes")


def prepare(out, hirsel):
    upstream = run.HERE / ".upstream"
    if not upstream.is_dir():
        upstream = out / "upstream"
        sp.run(["git", "init", "-q", upstream], check=True)
        sp.run(["git", "-C", upstream, "fetch", "-q", "--depth", "1", run.PIN["repo"], run.PIN["commit"]], check=True)
        sp.run(["git", "-C", upstream, "checkout", "-q", "--detach", run.PIN["commit"]], check=True)
    if error := run.snapshot(upstream, out):
        raise SystemExit(error)
    for language in ("c", "rust"):
        ext = "c" if language == "c" else "rs"
        run.bench_source(out / f"suites/benchlang/{language}/bench.{ext}", task(), out)
    # Only the program's own timer, which no metric reads, needs the clock older C libraries lack.
    c = out / "primes.c"
    c.write_text("#include <time.h>\n#ifndef TIME_MONOTONIC\n#define TIME_MONOTONIC TIME_UTC\n#endif\n"
                 + c.read_text())
    shutil.copytree(run.HERE / "benchlang/primes", out / "primes", dirs_exist_ok=True)
    sp.run([hirsel, "lock", "primes", "--offline"], cwd=out, check=True, stdout=sp.DEVNULL,
           env=dict(os.environ, HIRSEL_CACHE_DIR=str(out / "cache")))


def pin_cpu():
    allowed = sorted(os.sched_getaffinity(0))
    return str(2 if 2 in allowed else allowed[0])


def build_command(engine, hirsel, source, here):
    if engine == "hirsel":
        return [hirsel, "build", "primes", "--release", "--frozen", "--offline",
                "--grant", "Stdout", "--grant", "Clock"]
    if engine == "rust":
        # Match Hirsel's incremental cache on noop/edit: rustc disables incremental
        # compilation under -C lto=fat, so compiler controls use RUST_CONTROL_BENCH
        # with an explicit per-run incremental cache directory.
        incr = here / "rustc-cache"
        incr.mkdir(exist_ok=True)
        return ["rustc", *run.RUST_CONTROL_BENCH, "-C", f"incremental={incr}", source]
    return [shutil.which("clang-21") or "clang", *run.CLANG_BENCH, source]


def step(out, hirsel, engine, name):
    source, marker = MARKERS[engine]
    here = Path.cwd()
    if engine == "hirsel":
        shutil.copytree(out / "primes", here / "primes")
    else:
        shutil.copy2(out / source, here / source)
    cmd = build_command(engine, hirsel, source, here)
    text = (here / source).read_text()
    if text.count(marker) != 1:
        raise SystemExit(f"{engine}: {source} has no unique line to edit")
    env = dict(os.environ, HIRSEL_CACHE_DIR=str(here / "cache"), HIRSEL_NO_RESIDENT="1",
               RUSTUP_TOOLCHAIN="1.98.1")
    cpu = pin_cpu()

    def clear_caches():
        for cache_dir in (here / "cache", here / "rustc-cache"):
            if cache_dir.exists():
                shutil.rmtree(cache_dir)
            cache_dir.mkdir(exist_ok=True)

    def build():
        begin = time.monotonic_ns()
        sp.run(["taskset", "-c", cpu, *cmd, "-o", "image"], env=env, check=True, stdout=sp.DEVNULL)
        return time.monotonic_ns() - begin

    clear_caches()
    ns = build()
    if name == "edit":
        (here / source).write_text(text.replace(marker, marker + " + 1"))
    if name != "cold":
        ns = build()
    sp.run(["strip", "--strip-all", "-o", "stripped", "image"], check=True)
    spec = task()
    word, count, *_ = sp.run(["./image", *spec["input_spec"]["args"]], check=True, capture_output=True,
                             text=True).stdout.split()
    if word != "primes":
        raise SystemExit(f"{engine}: unexpected output")
    print(json.dumps({"build_ns": ns, "image_bytes": (here / "stripped").stat().st_size,
                      "primes": int(count), "edited": int(count) - spec["expected_checksum"]}))


if __name__ == "__main__":
    command, out, hirsel, *rest = sys.argv[1:]
    {"prepare": prepare, "step": step}[command](Path(out), hirsel, *rest)
