"""Build every parquet-bench engine binary and record its identity.

    python3 tools/build.py [--out DIR] [--hirsel PATH]
                           [--parquet-dir DIR] [--parquet-rev REV]
                           [--workers 1 2 4 8 16] [--skip-rust] [--skip-hirsel]

Hirsel: the parquet package is exported from `--parquet-dir` at the committed
`--parquet-rev` (never the working tree), packed, and staged as a dependent
exactly as a consumer sees the archive. One `--release`
executable per worker count, because `build.workers` is fixed at build time;
the driver itself serves every dataset. Rust: `cargo build --release` of engines/rust with its committed lock.
Writes DIR/BUILD.json: binary sha256s, toolchain and crate versions, the
parquet commit and archive digest, and every flag.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import io
from pathlib import Path

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.environ.get("PARQUET_BENCH_BUILD", os.path.expanduser("~/.cache/parquet-bench-build"))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def sh(argv, cwd=None, env=None):
    p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"{' '.join(argv)} (cwd={cwd}) failed rc={p.returncode}\n{p.stdout[-4000:]}\n{p.stderr[-4000:]}")
    return p.stdout


def matches(binary, inputs):
    return (binary.get("inputs") == inputs and os.access(binary["path"], os.X_OK)
            and sha256(binary["path"]) == binary.get("sha256"))


def build_hirsel(a, out, info):
    hb = os.path.abspath(a.hirsel)
    env = dict(os.environ, PATH=os.path.dirname(hb) + ":" + os.environ["PATH"])
    rev = sh(["git", "-C", a.parquet_dir, "rev-parse", a.parquet_rev]).strip()
    version = sh([hb, "--version"], env=env).strip()
    compiler = next(line.split()[1] for line in version.splitlines() if line.startswith("compiler "))
    source = Path(HERE) / "engines/hirsel"
    common = dict(parquet_rev=rev, driver_sha256=sha256(source / "driver.hirsel"),
                  template_sha256=sha256(source / "hirsel.hdata.in"), kit_sha256=sha256(hb),
                  compiler_digest=compiler, builder_sha256=sha256(__file__))
    flags = ["--locked", "--release", "--set", f"build.root_limit={a.root_limit}", "--set", "build.workers=W",
             "--dir", ".", "--grant", "Stdout", "--grant", "Tasks", "--grant", "Clock"]
    inputs = {f"w{w}": dict(common, flags=[f.replace("workers=W", f"workers={w}") for f in flags])
              for w in a.workers}
    previous = info.get("hirsel", {})
    binaries = previous.get("binaries", {})
    keep = {key: binary for key, binary in binaries.items()
            if all(binary.get("inputs", {}).get(k) == v for k, v in common.items())}
    todo = [k for k in inputs if not a.reuse or not matches(keep.get(k, {}), inputs[k])]
    if not todo:
        return
    src = os.path.join(out, "stage", "parquet-src")
    shutil.rmtree(os.path.join(out, "stage"), ignore_errors=True)
    os.makedirs(src)
    tar = subprocess.run(["git", "-C", a.parquet_dir, "archive", "--format=tar", rev], capture_output=True, check=True).stdout
    tarfile.open(fileobj=io.BytesIO(tar)).extractall(src, filter="data")
    pkg = os.path.join(out, "stage", "parquet.hpkg")
    # The compiler confines every path it is given to its working directory.
    packed = sh([hb, "pack", "stage/parquet-src", "--output", "stage/parquet.hpkg"], cwd=out, env=env).splitlines()[0].split()
    digest = packed[2]
    if not digest.startswith("sha256:"):
        raise SystemExit(f"hirsel pack: {packed}")
    info["hirsel"] = {"bin": hb, "bin_sha256": common["kit_sha256"], "version": version,
                      "parquet": {"dir": a.parquet_dir, "commit": rev, "archive_root": digest,
                                  "archive_sha256": sha256(pkg), "source_tar_sha256": hashlib.sha256(tar).hexdigest()},
                      "flags": flags, "binaries": keep}
    stage = os.path.join(out, "stage", "driver")
    os.makedirs(stage)
    shutil.copy(pkg, stage)
    tmpl = open(os.path.join(HERE, "engines", "hirsel", "hirsel.hdata.in")).read()
    open(os.path.join(stage, "hirsel.hdata"), "w").write(tmpl.replace("@PARQUET_ROOT@", digest))
    shutil.copy(os.path.join(HERE, "engines", "hirsel", "driver.hirsel"), stage)
    sh([hb, "lock", "."], cwd=stage, env=env)
    sh([hb, "check", ".", "--locked"], cwd=stage, env=env)
    for key in todo:
        name = f"hirsel-{key}"
        exe = os.path.join(out, "bin", name)
        sh([hb, "build", ".", *inputs[key]["flags"], "-o", name], cwd=stage, env=env)
        shutil.copy(os.path.join(stage, name), exe)
        info["hirsel"]["binaries"][key] = {"path": exe, "sha256": sha256(exe), "inputs": inputs[key],
                                            "manifest_sha256": sha256(os.path.join(stage, "hirsel.hdata")),
                                            "lock_sha256": sha256(os.path.join(stage, "hirsel.lock"))}
        print(f"built {exe}", flush=True)


def build_rust(out, info, reuse, pages=False):
    root = Path(HERE) / "engines/rust"
    key, name = ("pages", "parquet-pages") if pages else ("rust", "pqrs")
    if pages:
        root = root / "pages"
    files = [root / "Cargo.toml", root / "Cargo.lock", *sorted((root / "src").rglob("*.rs"))]
    hashes = {str(f.relative_to(root)): sha256(f) for f in files}
    inputs = dict(files=hashes, fingerprint=hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
                  rustc=sh(["rustc", "--version"]).strip(), rustflags=os.getenv("RUSTFLAGS", ""),
                  flags=["--release", "--locked"])
    if pages:
        inputs["rustflags"] = "-C target-cpu=native"
        inputs["cpu"] = sh(["lscpu"]).split("Model name:")[-1].splitlines()[0].strip()
    if reuse and matches(info.get(key, {}), inputs):
        return
    target = os.path.join(out, "pages-rust" if pages else "rust")
    sh(["cargo", "build", *inputs["flags"]], cwd=root,
       env=dict(os.environ, CARGO_TARGET_DIR=target, RUSTFLAGS=inputs["rustflags"]))
    exe = os.path.join(out, "bin", name)
    shutil.copy(os.path.join(target, "release", name), exe)
    lock = (root / "Cargo.lock").read_text()
    if pages:
        import tomllib
        package = next(p for p in tomllib.loads(lock)["package"] if p["name"] == "parquet")
        rev = package["source"].split("#")[1]
        info[key] = dict(inputs=inputs, path=exe, sha256=sha256(exe), arrow_rs=rev,
                         features=["experimental", "snap", "zstd", "flate2-rust_backend"])
        print(f"built {exe}", flush=True)
        return
    ver = lock.split('name = "parquet"\nversion = "')[1].split('"')[0]
    info["rust"] = {"inputs": inputs, "path": exe, "sha256": sha256(exe), "rustc": sh(["rustc", "--version"]).strip(),
                    "parquet_crate": ver, "profile": "release (lto=thin, codegen-units=1)"}
    print(f"built {exe}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--hirsel", default=os.path.expanduser("~/.cache/hirsel/self-host/hirsel"))
    ap.add_argument("--parquet-dir", default="hirsel-parquet")
    ap.add_argument("--parquet-rev", default="e4e152fcb10a2fa20723db1135149df38e533f69")
    ap.add_argument("--workers", nargs="+", type=int, default=[1, 2, 4, 8, 16])
    ap.add_argument("--root-limit", type=int, default=24 << 30)
    ap.add_argument("--reuse", action="store_true", help="reuse matching input and executable hashes")
    ap.add_argument("--skip-rust", action="store_true")
    ap.add_argument("--skip-hirsel", action="store_true")
    ap.add_argument("--pages", action="store_true", help="build the single-worker driver and pinned RLE peer")
    ap.add_argument("--bench-rev", help="commit of a git archive export without .git")
    a = ap.parse_args()
    if a.pages:
        a.workers = [1]
    out = os.path.abspath(a.out)
    os.makedirs(os.path.join(out, "bin"), exist_ok=True)
    bj = os.path.join(out, "BUILD.json")
    info = json.load(open(bj)) if os.path.exists(bj) else {}
    if not a.skip_hirsel:
        build_hirsel(a, out, info)
    if not a.skip_rust:
        build_rust(out, info, a.reuse, a.pages)
    if a.pages:
        info["bench_rev"] = a.bench_rev or sh(["git", "rev-parse", "HEAD"], cwd=HERE).strip()
        info["toolchain_rev"] = Path(a.hirsel).resolve().with_name("revision").read_text().strip()
    with open(bj, "w") as f:
        json.dump(info, f, indent=1)
    print(f"wrote {bj}")


if __name__ == "__main__":
    main()
