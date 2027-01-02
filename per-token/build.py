#!/usr/bin/env python3
"""Compile time per source token of the Hirsel compiler and rustc, for workload.json.

build.py setup TOOLCHAIN SETUP
    export the pinned Hirsel sources and Rust crate, count the Hirsel tokens and build
    the crate's dependencies in both profiles
build.py run TOOLCHAIN SETUP hirsel|rust-dev|rust-release
    compile and link a program once without reuse on one allowed CPU, run it and print one JSON line

A clone at .clone beside this file serves both source exports instead of the network."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = "https://github.com/hirsel-lang/hirsel.git"
# The sources both compilers read never move with the toolchain under test.
HIRSEL_COMMIT = "63b538f72118f6e95ef9a234fd1417fae9a6851e"
HIRSEL_FILES = 585
HIRSEL_TOKENS = 5683173
RUST_COMMIT = "e615e5e1c3fc019acd6ed7c3533638ffb51ea22b"
CRATE = "hirsel-core-ir"
# The crate's 212 dep-info sources, counted with Pygments 2.17.2: whitespace and comments
# dropped, split literals, numeric suffixes and lifetime names joined.
RUST_TOKENS = 584326
# A program that links the crate and answers from it.
PROBE = """fn main() {
    let zero = hirsel_core_ids::ContentHash([0; 32]);
    println!("{}", hirsel_core_ir::code_revision(zero) != zero);
}
"""
PACKAGES = ["hirsel-compiler", "hirsel-source", "hirsel-unicode-text"]
CPU = str(min(os.sched_getaffinity(0)))


def export_sources(to, commit):
    remote = str(HERE / ".clone") if (HERE / ".clone").exists() else REPO
    objects = to.parent / "objects.git"
    sp.run(["git", "init", "--bare", "-q", objects], check=True)
    sp.run(["git", "-C", objects, "fetch", "-q", "--depth", "1", remote, commit], check=True)
    to.mkdir()
    with sp.Popen(["git", "-C", objects, "archive", commit], stdout=sp.PIPE) as archive:
        sp.run(["tar", "-C", to, "-xf", "-"], stdin=archive.stdout, check=True)
        if archive.wait() != 0:
            raise SystemExit(f"cannot export {commit}")


def sources(package):
    """The package's own sources: the manifest's first list, without its tests."""
    block = re.search(r"^    sources: \[\n(.*?)^    \]", (package / "hirsel.hdata").read_text(), re.S | re.M)
    return re.findall(r'\(\s*"([^"]+\.hirsel)"', block[1])


def hirsel_env(cache):
    return dict(os.environ, HIRSEL_CACHE_DIR=str(cache), HIRSEL_RESIDENT_MAX="0", HIRSEL_MAX_JOBS="1")


def cargo(setup, profile, *command):
    env = dict(os.environ, RUSTUP_TOOLCHAIN="1.99.0", CARGO_INCREMENTAL="0",
               CARGO_PROFILE_DEV_CODEGEN_UNITS="16", CARGO_PROFILE_RELEASE_CODEGEN_UNITS="16")
    flags = ["--release"] if profile.endswith("-release") else []
    return dict(args=["taskset", "-c", CPU, "cargo", *command, "-p", CRATE, *flags,
                      "--target-dir", setup / f"target-{profile}"],
                cwd=setup / "rust", env=env, check=True, stdout=sys.stderr)


def compile_crate(setup, profile, *where):
    sp.run(**cargo(setup, profile, "build", "--bin", "probe", *where))


def token_workspace(compiler, count):
    """Bind the counter to the lexer from the same source export it counts."""
    for package in PACKAGES[1:]:
        shutil.copytree(compiler / package, count / package)
    shutil.copytree(HERE / "tokens", count / "tokens")
    (count / "tokens/hirsel.hdata.in").rename(count / "tokens/hirsel.hdata")
    (count / "hirsel.hdata").write_text(
        'pkg_v1.Workspace(members: ["hirsel-source", "hirsel-unicode-text", "tokens"])\n')


def setup_all(toolchain, setup):
    export_sources(setup / "hirsel", HIRSEL_COMMIT)
    export_sources(setup / "rust", RUST_COMMIT)
    probe = setup / "rust/crates" / CRATE / "src/bin/probe.rs"
    probe.parent.mkdir()
    probe.write_text(PROBE)
    compiler = setup / "hirsel/compiler"
    count = setup / "count"
    token_workspace(compiler, count)
    sp.run([toolchain / "hirsel", "lock", ".", "--offline"], cwd=count, check=True, stdout=sys.stderr)
    sp.run([toolchain / "hirsel", "build", "tokens", "--frozen", "--dir", compiler, "--grant",
            "Stdout", "--grant", "Stderr", "--grant", "Args", "-o", "count-tokens"], cwd=count, check=True, stdout=sys.stderr)
    files = [f"{p}/{f}" for p in PACKAGES for f in sources(compiler / p)]
    tokens = int(sp.run([count / "count-tokens", *files], check=True, capture_output=True, text=True).stdout)
    if len(files) != HIRSEL_FILES or len(set(files)) != HIRSEL_FILES or tokens != HIRSEL_TOKENS:
        raise SystemExit(f"unexpected Hirsel corpus: {len(files)} files and {tokens} tokens")
    (setup / "tokens.json").write_text(json.dumps({"hirsel": tokens, "files": len(files)}) + "\n")
    for profile in ("rust-dev", "rust-release"):
        compile_crate(setup, profile)


def run(toolchain, setup, engine):
    if engine == "hirsel":
        tokens = json.loads((setup / "tokens.json").read_text())["hirsel"]
        shutil.copytree(setup / "hirsel/compiler", "compiler")
        image = Path("image").resolve()
        cmd = ["taskset", "-c", CPU, toolchain / "hirsel", "build", "hirsel-compiler",
               "--frozen", "--offline", "--json", "-o", image]
        begin = time.monotonic_ns()
        report = sp.run(cmd, cwd="compiler", env=hirsel_env(Path("cache").resolve()),
                        capture_output=True, text=True)
        ns = time.monotonic_ns() - begin
        if report.returncode:
            reason = report.stderr.strip() or report.stdout.strip()
            raise SystemExit(f"{engine} exited {report.returncode}: {reason}")
        native = json.loads(report.stdout.strip().splitlines()[-1])["result"]["native"]
        if native["compiled"] <= 0 or native["reused"] or native["artifact_hit"]:
            raise SystemExit(f"not a cold build: {native}")
        # The compiler names its modes when it is given one it does not have.
        ran = sp.run([image, "none"], capture_output=True, text=True)
        built = ran.returncode == 64 and "unknown mode `none`" in ran.stdout + ran.stderr
    elif engine in ("rust-dev", "rust-release"):
        tokens = RUST_TOKENS
        image = setup / f"target-{engine}" / ("release" if engine == "rust-release" else "debug") / "probe"
        sp.run(**cargo(setup, engine, "clean", "--offline"))
        if image.exists() or any((image.parent / "deps").glob("libhirsel_core_ir-*.rlib")):
            raise SystemExit("Rust target still present after clean")
        begin = time.monotonic_ns()
        compile_crate(setup, engine, "--offline")
        ns = time.monotonic_ns() - begin
        ran = sp.run([image], capture_output=True, text=True)
        built = ran.returncode == 0 and ran.stdout == "true\n"
    else:
        raise SystemExit(f"unknown engine: {engine}")
    print(json.dumps({"wall_ns": ns, "tokens": tokens, "ns_per_token": ns / tokens, "output_bytes": image.stat().st_size,
                      "ran": built}))


if __name__ == "__main__":
    command, toolchain, setup, *rest = sys.argv[1:]
    {"setup": setup_all, "run": run}[command](Path(toolchain), Path(setup), *rest)
