#!/usr/bin/env python3
"""LangArena's tasks in Hirsel, upstream SIMD-crate Rust, and matched-std Rust.

portable.py setup TOOLCHAIN SETUP [--matched-dir DIR]
    build every Hirsel port, fetch the pinned upstream commit and build its
    SIMD-crate Rust program (`rust-crates`), and optionally build pinned
    matched-std Rust twins (`rust-matched`) from DIR (verified against
    rust-matched/sources.tsv).
portable.py run SETUP hirsel|rust-crates|rust-matched|rust TASK
    run one task with upstream's full configuration pinned to the required
    homogeneous CPU count (1 CPU for single-threaded tasks, T CPUs for
    multi-threaded tasks like Matmul::T4/T8/T16) and print one JSON line with
    explicit `arm`, `peer_class`, and `cpus` metadata.

Both programs refuse an answer other than upstream's checksum. A clone at .upstream
beside this file replaces the network."""
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess as sp
import sys
import time

HERE = Path(__file__).resolve().parent
RUST_REVISION = "3c9f84ddaeec834c0631747cb789e8cfd602f993"
RUST_SHA256 = "07c8fc535e888d4737bcb9e2ac6e96f3c67a9d0b297b5aab295a75c0d579ae96"
REPO = "https://github.com/kostya/LangArena.git"
ETC = {"Sieve": "sieve", "TextRaytracer": "text_raytracer", "NeuralNet": "neural_net",
       "CacheSimulation": "cache_simulation", "GameOfLife": "game_of_life", "Words": "words"}
MODULES = ["base64", "binarytrees", "brainfuck", "calculator", "clbg", "compress", "distance", "graph",
           "hash", "json", "matmul", "maze", "sort", "template", *ETC.values()]
MATCHED_FLAGS = ["--edition", "2024", "-C", "opt-level=3", "-C", "target-cpu=x86-64-v2",
                 "-C", "overflow-checks=true", "-C", "codegen-units=1"]
ARM_META = {
    "hirsel": ("hirsel", "hirsel-std"),
    "rust-crates": ("rust-crates", "simd-crates"),
    "rust": ("rust-crates", "simd-crates"),
    "rust-matched": ("rust-matched", "matched-std"),
}


def module(task):
    group, name = task.split("::")
    return ETC[name] if group == "Etc" else group.lower()


def task_threads(task):
    """Return the thread count required by multi-threaded tasks (e.g. Matmul::T4 -> 4)."""
    m = re.search(r"::T(\d+)$", task)
    return max(1, int(m.group(1))) if m else 1


def _parse_cpu_list(text):
    out = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        low, _, high = part.partition("-")
        out.update(range(int(low), int(high or low) + 1))
    return out


def select_cpus(count, *, pcore_path=Path("/sys/devices/cpu_core/cpus"), allowed=None):
    """Select `count` homogeneous CPUs for `taskset -c`, preferring P-cores on hybrid hosts."""
    avail = sorted(os.sched_getaffinity(0) if allowed is None else allowed)
    pool = avail
    try:
        pcore_text = pcore_path.read_text().strip()
    except OSError:
        pcore_text = ""
    if pcore_text:
        pcores = sorted(_parse_cpu_list(pcore_text) & set(avail))
        if len(pcores) >= count:
            pool = pcores
    if len(pool) < count:
        raise SystemExit(f"task needs {count} CPUs, only {len(pool)} available in {pool}")
    return pool[:count]


def task_cpus(task, *, pcore_path=Path("/sys/devices/cpu_core/cpus"), allowed=None):
    return select_cpus(task_threads(task), pcore_path=pcore_path, allowed=allowed)


def resolve_arm(engine):
    if engine not in ARM_META:
        raise SystemExit(f"unknown engine {engine}; expected one of: {', '.join(ARM_META)}")
    return ARM_META[engine]


def rust_control(root):
    """Refuse a manifest, lock or source other than the pinned upstream's."""
    digest = hashlib.sha256()
    for path in [root / "Cargo.toml", root / "Cargo.lock", *sorted((root / "src").rglob("*"))]:
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode() + b"\0"
                          + hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != RUST_SHA256:
        raise SystemExit(f"{root}: not the Rust program of LangArena {RUST_REVISION}")


def load_matched_pins():
    pins = {}
    for line in (HERE / "rust-matched/sources.tsv").read_text().splitlines():
        if not line.strip():
            continue
        _, name, sha = line.split("\t")
        pins[name] = sha
    return pins


def setup_matched(matched_dir, setup):
    pins = load_matched_pins()
    out_dir = setup / "rust-matched"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, expected in pins.items():
        src = matched_dir / name
        if not src.is_file():
            raise SystemExit(f"missing pinned matched Rust twin {src}")
        got = hashlib.sha256(src.read_bytes()).hexdigest()
        if got != expected:
            raise SystemExit(f"{src}: sha256 {got} != pinned {expected}")
    env = dict(os.environ, RUSTUP_TOOLCHAIN="1.99.0")
    for mod in MODULES:
        src = matched_dir / f"{mod}.rs"
        if not src.is_file():
            continue
        sp.run(["rustc", *MATCHED_FLAGS, src, "-o", out_dir / mod],
               cwd=matched_dir, env=env, check=True, stdout=sys.stderr)


def setup_all(toolchain, setup, matched_dir=None):
    package = setup / "langarena"
    package.mkdir(parents=True)
    for path in [*HERE.glob("*.hirsel"), HERE / "hirsel.hdata", HERE / "hirsel.lock"]:
        shutil.copy2(path, package)
    shutil.copytree(HERE / "tests", package / "tests")
    env = dict(os.environ, HIRSEL_CACHE_DIR=str(setup / "cache"))
    manifest = package / "hirsel.hdata"
    for name in ["matmul", *(m for m in MODULES if m != "matmul")]:
        grants = ["--grant", "Tasks", "--grant", "Cores=16"] if name == "matmul" else []
        sp.run([toolchain / "hirsel", "build", ".", "--release", "--frozen", "--offline", "--entry",
                f"local/langarena@1/{name}/main", "--grant", "Stdout", "--grant", "Args", "--dir", HERE / "rust",
                *grants, "-o", name], cwd=package, env=env, check=True, stdout=sys.stderr)
        if name == "matmul":
            # An entry without Tasks refuses a package whose other modules spawn tasks.
            manifest.write_text("".join(line for line in manifest.read_text().splitlines(True)
                                        if '"matmul"' not in line and '"waiting"' not in line))
    upstream = setup / "upstream"
    clone = HERE / ".upstream"
    sp.run(["git", "init", "-q", upstream], check=True)
    sp.run(["git", "-C", upstream, "fetch", "-q", "--depth", "1", clone if clone.exists() else REPO,
            RUST_REVISION], check=True)
    sp.run(["git", "-C", upstream, "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
    rust_control(upstream / "rust")
    sp.run(["cargo", "build", "--release", "--locked", "--config", "profile.release.overflow-checks=true",
            "--config", "profile.release.codegen-units=1", "--target-dir", setup / "target"],
           cwd=upstream / "rust", env=dict(os.environ, RUSTUP_TOOLCHAIN="1.99.0"), check=True, stdout=sys.stderr)
    if matched_dir is not None:
        setup_matched(matched_dir, setup)


def peer_task(task):
    # Sort::Ordered is a Hirsel-only natural-order control. Run its faithful
    # upstream peer under the canonical Sort::Self row and keep the requested
    # control name in the outer manifest.
    return "Sort::Self" if task == "Sort::Ordered" else task


def build_run_command(setup, engine, task, *, cpus=None):
    arm, peer_class = resolve_arm(engine)
    chosen = task_cpus(task) if cpus is None else list(cpus)
    mask = ",".join(map(str, chosen))
    dispatched = task if arm == "hirsel" else peer_task(task)
    if arm == "hirsel":
        cmd = ["taskset", "-c", mask, setup / "langarena" / module(task), "run.js", dispatched]
        cwd = HERE / "rust"
    elif arm == "rust-matched":
        exe = setup / "rust-matched" / module(task)
        cmd = ["taskset", "-c", mask, exe, HERE / "rust/run.js", dispatched]
        cwd = HERE / "rust"
    else:
        cmd = ["taskset", "-c", mask, setup / "target/release/benchmarks", HERE / "rust/run.js", dispatched]
        cwd = None
    return cmd, cwd, arm, peer_class, chosen


def run(setup, engine, task):
    cmd, cwd, arm, peer_class, cpus = build_run_command(setup, engine, task)
    begin = time.monotonic_ns()
    ran = sp.run(cmd, cwd=cwd, stdout=sp.PIPE, text=True)
    ns = time.monotonic_ns() - begin
    dispatched = peer_task(task) if arm != "hirsel" else task
    ok = (ran.stdout.endswith(" status=OK\n") if arm in ("hirsel", "rust-matched")
          else re.search(rf"^{re.escape(dispatched)}: OK in ", ran.stdout, re.M))
    if ran.returncode or not ok:
        raise SystemExit(f"{arm} ({peer_class}) {task}: exit {ran.returncode}: {ran.stdout[-400:]}")
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
    print(json.dumps({
        "wall_ns": ns,
        "peak_bytes": peak,
        "ok": True,
        "arm": arm,
        "peer_class": peer_class,
        "cpus": cpus,
    }))


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "setup":
        matched_dir = None
        if len(rest) >= 4 and rest[2] == "--matched-dir":
            matched_dir = Path(rest[3])
        elif env_dir := os.environ.get("HIRSEL_LANGARENA_MATCHED"):
            matched_dir = Path(env_dir)
        setup_all(Path(rest[0]), Path(rest[1]), matched_dir=matched_dir)
    else:
        run(Path(rest[0]), *rest[1:])
