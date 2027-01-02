#!/usr/bin/env python3
"""Build and verify SpeedTest programs locally. See METHOD.md for the measurement rules."""
import argparse
from collections import deque
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import statistics
import subprocess as sp
import sys
import tempfile
import time
import urllib.request

HERE = Path(__file__).resolve().parent
PIN = {"repo": "https://github.com/vx-lang/SpeedTest",
       "commit": "4daebb56d36606e16f4969b088f144f420bd98e6"}
GAME, BENCH = "benchmarks_game", "benchlang"
# The six external entries added to the Benchmarks Game, keyed as upstream bg.py names them.
# With rust and vx they form the eight external entries; benchLANG keeps rust and vx only.
ADDED = ("c", "c-clang", "cpp", "java", "ocaml", "python")
CONTROLS = ("rust", "vx")
EXTERNAL = (*CONTROLS, *ADDED)
DIRECT = "hirsel-direct"
RUST_PARITY = "rust-parity"
CLANG = "c-clang"
TRIO = (DIRECT, "rust", CLANG)
ARCHIVE = HERE / "results.json"
CLANG_BENCH = ["-std=c23", "-O3", "-march=native", "-flto", "-funroll-loops",
               "-ffp-contract=off", "-s"]
DIRECT_FLAGS = ["--frozen", "--offline"]
SUBJECTS = (DIRECT, *CONTROLS, RUST_PARITY, *ADDED)
LOAD_GATE = 0.25
TIMING_BOUNDARY = "process_launch"
PEER_BASELINE_SCHEMA = "hirsel-speedtest/peer-baseline/1"
HOST_IDENTITY_KEYS = ("hostname", "cpu_model", "cpus", "memory_bytes", "kernel", "arch",
                      "governor", "pinned_cpus")
ORDERS = ("alternating", "rotated")
RUST_GAME = ["-C", "opt-level=3", "-C", "target-cpu=native", "-C", "codegen-units=1"]
RUST_BENCH = ["--edition", "2024", *RUST_GAME, "-C", "lto=fat", "-C", "panic=abort",
              "-C", "strip=symbols"]
RUST_PARITY_GAME = ["-C", "opt-level=3", "-C", "target-cpu=x86-64-v2",
                    "-C", "overflow-checks=true", "-C", "codegen-units=1"]
RUST_PARITY_BENCH = ["--edition", "2024", *RUST_PARITY_GAME, "-C", "panic=abort",
                     "-C", "strip=symbols"]
RUST_PARITY_CARGO_FLAGS = "-C target-cpu=x86-64-v2 -C overflow-checks=true -C codegen-units=1"
RUST_CONTROL_BENCH = ["--edition", "2024", "-C", "opt-level=3", "-C", "target-cpu=x86-64-v2",
                      "-C", "overflow-checks=true", "-C", "panic=abort", "-C", "strip=symbols"]
VX_RELEASE = "375390d4b6d8a4e8f914e46cfa80f8d3f0ed3156"

# bg.py at the pin: the flags every program of a language gets, the tool, the source extension
# and how its version is asked.
C_FLAGS = ["-pipe", "-Wall", "-O3", "-fomit-frame-pointer", "-march=native"]
CPP_FLAGS = ["-c", "-pipe", "-O3", "-fomit-frame-pointer", "-march=native"]
OCAML_FLAGS = ["-noassert", "-unsafe", "-fPIC", "-nodynlink", "-inline", "100", "-O3"]
PEER = {
    "c": dict(tool="gcc", ext="c", flags=C_FLAGS, version="--version"),
    "c-clang": dict(tool="clang", ext="c", flags=C_FLAGS, version="--version"),
    "cpp": dict(tool="g++", ext="c++", flags=CPP_FLAGS, version="--version"),
    "java": dict(tool="java", ext="java", flags=[], version="--version"),
    "ocaml": dict(tool="ocamlopt", ext="ml", flags=OCAML_FLAGS, version="-version"),
    "python": dict(tool="python3", ext="py", flags=["-OO"], version="--version"),
}
# bg.py FLAGS: per program, "flags" before the source and "libs" after it, as in the site's
# make logs; "jvm" and "classpath" for Java. {suite}, {jars} and {opam_lib} are filled per run.
FLAGS = {
    ("binarytrees", "c"): {"flags": ["-fopenmp", "-I/usr/include/apr-1.0"], "libs": ["-lapr-1"]},
    ("binarytrees", "cpp"): {"flags": ["-std=gnu++17"], "libs": ["-ltbb"]},
    ("binarytrees", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
    ("fannkuchredux", "c"): {"flags": ["-pthread"]},
    ("fannkuchredux", "cpp"): {"flags": ["-std=c++17", "-fopenmp"], "libs": ["-fopenmp"]},
    ("fannkuchredux", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
    ("fasta", "cpp"): {"flags": ["-std=c++17"], "libs": ["-lpthread"]},
    ("fasta", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
    ("knucleotide", "c"): {"flags": ["-fopenmp", "-I{suite}/include"]},
    ("knucleotide", "cpp"): {"flags": ["-std=c++17"], "libs": ["-lpthread"]},
    ("knucleotide", "java"): {"classpath": ["{jars}/fastutil-8.3.1.jar"]},
    ("knucleotide", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
    ("mandelbrot", "c"): {"flags": ["-mno-fma", "-fno-finite-math-only", "-fopenmp",
                                    "-ffp-contract=off"]},
    ("mandelbrot", "c-clang"): {"flags": ["-fopenmp", "-ffp-contract=off"]},
    ("mandelbrot", "cpp"): {"flags": ["-fopenmp", "-ffp-contract=off"], "libs": ["-fopenmp"]},
    ("mandelbrot", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
    ("nbody", "cpp"): {"flags": ["-std=c++17"]},
    ("pidigits", "c"): {"libs": ["-lgmp"]},
    ("pidigits", "cpp"): {"flags": ["-std=c++14", "-g"], "libs": ["-lgmp", "-lgmpxx"]},
    ("pidigits", "ocaml"): {"libs": ["-I", "{opam_lib}/zarith", "zarith.cmxa"]},
    ("regexredux", "c"): {"flags": ["-fopenmp"], "libs": ["-lpcre2-8"]},
    ("regexredux", "cpp"): {"flags": ["-std=c++17"], "libs": ["-lpcre2-8", "-lpthread"]},
    ("regexredux", "ocaml"): {"libs": ["-I", "{opam_lib}/re", "unix.cmxa", "re.cmxa"]},
    ("revcomp", "c"): {"flags": ["-pthread"]},
    ("revcomp", "cpp"): {"flags": ["-DSIMD", "-std=c++11"]},
    ("revcomp", "java"): {"jvm": ["-Xmx3072m"]},
    ("revcomp", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
    ("spectralnorm", "c"): {"flags": ["-fopenmp"]},
    ("spectralnorm", "cpp"): {"flags": ["-fopenmp"], "libs": ["-fopenmp"]},
    ("spectralnorm", "ocaml"): {"libs": ["-I", "+unix", "unix.cmxa"]},
}
for (_task, _key), _value in list(FLAGS.items()):  # clang takes gcc's flags unless it has its own
    if _key == "c":
        FLAGS.setdefault((_task, "c-clang"), _value)
# bg.py OPAM_PACKAGES: the newest opam versions before the site's OCaml measurements.
OPAM_PACKAGES = (("zarith", "1.14"), ("re", "1.13.2"))
# A build that fails for a header, library or module the host lacks is a missing toolchain.
MISSING_DEPENDENCY = re.compile(r"fatal error: '?([\w./+-]+?)'?:? (?:No such file|file not found)"
                                r"|cannot find -l([\w.+-]+)|Unbound module (\w+)"
                                r"|error: package ([\w.]+) does not exist")
FASTUTIL = ("fastutil-8.3.1.jar",
            "https://repo1.maven.org/maven2/it/unimi/dsi/fastutil/8.3.1/fastutil-8.3.1.jar",
            "1ee5da1ebfdc86ab9574be3cc290769f319df901ae95932a118889b7c63636b9")


def groups_of(sid, trio=False):
    if sid == CLANG and trio:
        return (GAME, BENCH)
    return (GAME,) if sid in ADDED else (GAME, BENCH)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def probe(*cmd, cwd=None):
    try:
        return sp.check_output(cmd, cwd=cwd, text=True, stderr=sp.DEVNULL, timeout=15).strip()
    except (OSError, sp.SubprocessError):
        return None


def host():
    cpus = sorted(os.sched_getaffinity(0))
    model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text()
                  .splitlines() if line.startswith("model name")), platform.machine())
    governor = Path(f"/sys/devices/system/cpu/cpu{cpus[0]}/cpufreq/scaling_governor")
    return dict(hostname=platform.node(), cpu_model=model, cpus=os.cpu_count(),
                memory_bytes=os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
                kernel=platform.release(), arch=platform.machine(),
                governor=governor.read_text().strip() if governor.exists() else None,
                cpu_features=cpu_features(), core_types=core_types(cpus[:4]),
                pinned_cpus={GAME: cpus[:4], BENCH: cpus[:1]})


def cpu_features():
    """The vector and bit-manipulation instructions this host offers."""
    flags = next((line.split(":", 1)[1].split() for line in Path("/proc/cpuinfo").read_text()
                  .splitlines() if line.startswith("flags")), [])
    return sorted(f for f in flags if re.match(r"(sse|ssse|avx|bmi|fma|f16c|adx|aes|vaes|sha_ni|"
                                               r"popcnt|abm|vpclmul|pclmul)", f))


def core_types(cpus):
    """Performance or efficiency core per pinned CPU. A host with one kind reports "uniform"."""
    kinds = {}
    for kind in ("cpu_core", "cpu_atom"):
        path = Path(f"/sys/devices/{kind}/cpus")
        for part in path.read_text().strip().split(",") if path.exists() else []:
            low, _, high = part.partition("-")
            kinds.update({c: kind for c in range(int(low), int(high or low) + 1)})
    return {str(c): kinds.get(c, "uniform") for c in cpus}


def harness():
    commit = probe("git", "rev-parse", "HEAD", cwd=HERE)
    status = probe("git", "status", "--porcelain", "--", ".", ":!results/live/results.json",
                   ":!oracle-results.json", ":!partial-results.json", ":!weekly-results.json", cwd=HERE)
    return dict(repo="hirsel-benchmarks", commit=commit, dirty=status != "")


def peer_subject(sid):
    """An added external entry: the host's own toolchain, recorded, never a fixed version."""
    peer = PEER[sid]
    info = dict(id=sid, hostname=platform.node(), available=False, version=None,
                binary_sha256=None, flags=list(peer["flags"]), missing_reason=None)
    path = shutil.which(peer["tool"])
    version = probe(path, peer["version"]) if path else None
    if not version:
        info["missing_reason"] = f"{peer['tool']} missing or {peer['version']} failed"
        return info, None
    tool = Path(path).resolve()
    info["version"] = version.splitlines()[0]
    if sid == "java":
        # javac and the runtime image come from the same JDK as the java launcher.
        javac = tool.with_name("javac")
        compiler = probe(javac, "-version") if javac.is_file() else None
        modules = tool.parents[1] / "lib/modules"
        if not compiler or not modules.is_file():
            info["missing_reason"] = f"javac or lib/modules missing beside {tool}"
            return info, None
        info.update(compiler_version=compiler.splitlines()[0], runtime_sha256=digest(modules))
    info["binary_sha256"] = digest(tool)
    info["available"] = True
    return info, str(tool)


def subject(sid, hirsel, package_store):
    if sid in PEER:
        return peer_subject(sid)
    if sid == "rust":
        tool = "rustc"
        flags = ["-C", "target-cpu=native"]
    elif sid == RUST_PARITY:
        tool = "rustc"
        flags = ["-C", "target-cpu=x86-64-v2", "-C", "overflow-checks=true"]
    elif sid == "vx":
        tool = os.getenv("VXC", "vxc")
        flags = ["-O3", "-c"]
    elif sid == DIRECT:
        tool = hirsel
        flags = DIRECT_FLAGS.copy()
        if package_store:
            flags += ["--package-store", str(package_store.resolve())]
    else:
        raise ValueError(f"unknown live subject {sid}")
    path = shutil.which(tool)
    info = dict(id=sid, hostname=platform.node(), available=False, version=None, commit=None, binary_sha256=None,
                flags=flags, missing_reason=None)
    version = probe(path, "--version") if path else None
    if not version:
        info["missing_reason"] = f"{tool} missing or --version failed"
        return info, None
    compiler = Path(path).absolute()
    info["version"] = version.splitlines()[0]
    if sid in ("rust", RUST_PARITY):
        parity = sid == RUST_PARITY
        info["peer_class"] = "matched-parity" if parity else "native-ceiling"
        info["flags_by_group"] = ({GAME: RUST_PARITY_GAME, BENCH: RUST_PARITY_BENCH}
                                  if parity else {GAME: RUST_GAME, BENCH: RUST_BENCH})
        verbose = probe(path, "-vV") or ""
        info["commit"] = next((x.split()[-1] for x in verbose.splitlines()
                               if x.startswith("commit-hash:")), None)
        cpu_flag = "target-cpu=x86-64-v2" if parity else "target-cpu=native"
        info["isa"] = sorted(re.findall(r'^target_feature="(.+)"$', probe(
            path, "--print", "cfg", "-C", cpu_flag) or "", re.M))
        sysroot = probe(path, "--print", "sysroot")
        actual = Path(sysroot) / "bin/rustc" if sysroot else compiler
        if actual.is_file():
            compiler = actual
    elif sid == "vx":
        runtime = compiler.resolve().parents[1] / "lib/libvx_std_core.so"
        if info["version"] != f"vxc 0.0.7 ({VX_RELEASE[:8]})":
            info["missing_reason"] = "expected official vxc 0.0.7 (375390d4)"
            return info, None
        if not runtime.is_file() or not shutil.which("cc"):
            info["missing_reason"] = f"Vx needs cc and {runtime}"
            return info, None
        info.update(commit=VX_RELEASE, runtime_sha256=digest(runtime))
    info["binary_sha256"] = digest(compiler)
    if sid == DIRECT:
        info["backend"] = "direct"
        info["isa"] = "x86-64 baseline, wider instructions behind a CPU probe at run time"
        metadata = compiler.resolve().with_name("hirsel-build.json")
        if metadata.is_file():
            try:
                build = json.loads(metadata.read_text())
            except (OSError, ValueError):
                build = {}
            if build.get("hirsel_sha256") == info["binary_sha256"] and build.get("version"):
                info["commit"] = build.get("commit")
                info["release"] = dict(tag="v" + build["version"].removeprefix("v"),
                                       source_commit=info["commit"])
    info["available"] = True
    return info, str(compiler)


def snapshot(root, work):
    """Use only tracked, pinned inputs. Never build inside either checkout."""
    if probe("git", "rev-parse", "HEAD", cwd=root) != PIN["commit"]:
        return "missing upstream checkout or wrong SpeedTest commit"
    listing = probe("git", "ls-tree", "-r", "HEAD", "--", "suites", cwd=root)
    if not listing:
        return "missing upstream suites"
    for line in listing.splitlines():
        meta, name = line.split("\t")
        src = root / name
        if not src.is_file():
            continue
        data = src.read_bytes()
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != meta.split()[-1]:
            return f"modified upstream source {name}"
        dest = work / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return None


def bench_source(src, task, work):
    # Keep the selected invocation and its timer verbatim. Each process runs one workload.
    entry = "int main()" if src.suffix == ".c" else "fn main()"
    code, main = src.read_text().split(entry, 1)
    lines = main.splitlines()
    name = task["id"]
    if src.suffix == ".c":
        call, = [l for l in lines if f'report("{name}"' in l]
        body = [*lines[1:3], call, "    return 0;"]
    elif src.suffix == ".rs":
        call, = [l for l in lines if f'run("{name}"' in l]
        body = [call]
    else:
        index, = [i for i, l in enumerate(lines) if f'println!("{name} ' in l]
        body = lines[index - 2:index + 1] + ["  return 0;"]
    for key, value in task["parameters"].items():
        pattern = rf"(const {key}\s*:\s*\w+ = )([0-9_]+)(u32)?;"
        if src.suffix == ".c":
            pattern = rf"(constexpr int {key}\s*=\s*)([0-9]+)(u?);"
        original = re.search(pattern, code)
        if not original:
            raise ValueError(f"missing {key} in {src}")
        if int(original[2]) != value:
            code = re.sub(pattern, rf"\g<1>{value}\g<3>;", code)
    dest = work / f"{name}{src.suffix}"
    dest.write_text(code + entry + "\n".join([lines[0], *body, "}", ""]))
    return dest


def compile_step(cmd, cwd, **kwargs):
    sp.run(cmd, cwd=cwd, check=True, timeout=600, stderr=sp.PIPE,
           stdout=kwargs.pop("stdout", sp.DEVNULL), **kwargs)


def vx_flags(task, desc):
    flags = desc["flags"]
    if task["group"] == GAME and task["id"] == "knucleotide":
        # vxc 0.0.7 traps while lowering this program with its default emitter.
        flags = [*flags, "--legacy-codegen"]
        desc.setdefault("flags_by_task", {})[f"{GAME}/knucleotide"] = flags
    return flags


def peer_source(work, name, sid):
    sources = sorted((work / "suites/benchmarksgame" / name / sid).glob(f"*.{PEER[sid]['ext']}"))
    if len(sources) != 1:
        raise FileNotFoundError(f"upstream {name}/{sid} has {len(sources)} programs, not one")
    return sources[0]


def peer_flags(task, desc):
    """Record the program's own flags as bg.py states them, before paths are filled in."""
    extra = FLAGS.get((task["id"], desc["id"]), {})
    if extra:
        desc.setdefault("flags_by_task", {})[f"{GAME}/{task['id']}"] = extra
    return extra


def prepared_binary(task, desc, root, work):
    group, name, sid = task["group"], task["id"], desc["id"]
    if sid == "vx":
        vx_flags(task, desc)
    if sid in PEER:
        peer_flags(task, desc)
        if sid == "python":
            return peer_source(work, name, sid)
    if sid in ("rust", RUST_PARITY) and group == GAME and name != "nbody":
        exe = root / ("cargo-parity/release" if sid == RUST_PARITY else "cargo/release") / name
    else:
        exe = root / f"{group}-{name}-{sid}"
    if sid == "java":
        if not list(exe.glob("*.class")):
            raise FileNotFoundError(f"missing prepared classes in {exe}")
    elif not exe.is_file() or not os.access(exe, os.X_OK):
        raise FileNotFoundError(f"missing prepared executable {exe}")
    return exe


def opam_library(name, version, opam_lib):
    """An OCaml library bg.py installs with opam, at the exact version it pins."""
    if not opam_lib:
        raise RuntimeError(f"OCaml needs {name}.{version} from opam: pass --opam-lib")
    meta = opam_lib / name / "META"
    found = re.search(r'^version\s*=\s*"([^"]+)"', meta.read_text(), re.M) if meta.is_file() else None
    if not found or found[1] != version:
        raise RuntimeError(f"OCaml needs {name}.{version} in {opam_lib}, found "
                           f"{found[1] if found else 'none'}")


def fastutil(jars, cache):
    """fastutil 8.3.1 for Java knucleotide, from Maven or a local copy, checked by sha256."""
    name, url, want = FASTUTIL
    jar = jars / name
    if not jar.is_file():
        jars.mkdir(parents=True, exist_ok=True)
        if cache:
            shutil.copyfile(cache, jar)
        else:
            try:
                with urllib.request.urlopen(url, timeout=60) as response:
                    jar.write_bytes(response.read())
            except OSError as exc:
                raise RuntimeError(f"cannot fetch {name}: {exc}") from exc
    if digest(jar) != want:
        jar.unlink()
        raise RuntimeError(f"{name} sha256 differs from {want}")
    return jar


def build_peer(task, desc, compiler, work, upstream_error, options):
    """bg.py's build steps at the pin, one program per task and language."""
    sid, name = desc["id"], task["id"]
    if upstream_error:
        raise FileNotFoundError(upstream_error)
    if sid == CLANG and task["group"] == BENCH:
        src = bench_source(work / "suites/benchlang/c/bench.c", task, work)
        out = work / f"{BENCH}-{name}-{sid}"
        compile_step([compiler, *CLANG_BENCH, src, "-o", out], work)
        return out
    src = peer_source(work, name, sid)
    extra = peer_flags(task, desc)
    names = {"suite": str(work / "suites/benchmarksgame"), "jars": str(work / "jars"),
             "opam_lib": str(options.opam_lib)}
    if any("{opam_lib}" in a for a in extra.get("libs", [])):
        for library, version in OPAM_PACKAGES:
            if f"{{opam_lib}}/{library}" in extra["libs"]:
                opam_library(library, version, options.opam_lib)
    extra = {k: [a.format(**names) for a in v] for k, v in extra.items()}
    flags, libs = extra.get("flags", []), extra.get("libs", [])
    out = work / f"{GAME}-{name}-{sid}"
    if sid in ("c", "c-clang"):
        compile_step([compiler, *C_FLAGS, *flags, src, "-o", out, *libs], work)
    elif sid == "cpp":
        obj = out.with_suffix(".o")
        compile_step([compiler, *CPP_FLAGS, *flags, src, "-o", obj], work)
        compile_step([compiler, obj, "-o", out, *libs], work)
    elif sid == "ocaml":
        # ocamlopt writes its object files next to the source, so it builds in a copy.
        folder = work / f"{GAME}-{name}-ocaml.build"
        folder.mkdir()
        shutil.copyfile(src, folder / src.name)
        compile_step([compiler, *OCAML_FLAGS, *libs, "-ccopt", "-march=native", src.name,
                      "-o", out], folder)
    elif sid == "java":
        if name == "knucleotide":
            fastutil(work / "jars", options.fastutil_jar)
        out.mkdir()
        shutil.copyfile(src, out / f"{name}.java")  # a public class needs a file of its name
        classpath = ":".join([str(out), *extra.get("classpath", [])])
        compile_step([Path(compiler).with_name("javac"), "-d", out, "-cp", classpath,
                      out / f"{name}.java"], work)
    else:
        return src
    return out


def launch(task, sid, artifact, compiler, root):
    """The command that runs a built program; root holds the jars for Java."""
    if sid == "java":
        extra = FLAGS.get((task["id"], sid), {})
        classpath = [str(artifact), *(a.format(jars=root / "jars")
                                      for a in extra.get("classpath", []))]
        return [compiler, *extra.get("jvm", []), "-cp", ":".join(classpath), task["id"]]
    if sid == "python":
        return [compiler, *PEER[sid]["flags"], artifact]
    return [artifact]


def artifact_facts(path):
    """Bytes and sha256 of the program itself: the executable, the class files or the source."""
    if not path.is_dir():
        return path.stat().st_size, digest(path)
    files = sorted(path.rglob("*.class"))
    combined = hashlib.sha256()
    for file in files:
        combined.update(f"{file.relative_to(path)}\0{digest(file)}\n".encode())
    return sum(f.stat().st_size for f in files), combined.hexdigest()


def linked(path):
    listing = probe("ldd", path) or ""
    return {Path(m[1]).resolve() for m in re.finditer(r"(/\S+) \(0x", listing)}


def shared_runtime(cmd, sid):
    """What a program shares with every other program of its toolchain, counted apart from its
    own artifact: its dynamic libraries; for Java and Python also the launcher or interpreter,
    and for Java the JVM, its module image and the classpath jars. Python's imported standard
    library modules are not counted."""
    head = Path(cmd[0]).resolve()
    files = set(linked(head))
    if sid in ("java", "python"):
        files.add(head)
    if sid == "java":
        home = head.parents[1]
        jvm = home / "lib/server/libjvm.so"
        files |= {home / "lib/modules", jvm, *linked(jvm)}
        files |= {Path(p).resolve() for p in cmd[cmd.index("-cp") + 1].split(":")[1:]}
    files = sorted(f for f in files if f.is_file())
    return sum(f.stat().st_size for f in files), [str(f) for f in files]


def build_identity(exe):
    """The source root and plan the compiler reports for the executable it wrote."""
    built = json.loads(exe.with_suffix(".json").read_text())["result"]
    native = built["native"]
    if native["identity"] != digest(exe):
        raise ValueError(f"{exe.name} is not the executable its build reported")
    plan = native["plan"]
    return dict(source_root=built["root"], build_plan={k: plan[k] for k in (
        "codegen", "target", "abi", "workers", "key")}, compiler=plan["tools"]["driver"])


def hirsel_package(task, work):
    package = work / "native" / task["package"]
    if not (package / "hirsel.hdata").is_file() or not list(package.glob("*.hirsel")):
        raise FileNotFoundError(f"missing Hirsel package {task['package']}")
    return package


def grants(task, package):
    """The command-line grants a package without manifest grants needs, and no others."""
    if re.search(r"grants:\s*Some", (package / "hirsel.hdata").read_text()):
        return []
    out = ["--grant", "Stdout"]
    if task["group"] == BENCH:
        out += ["--grant", "Clock"]
    elif task["input_spec"]["stdin"]:
        out += ["--grant", "Stdin"]
    elif task["id"] in ("spectralnorm", "mandelbrot", "binarytrees", "fannkuchredux"):
        out += ["--grant", "Tasks"]
    return out


def catalog_tasks(profile):
    """The catalog's tasks with the given profile's inputs and oracles merged in."""
    catalog = json.loads((HERE / "tasks.json").read_text())
    if catalog["upstream"] != PIN:
        raise ValueError("wrong upstream pin in catalog")
    return [dict({k: v for k, v in spec.items() if k not in ("oracle", "full")}, **spec[profile])
            for spec in catalog["tasks"]]


def build(task, desc, compiler, work, upstream_error, options):
    sid, name = desc["id"], task["id"]
    if sid in PEER:
        return build_peer(task, desc, compiler, work, upstream_error, options)
    exe = work / f"{task['group']}-{name}-{sid}"
    game = work / "suites/benchmarksgame"
    if sid == DIRECT:
        package = hirsel_package(task, work)
        cmd = [compiler, "build", package.relative_to(work), *desc["flags"], "--json",
               *grants(task, package), "-o", exe.name]
        done = sp.run(cmd, cwd=work, timeout=600, stdout=sp.PIPE, stderr=sp.PIPE,
                      env=dict(os.environ, HIRSEL_NO_RESIDENT="1"))
        if done.returncode:
            raise sp.CalledProcessError(done.returncode, cmd, stderr=done.stderr or done.stdout)
        exe.with_suffix(".json").write_bytes(done.stdout)
        return exe
    if upstream_error:
        raise FileNotFoundError(upstream_error)
    if task["group"] == BENCH:
        rust_arm = sid in ("rust", RUST_PARITY)
        ext = "rs" if rust_arm else "vx"
        src_dir = "rust" if rust_arm else sid
        src = bench_source(work / "suites/benchlang" / src_dir / f"bench.{ext}", task, work)
    else:
        rust_arm = sid in ("rust", RUST_PARITY)
        folder = game / name / ("rust" if rust_arm else sid)
        src = next(folder.glob("*.rs" if rust_arm else "*.vx"), None)
        if src is None:
            raise FileNotFoundError(f"missing upstream {name}/{sid}")
    if sid in ("rust", RUST_PARITY):
        parity = sid == RUST_PARITY
        bench_flags = RUST_PARITY_BENCH if parity else RUST_BENCH
        game_flags = RUST_PARITY_GAME if parity else RUST_GAME
        cargo_flags = RUST_PARITY_CARGO_FLAGS if parity else "-C target-cpu=native"
        cargo_dir = work / ("cargo-parity" if parity else "cargo")
        if task["group"] == BENCH:
            compile_step([compiler, *bench_flags, src, "-o", exe], work)
        elif name == "nbody":  # No crate dependencies in the upstream manifest.
            compile_step([compiler, "--crate-name", name, *game_flags, src, "-o", exe], work)
        else:
            if not shutil.which("cargo"):
                raise RuntimeError("cargo required for the pinned Rust dependencies")
            compile_step(["cargo", "build", "--release", "--locked", "-p", name,
                          "--target-dir", cargo_dir], game,
                         env=dict(os.environ, RUSTC=compiler, RUSTFLAGS=cargo_flags))
            exe = cargo_dir / "release" / name
    else:
        obj = exe.with_suffix(".o")
        libs = {"pidigits": ["-lgmp"], "regexredux": ["-lpcre2-8"]}.get(name, [])
        lib = Path(compiler).resolve().parents[1] / "lib"
        flags = vx_flags(task, desc)
        compile_step([compiler, *flags, src, "-o", obj], work)
        compile_step(["cc", obj, lib / "libvx_std_core.so", f"-Wl,-rpath,{lib}",
                      "-lm", "-lpthread", "-ldl", *libs, "-s", "-o", exe], work)
    return exe


def prepare_reference(task, work):
    src = work / "suites/benchmarksgame/mandelbrot/c/mandelbrot.gcc-6.c"
    exe = work / "mandelbrot-c"
    compile_step(["gcc", "-pipe", "-Wall", "-O3", "-fomit-frame-pointer", "-march=native",
                  "-mno-fma", "-fno-finite-math-only", "-fopenmp", "-ffp-contract=off",
                  src, "-o", exe], work)
    reference = work / "mandelbrot.pbm"
    with reference.open("wb") as stream:
        compile_step([exe, *task["input_spec"]["args"]], work, stdout=stream)
    if digest(reference) != task["reference_sha256"]:
        raise ValueError("C reference differs from upstream expected.json")


def prepare_input(task, work, upstream_error, prepared=None):
    if task["validation_mode"] == "pbm":
        if prepared:
            reference = prepared / "mandelbrot.pbm"
            if digest(reference) != task["reference_sha256"]:
                raise ValueError("prepared C reference SHA-256 mismatch")
            (work / reference.name).symlink_to(reference)
        else:
            prepare_reference(task, work)
    label = task["input_spec"]["stdin"]
    if not label:
        return Path(os.devnull)
    if upstream_error:
        raise FileNotFoundError(upstream_error)
    game = work / "suites/benchmarksgame"
    if prepared and label.startswith("fasta "):
        path = prepared / f"input-{label.split()[1]}"
    elif label.startswith("fasta "):
        n = label.split()[1]
        path = work / f"input-{n}"
        fasta = work / "input-generator"
        if not shutil.which("gcc"):
            raise RuntimeError("gcc required for full synthetic stdin")
        if not fasta.exists():
            compile_step(["gcc", "-pipe", "-Wall", "-O3", "-fomit-frame-pointer", "-march=native",
                          game / "fasta/c/fasta.gcc-3.c", "-o", fasta], work)
        with path.open("wb") as stream:
            compile_step([fasta, n], work, stdout=stream)
    else:
        path = game / task["id"] / label
    if digest(path) != task["input_sha256"]:
        raise ValueError(f"input SHA-256 mismatch for {label}")
    return path


def result(status=None, reason=None):
    return dict(status=status, refusal_reason=reason, output_verified=False, output_sha256=None,
                samples_ms=[], samples=[], median_ms=None, min_ms=None, max_ms=None, iqr_ms=None,
                max_rss_kb=None, binary_bytes=None, binary_sha256=None,
                shared_runtime_bytes=None, ratio_vs_rust=None, ratio_vs_vx=None)


def error_row(error):
    if isinstance(error, sp.TimeoutExpired):
        return result("timeout", f"build or setup exceeded {error.timeout}s")
    if isinstance(error, sp.CalledProcessError):
        status = f"exited {error.returncode}"
        if error.returncode < 0:
            status += f" ({signal.Signals(-error.returncode).name})"
        detail = error.stderr.decode(errors="replace").strip()[-1600:]
        missing = MISSING_DEPENDENCY.search(detail)
        if missing:
            return result("missing_toolchain", f"{Path(error.cmd[0]).name}: host lacks "
                          f"{next(g for g in missing.groups() if g)}: {missing[0]}")
        return result("compile_error", f"{Path(error.cmd[0]).name} {status}"
                      + (f": {detail}" if detail else ""))
    if isinstance(error, RuntimeError):
        return result("missing_toolchain", str(error))
    if isinstance(error, FileNotFoundError):
        return result("missing_impl", str(error))
    return result("compile_error", str(error))


def verify(task, path, sid=None):
    try:
        return check_output(task, path)
    except ValueError:
        # Upstream's own exception (bg.py SMALL_CHECK_FAILS) excuses exactly these bytes from
        # exactly this subject, and nothing else.
        known = task.get("known_discrepancy") or {}
        if (sid is None or known.get("subject") != sid or path.stat().st_size != known["bytes"]
                or digest(path) != known["sha256"]):
            raise
        return {"output_sha256": known["sha256"], "known_discrepancy": known["reason"]}


def check_output(task, path):
    if task["validation_mode"] == "pbm":
        if path.stat().st_size != task["output_bytes"]:
            raise ValueError(f"wrong PBM length {path.stat().st_size}")
        data = path.read_bytes()
        if not data.startswith(task["pbm_header"].encode()):
            raise ValueError("wrong PBM header")
        reference = (path.parent / "mandelbrot.pbm").read_bytes()
        different = 0
        if data != reference:
            different = sum(a != b for a, b in zip(data, reference, strict=True))
        if different > len(data) // 1000:
            raise ValueError(f"{different} bytes differ from C, above the rounding audit bound")
        return dict(output_sha256=hashlib.sha256(data).hexdigest(),
                    bytes_different_from_c=different, pbm_header=task["pbm_header"],
                    output_bytes=len(data))
    if task["validation_mode"] == "sha256":
        actual = digest(path)
        if actual != task["expected_sha256"]:
            raise ValueError(f"expected SHA-256 {task['expected_sha256']}, got {actual}")
        return {"output_sha256": actual}
    if task["validation_mode"] != "checksum" or path.stat().st_size > 256:
        raise ValueError("unexpected validation mode or oversized checksum line")
    line, = path.read_text().splitlines()
    name, checksum, seconds = line.split()
    if name != task["id"] or not math.isfinite(float(seconds)) or float(seconds) < 0:
        raise ValueError("invalid workload name or elapsed time")
    if not re.fullmatch(r"-?[0-9]+", checksum) or int(checksum) != task["expected_checksum"]:
        raise ValueError(f"expected checksum {task['expected_checksum']}, got {checksum}")
    canonical = hashlib.sha256(f"{name} {checksum}\n".encode()).hexdigest()
    if canonical != task["expected_sha256"]:
        raise ValueError("noncanonical checksum")
    return {"output_sha256": canonical, "raw_output_sha256": digest(path),
            "checksum": int(checksum)}


def run_once(task, program, stdin, cpus, work, timeout, sid=None):
    if not set(cpus).issubset(os.sched_getaffinity(0)):
        return result("runtime_error", f"pinned CPUs {cpus} no longer available")
    output, rss = work / "stdout", work / "rss"
    cmd = ["timeout", "-k", "5", str(timeout), "/usr/bin/time", "-f", "%M", "-o", rss,
           "taskset", "-c", ",".join(map(str, cpus)), *program, *task["input_spec"]["args"]]
    load1 = os.getloadavg()[0]
    with stdin.open("rb") as source, output.open("wb") as sink:
        start = time.monotonic_ns()
        process = sp.run(cmd, cwd=work, stdin=source, stdout=sink, stderr=sp.PIPE)
        ms = (time.monotonic_ns() - start) / 1e6
    if process.returncode:
        status = "timeout" if process.returncode in (124, 137) else "runtime_error"
        return result(status, f"exit {process.returncode}: {process.stderr.decode(errors='replace')[-1000:]}")
    try:
        evidence = verify(task, output, sid)
    except ValueError as exc:
        failed = result("output_mismatch", str(exc))
        failed["output_sha256"] = digest(output)
        return failed
    return dict(ms=ms, max_rss_kb=int(rss.read_text()), load1=load1, **evidence)


def finish(task):
    rows = task["results"]
    for row in rows.values():
        if row["status"]:
            continue
        samples = row["samples"]
        times = [s["ms"] for s in samples]
        q1, _, q3 = statistics.quantiles(times, method="inclusive") if len(times) > 1 else (0, 0, 0)
        row.update(status="pass", output_verified=True, samples_ms=times,
                   median_ms=statistics.median(times), min_ms=min(times), max_ms=max(times),
                   iqr_ms=q3 - q1, max_rss_kb=max(s["max_rss_kb"] for s in samples))
    if (task["group"], task["id"], task["input_spec"]["args"]) == (BENCH, "fib", ["43"]):
        rust, vx = rows.get("rust", {}), rows.get("vx", {})
        if rust.get("status") == vx.get("status") == "pass" and rust["median_ms"] >= 100 * vx["median_ms"]:
            vx.update(status="optimization_anomaly",
                      refusal_reason="unresolved fib(43) optimization anomaly (Rust/Vx >= 100)")
    for row in rows.values():
        for peer in CONTROLS:
            row[f"ratio_vs_{peer}"] = None
            if row["status"] == "pass" and rows.get(peer, {}).get("status") == "pass":
                row[f"ratio_vs_{peer}"] = row["median_ms"] / rows[peer]["median_ms"]


def prepare_native(work, hirsels, package_store):
    native = work / "native"
    native.mkdir()
    for name in ("hirsel.hdata", "hirsel.lock"):
        shutil.copyfile(HERE / name, native / name)
    for folder in ("tasks", "benchlang"):
        shutil.copytree(HERE / folder, native / folder)
    if not (HERE / "vendor").is_dir():
        return
    shutil.copytree(HERE / "vendor", native / "vendor")
    # --offline builds refuse an Archive dependency the store has not admitted.
    # A locked fetch admits vendor/*.hpkg, the only pinned packages here; a
    # failure reappears as the failing package's build error.
    store = ["--package-store", str(package_store.resolve())] if package_store else []
    for hirsel in hirsels:
        done = sp.run([hirsel, "fetch", native.name, "--locked", *store], cwd=work, timeout=600,
                      stdout=sp.PIPE, stderr=sp.STDOUT, env=dict(os.environ, HIRSEL_NO_RESIDENT="1"))
        if done.returncode:
            print(done.stdout.decode(errors="replace").strip(), file=sys.stderr)


def record(row, sample, rnd, seq):
    if sample.get("status"):
        row.update(status=sample["status"], samples=[], output_sha256=sample["output_sha256"],
                   refusal_reason=f"round {rnd}: {sample['refusal_reason']}")
    elif rnd > 0:
        row["samples"].append(dict(sample, round=rnd, seq=seq))
        for key in ("output_sha256", "checksum", "pbm_header", "output_bytes",
                    "bytes_different_from_c", "known_discrepancy"):
            if key in sample:
                row[key] = sample[key]


def write_json(path, data, *, indent=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
        json.dump(data, out, allow_nan=False, indent=indent)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def resume(path, doc, queue):
    # Compare the freshly prepared plan, including host, affinity, tools and every binary.
    plan = hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()
    if not path or not path.exists():
        return dict(plan_sha256=plan, windows=[], executions=[])
    state = json.loads(path.read_text())
    if state["plan_sha256"] != plan:
        raise ValueError("checkpoint belongs to a different host, build or run configuration")
    last = 0
    for w in state["windows"]:
        if w["first_seq"] != last + 1 or w["last_seq"] < w["first_seq"]:
            raise ValueError("invalid checkpoint window sequence")
        last = w["last_seq"]
    if last != len(state["executions"]):
        raise ValueError("checkpoint windows do not cover all executions")
    for seq, entry in enumerate(state["executions"], 1):
        while queue:
            rnd, task, sid, _, _ = queue.popleft()
            row = task["results"][sid]
            if not row["status"]:
                break
        else:
            raise ValueError("too many checkpoint executions")
        if (entry["round"], entry["package"], entry["subject"]) != (rnd, task["package"], sid):
            raise ValueError(f"checkpoint execution {seq} out of order")
        record(row, entry["sample"], rnd, seq)
    return state


def schedule(jobs, rnd, rounds, order):
    """The job order of a round. 'alternating' is upstream's: the list forward in odd rounds and
    reversed in even ones, warmups continuing backwards from round one. 'rotated' starts each
    round at another job and wraps, the starts spread evenly over the list across the measured
    rounds."""
    if order == "alternating":
        return jobs if rnd % 2 else list(reversed(jobs))
    start = ((rnd - 1) % rounds) * len(jobs) // rounds if jobs else 0
    return jobs[start:] + jobs[:start]


def load_peer_baseline(path, args, current_host, current_subjects):
    """Load and verify a cached external-peer baseline for weekly Hirsel-only runs."""
    raw = path.read_bytes()
    baseline = json.loads(raw)
    if baseline.get("schema") != PEER_BASELINE_SCHEMA:
        raise ValueError(f"{path}: expected schema {PEER_BASELINE_SCHEMA}")
    if baseline.get("upstream") != PIN:
        raise ValueError(f"{path}: upstream pin differs")
    if baseline.get("timing_boundary") != TIMING_BOUNDARY:
        raise ValueError(f"{path}: timing boundary differs")
    if baseline.get("profile") != args.profile:
        raise ValueError(f"{path}: profile {baseline.get('profile')!r} differs from {args.profile!r}")
    want_rounds = dict(warmup=args.warmup, measured=args.rounds, order=args.order,
                       stopping_rule="fixed")
    got_rounds = {k: (baseline.get("rounds") or {}).get(k) for k in want_rounds}
    if got_rounds != want_rounds:
        raise ValueError(f"{path}: rounds {got_rounds} differ from {want_rounds}")
    bhost = baseline.get("host") or {}
    for key in HOST_IDENTITY_KEYS:
        if bhost.get(key) != current_host.get(key):
            raise ValueError(f"{path}: host.{key} differs ({bhost.get(key)!r} != {current_host.get(key)!r})")
    by_id = {s["id"]: s for s in baseline.get("subjects") or []}
    if not by_id or len(by_id) != len(baseline["subjects"]) or any(sid not in EXTERNAL for sid in by_id):
        raise ValueError(f"{path}: peer baseline must contain external peers only")
    current_by_id = {s["id"]: s for s in current_subjects}
    for sid, cached in by_id.items():
        if sid not in current_by_id:
            raise ValueError(f"{path}: cannot verify omitted peer {sid}")
        cur = current_by_id[sid]
        if cached.get("available") is True:
            for key in ("available", "version", "binary_sha256", "runtime_sha256", "commit",
                        "flags", "flags_by_group", "flags_by_task", "runtime_options"):
                if cached.get(key) != cur.get(key):
                    raise ValueError(f"{path}: peer {sid} {key} drifted on host "
                                     f"({cached.get(key)!r} != {cur.get(key)!r}); re-baseline peers")
    for task in baseline["tasks"]:
        if set(task["results"]) - by_id.keys():
            raise ValueError(f"{path}: baseline contains a non-peer result")
    return baseline, hashlib.sha256(raw).hexdigest()


def native_judge(doc, *args):
    sp.run(["make", "-f", "tools/Makefile", "build"], cwd=HERE.parent, check=True)
    return sp.run(["target/judge", *args], cwd=HERE.parent, input=json.dumps(doc, allow_nan=False),
                  text=True, capture_output=True)


def judge(doc):
    run = native_judge(doc, "speedtest")
    if run.returncode not in (0, 1) or not run.stdout:
        raise ValueError(f"native judge failed: {run.stderr}")
    report = json.loads(run.stdout)
    if (run.returncode == 0) != report["green"]:
        raise ValueError("judge exit status disagrees with verdict")
    return report


def save_peer_baseline(path, doc, results_sha256=None):
    """Extract verified external peers from a complete run into a reusable peer baseline."""
    if path.resolve() == ARCHIVE.resolve():
        raise ValueError("the historical results archive is read-only")
    if doc.get("timing_boundary") != TIMING_BOUNDARY:
        raise ValueError("archive without process_launch timing cannot seed a baseline")
    if doc["profile"] != "full" or not complete_tasks(doc):
        raise ValueError("peer baseline requires a complete full-profile run")
    verdict = judge(doc)
    if not verdict["green"] or verdict["summary"]["warnings"]:
        raise ValueError("only verified anomaly-free results can seed a peer baseline")
    ext_subjects = [s for s in doc["subjects"] if s["id"] in EXTERNAL]
    if not ext_subjects:
        raise ValueError("no external peers present to save")
    ext_tasks = []
    for task in doc["tasks"]:
        ext_results = {sid: row for sid, row in task["results"].items() if sid in EXTERNAL}
        ext_tasks.append({**{k: v for k, v in task.items() if k != "results"},
                          "results": ext_results})
    baseline = {
        "schema": PEER_BASELINE_SCHEMA,
        "upstream": doc["upstream"],
        "profile": doc["profile"],
        "timing_boundary": doc["timing_boundary"],
        "harness": doc["harness"],
        "host": doc["host"],
        "rounds": doc["rounds"],
        "measured_at": doc["measured_at"],
        "competition": verdict["summary"]["trend"]["competition"],
        "windows": doc.get("windows", []),
        "subjects": ext_subjects,
        "tasks": ext_tasks,
    }
    if results_sha256:
        baseline["source_results_sha256"] = results_sha256
    write_json(path, baseline, indent=2)
    return baseline


def compiler_controls(args, doc, compilers, work):
    """Same primes request, fresh compiler cache per cycle, then unchanged and +1 edit."""
    task = next(t for t in doc["tasks"] if t["package"] == "benchlang/primes")
    flags = {s["id"]: s["flags"] for s in doc["subjects"]}
    cpus = doc["host"]["pinned_cpus"][BENCH]
    controls = dict(package=task["package"], cpus=cpus, samples=[])
    # Pin the executables from the timed queue for subsequent unscored A/A counters.
    dest = args.compiler_controls
    dest.mkdir(parents=True, exist_ok=False)
    for sid in TRIO:
        shutil.copy2(work / f"{BENCH}-primes-{sid}", dest / sid)
    package = hirsel_package(task, work)
    sources = {DIRECT: (package / "main.hirsel", "let checksum = bench_primes(limit)"),
               "rust": (work / "primes.rs", "bench_primes(PRIMES_LIMIT)"),
               CLANG: (work / "primes.c", "bench_primes(PRIMES_LIMIT)")}
    original = {sid: src.read_text() for sid, (src, _) in sources.items()}
    for sid, (_, marker) in sources.items():
        if original[sid].count(marker) != 1:
            raise ValueError(f"{sid}: missing unique primes edit site")
    controls["load1_before"] = os.getloadavg()[0]
    for rnd in range(1, args.rounds + 1):
        for sid in schedule(TRIO, rnd, args.rounds, "alternating"):
            folder = work / f"control-{rnd}-{sid}"
            folder.mkdir()
            (folder / "cache").mkdir()
            (folder / "rustc-incr").mkdir()
            src, marker = sources[sid]
            exe = folder / "primes"
            if sid == DIRECT:
                request = ["build", package.relative_to(work), *flags[sid], *grants(task, package)]
            elif sid == "rust":
                request = [*RUST_CONTROL_BENCH, "-C", f"incremental={folder / 'rustc-incr'}", src.name]
            else:
                request = [*CLANG_BENCH, src.name]
            cmd = ["taskset", "-c", str(cpus[0]), compilers[sid], *request, "-o", exe.relative_to(work)]
            env = dict(os.environ, HIRSEL_CACHE_DIR=str(folder / "cache"), HIRSEL_NO_RESIDENT="1")
            src.write_text(original[sid])
            for step in ("cold", "noop", "edit"):
                if step == "edit":
                    src.write_text(original[sid].replace(marker, marker + " + 1"))
                t0 = time.monotonic_ns()
                # Popen.wait(timeout=...) polls with up to 50 ms of sleep on Linux.
                sp.run(["timeout", "-k", "5", str(args.timeout), *cmd],
                       cwd=work, env=env, check=True, stdout=sp.DEVNULL)
                ns = time.monotonic_ns() - t0
                stripped = folder / "stripped"
                sp.run(["strip", "--strip-all", "-o", stripped, exe], check=True, timeout=10)
                checksum = task["expected_checksum"] + int(step == "edit")
                expected = hashlib.sha256(f"primes {checksum}\n".encode()).hexdigest()
                check = dict(task, expected_checksum=checksum, expected_sha256=expected)
                sample = run_once(check, [stripped], Path(os.devnull), cpus, work, 15, sid)
                if sample.get("status"):
                    raise ValueError(f"{sid}/{step}: {sample['refusal_reason']}")
                controls["samples"].append(dict(subject=sid, round=rnd, step=step, ns=ns,
                                                source_sha256=digest(src), binary_sha256=digest(exe),
                                                stripped_bytes=stripped.stat().st_size,
                                                output_sha256=sample["output_sha256"]))
    return controls


def start_load(require_quiet):
    load = os.getloadavg()[0]
    if require_quiet and load >= LOAD_GATE:
        seconds = min(300, math.ceil(60 * math.log(load / 0.12)) + 10)
        print(f"post-build load {load:.2f}, measuring idle CPU over {seconds}s", file=sys.stderr, flush=True)
        sp.run(["vmstat", "-y", str(seconds), "1"], stdout=sys.stderr, check=True, timeout=seconds + 10)
        load = os.getloadavg()[0]
        if load >= LOAD_GATE:
            raise RuntimeError(f"host still busy before timing: load1={load:.3f}")
    return load


def execute(args, doc, compilers, work, peer_baseline=None, peer_baseline_sha256=None):
    upstream_error = snapshot(args.upstream, work)
    if args.reuse_prepared and upstream_error:
        raise RuntimeError(upstream_error)
    if hirsels := sorted({compilers[s] for s in compilers if s == DIRECT and compilers[s]}):
        prepare_native(work, hirsels, args.package_store)
    cached_ids = frozenset(s["id"] for s in peer_baseline["subjects"]) if peer_baseline else frozenset()
    cached_tasks = ({(t["group"], t["id"]): t["results"] for t in peer_baseline["tasks"]}
                    if peer_baseline else {})
    trio = set(args.subjects) == set(TRIO)
    jobs = []
    for task in doc["tasks"]:
        print("preparing", task["package"],
              file=sys.stderr, flush=True)
        programs = {}
        rows = task["results"] = {}
        for desc in doc["subjects"]:
            sid = desc["id"]
            if task["group"] not in groups_of(sid, trio):
                continue
            if sid in cached_ids:
                continue
            if not desc["available"]:
                rows[sid] = result("missing_toolchain", desc["missing_reason"])
                continue
            try:
                # Never infer the backend of an old executable from its filename.
                if args.reuse_prepared and sid not in (DIRECT, CLANG) and task["group"] == GAME:
                    doc["reused_prepared"] = True
                    artifact = prepared_binary(task, desc, args.reuse_prepared, work)
                    if task["id"] == "knucleotide" and sid == "java":
                        fastutil(args.reuse_prepared / "jars", None)
                    program = launch(task, sid, artifact, compilers[sid], args.reuse_prepared)
                else:
                    artifact = build(task, desc, compilers[sid], work, upstream_error, args)
                    program = launch(task, sid, artifact, compilers[sid], work)
                size, sha = artifact_facts(artifact)
                shared, runtime = shared_runtime(program, sid)
                rows[sid] = dict(result(), binary_bytes=size, binary_sha256=sha,
                                 shared_runtime_bytes=shared, shared_runtime=runtime)
                if sid == DIRECT:
                    rows[sid].update(build_identity(artifact))
                if args.compiler_controls and sid == DIRECT:
                    stripped = work / "stripped-direct"
                    compile_step(["strip", "--strip-all", "-o", stripped, artifact], work)
                    rows[sid]["stripped_bytes"] = stripped.stat().st_size
                if task["validation_mode"] == "pbm":
                    small = task["small_check"]
                    check = dict(validation_mode="sha256", input_spec=small,
                                 expected_sha256=small["expected_sha256"])
                    sample = run_once(check, program, Path(os.devnull),
                                      sorted(os.sched_getaffinity(0))[:4], work, args.timeout)
                    if sample.get("status"):
                        rows[sid] = sample
                        continue
                    rows[sid]["small_output_sha256"] = sample["output_sha256"]
                programs[sid] = program
            except (OSError, sp.SubprocessError, RuntimeError, ValueError) as exc:
                rows[sid] = error_row(exc)
                print(sid, rows[sid]["refusal_reason"], file=sys.stderr, flush=True)
        if programs:
            try:
                stdin = prepare_input(task, work, upstream_error, args.reuse_prepared)
            except (OSError, sp.SubprocessError, RuntimeError, ValueError) as exc:
                print(task["package"], str(exc), file=sys.stderr, flush=True)
                for sid in programs:
                    rows[sid] = error_row(exc)
                continue
            jobs.extend((task, sid, program, stdin) for sid, program in programs.items())
    queue = deque((rnd, *job) for rnd in range(1 - args.warmup, args.rounds + 1)
                  for job in schedule(jobs, rnd, args.rounds, args.order))
    machine = doc["host"] = host()
    doc["timeout_seconds"] = args.timeout
    expected = sum(task["group"] in groups_of(s["id"], trio) for task in doc["tasks"]
                   for s in doc["subjects"] if s["id"] not in cached_ids)
    if args.reuse_prepared and len(jobs) != expected:
        raise RuntimeError("incomplete prepared suite or failed small check")
    # Every arm of a full comparison is built before the first timed process.
    if args.profile == "full" and any(row["status"] for task in doc["tasks"]
                                      for sid, row in task["results"].items()
                                      if (sid == "rust" and sid not in cached_ids)
                                      or (trio and sid == CLANG) or sid.startswith("hirsel-")):
        raise RuntimeError("required builds or input preparation failed")
    print("prepared", len(jobs), "programs", file=sys.stderr, flush=True)
    state = resume(args.checkpoint, doc, queue)
    windows = doc["windows"] = state["windows"]
    seq = len(state["executions"])
    if windows:
        machine["load1_before"] = windows[0]["load1_before"]
        print("resuming after", seq, "executions", file=sys.stderr, flush=True)
    if queue:
        load = start_load(args.quiet_start)
        machine.setdefault("load1_before", load)
        windows.append(dict(first_seq=seq + 1, load1_before=load,
                            started_at=datetime.datetime.now(datetime.timezone.utc).isoformat()))
        while queue:
            rnd, task, sid, program, stdin = queue.popleft()
            row = task["results"][sid]
            if row["status"]:
                continue
            cpus = machine["pinned_cpus"][task["group"]]
            seq += 1
            try:
                sample = run_once(task, program, stdin, cpus, work, args.timeout, sid)
            except (OSError, ValueError) as exc:
                sample = result("runtime_error", str(exc))
            record(row, sample, rnd, seq)
            windows[-1]["last_seq"] = seq
            if args.checkpoint:
                state["executions"].append(dict(round=rnd, package=task["package"],
                                                subject=sid, sample=sample))
                write_json(args.checkpoint, state)
            print(seq, rnd, task["package"], sid, sample.get("status", sample.get("ms")),
                  file=sys.stderr, flush=True)
    if args.compiler_controls:
        try:
            doc["compiler_controls"] = compiler_controls(args, doc, compilers, work)
        except (OSError, sp.SubprocessError, RuntimeError, ValueError) as exc:
            doc["refusals"].append(f"compiler controls failed: {exc}")
    if peer_baseline:
        cached_subjects = {s["id"]: s for s in peer_baseline["subjects"]}
        doc["subjects"] = [cached_subjects.get(s["id"], s) for s in doc["subjects"]]
        for sid, s in cached_subjects.items():
            if not any(x["id"] == sid for x in doc["subjects"]):
                doc["subjects"].append(s)
        for task in doc["tasks"]:
            crows = cached_tasks.get((task["group"], task["id"])) or {}
            for sid, crow in crows.items():
                if task["group"] in groups_of(sid):
                    task["results"][sid] = crow
        doc["peer_baseline"] = {
            "schema": PEER_BASELINE_SCHEMA,
            "path": str(args.peer_baseline.resolve()),
            "sha256": peer_baseline_sha256,
            "measured_at": peer_baseline["measured_at"],
            "competition": peer_baseline["competition"],
            "host": peer_baseline["host"],
            "subjects": [s["id"] for s in peer_baseline["subjects"]],
        }
    for task in doc["tasks"]:
        finish(task)
        for row in task["results"].values():
            for key in ("median_ms", "min_ms", "max_ms", "binary_sha256", "output_sha256"):
                if row.get(key) is None:
                    row.pop(key, None)


def live_direct(subjects):
    native = [s for s in subjects if s["id"].startswith("hirsel-")]
    if len(native) != 1 or native[0]["id"] != DIRECT or native[0].get("backend") != "direct":
        return False
    flags = native[0].get("flags", [])
    if not isinstance(flags, list) or flags[:len(DIRECT_FLAGS)] != DIRECT_FLAGS:
        return False
    rest = flags[len(DIRECT_FLAGS):]
    return not rest or (len(rest) == 2 and rest[0] == "--package-store"
                        and isinstance(rest[1], str) and bool(rest[1]))


def complete_tasks(doc):
    expected = {(t["group"], t["id"]) for t in catalog_tasks("full")}
    actual = [(t["group"], t["id"]) for t in doc["tasks"]]
    return (doc["selection"]["kind"] == "complete" and len(actual) == len(expected) == 17
            and set(actual) == expected)


def comparison(doc):
    """Descriptive ratios for the fresh trio only. Never a competition verdict."""
    report = {}
    for peer in ("rust", CLANG):
        ratios = {(t["group"], t["id"]): t["results"][DIRECT]["median_ms"]
                  / t["results"][peer]["median_ms"] for t in doc["tasks"]}
        report[peer] = {
            GAME: statistics.geometric_mean(v for (g, _), v in ratios.items() if g == GAME),
            BENCH: statistics.geometric_mean(v for (g, _), v in ratios.items() if g == BENCH),
            "without_fib_diagnostic": statistics.geometric_mean(
                v for (g, name), v in ratios.items() if g == BENCH and name != "fib")}
    if "compiler_controls" in doc:
        report["stripped_direct_bytes"] = sum(t["results"][DIRECT]["stripped_bytes"]
                                               for t in doc["tasks"])
        samples = doc["compiler_controls"]["samples"]
        report["primes_build_ns"] = {
            sid: {step: statistics.median(s["ns"] for s in samples
                                          if s["subject"] == sid and s["step"] == step)
                  for step in ("cold", "noop", "edit")} for sid in TRIO}
    return report


def qualify(doc):
    refusals = doc["refusals"]
    doc.pop("comparison", None)
    if doc.get("timing_boundary") != TIMING_BOUNDARY:
        refusals.append("missing or incompatible timing_boundary")
    load1_before = (doc.get("host") or {}).get("load1_before")
    if not isinstance(load1_before, (int, float)) or isinstance(load1_before, bool) or load1_before < 0 or load1_before >= LOAD_GATE:
        refusals.append(f"host load1_before {load1_before} >= {LOAD_GATE}")
    if doc["profile"] != "full":
        refusals.append("oracle profile is for correctness only")
    if not complete_tasks(doc):
        refusals.append("targeted partial selection: it never replaces a complete run")
    ids = {s["id"] for s in doc["subjects"]}
    if not live_direct(doc["subjects"]):
        refusals.append("missing or relabelled Direct build")
    if doc.get("peer_baseline") is not None:
        refusals.append("cached peers cannot qualify a live comparison")
    trio = ids == set(TRIO)
    omitted = [f"required external entry {sid} omitted" for sid in EXTERNAL if sid not in ids]
    refusals.extend(omitted)
    required = TRIO if trio else (DIRECT, "rust")
    for task in doc["tasks"]:
        for sid in required:
            if sid not in task["results"]:
                refusals.append(f"{task['group']}/{task['id']} missing {sid} result")
        for sid, row in task["results"].items():
            if trio and row["status"] == "pass":
                expected = task.get("expected_sha256") or task["reference_sha256"]
                if row["output_sha256"] != expected or any(
                        s["output_sha256"] != expected for s in row["samples"]):
                    refusals.append(f"{task['group']}/{task['id']} {sid} non-exact output")
            if sid not in ids:
                refusals.append(f"{task['group']}/{task['id']} undeclared {sid} result")
            if row["status"] != "pass" or not row["output_verified"]:
                refusals.append(f"{task['group']}/{task['id']} {sid} {row['status']}: "
                                f"{row['refusal_reason']}")
            for s in row.get("samples", []):
                if "load1" in s and (not isinstance(s["load1"], (int, float)) or s["load1"] < 0 or s["load1"] >= LOAD_GATE):
                    refusals.append(f"{task['group']}/{task['id']} {sid} round {s.get('round')} load1 {s['load1']} >= {LOAD_GATE}")
    if trio and refusals == omitted:
        if doc["rounds"]["measured"] >= 3 and doc["rounds"]["order"] == "alternating":
            doc["comparison"] = comparison(doc)
    if not refusals:
        # Apply the reporting owner's independent host, provenance, sample and oracle checks.
        try:
            report = judge(doc)
            refusals.extend(r["reason"] for r in report["refusals"])
            refusals.extend(report["summary"]["warnings"])
            if not report["green"] and not refusals:
                refusals.append("reporting validator refused the run")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            refusals.append(f"reporting validator failed: {exc}")
    doc["qualified"] = not refusals


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tasks", help="comma-separated task ids or group/id pairs")
    p.add_argument("--group", choices=[GAME, BENCH, "all"], default="all")
    p.add_argument("--subjects", default=",".join(SUBJECTS))
    p.add_argument("--profile", choices=["oracle", "full"], default="oracle")
    p.add_argument("--rounds", type=int, help="measured rounds, fixed in advance (full: 8)")
    p.add_argument("--warmup", type=int, help="warm-up rounds (full: 1)")
    p.add_argument("--order", choices=ORDERS, default="alternating",
                   help="round order: upstream's forward/reversed, or rotated starts")
    p.add_argument("--timeout", type=int, default=300, help="seconds per execution")
    p.add_argument("--quiet-start", action="store_true",
                   help="measure Linux CPU utilization after preparation and refuse a busy timing window")
    p.add_argument("--hirsel", default="hirsel")
    p.add_argument("--package-store", type=Path, help="Hirsel package store for published dependencies")
    p.add_argument("--upstream", type=Path, default=Path("/tmp/ref-vx-speedtest"))
    p.add_argument("--reuse-prepared", type=Path, metavar="DIR",
                   help="reuse trusted Game inputs and peers except Direct and Clang, never timings")
    p.add_argument("--compiler-controls", type=Path, metavar="DIR",
                   help="measure primes cold/noop/edit and save three A/A executables in a new directory")
    p.add_argument("--checkpoint", type=Path, help="save or resume after each execution")
    p.add_argument("--opam-lib", type=Path, default=os.getenv("OPAM_SWITCH_PREFIX") and
                   Path(os.environ["OPAM_SWITCH_PREFIX"]) / "lib",
                   help="opam lib directory with zarith.1.14 and re.1.13.2 for OCaml")
    p.add_argument("--fastutil-jar", type=Path,
                   help="local fastutil-8.3.1.jar instead of fetching it from Maven")
    p.add_argument("--save-peer-baseline", type=Path,
                   help="save external peer baselines from a complete full run for weekly Hirsel-only reuse")
    p.add_argument("--peer-baseline", type=Path,
                   help="reuse cached external peer baselines and time only Hirsel backends")
    p.add_argument("--out", type=Path, help="JSON file, or - for stdout")
    args = p.parse_args()
    if args.save_peer_baseline and args.peer_baseline:
        p.error("--save-peer-baseline and --peer-baseline cannot be combined")
    if args.save_peer_baseline and args.profile != "full":
        p.error("--save-peer-baseline needs --profile full")
    if args.peer_baseline and args.profile != "full":
        p.error("--peer-baseline needs --profile full")
    args.subjects = [s.strip() for s in args.subjects.split(",")]
    if set(args.subjects) - set(SUBJECTS) or len(set(args.subjects)) != len(args.subjects):
        p.error(f"choose distinct subjects from {', '.join(SUBJECTS)}")
    if args.rounds is None:
        args.rounds = 8 if args.profile == "full" else 1
    if args.warmup is None:
        args.warmup = 1 if args.profile == "full" else 0
    if args.rounds < 1 or args.warmup < 0 or args.timeout < 1:
        p.error("rounds and timeout must be positive, warmup nonnegative")
    partial = args.tasks is not None or args.group != "all"
    if args.compiler_controls and (args.profile != "full" or partial
                                   or set(args.subjects) != set(TRIO) or args.rounds < 3
                                   or args.compiler_controls.exists()):
        p.error("--compiler-controls needs a new directory and a full three-subject comparison")
    subset = partial or set(args.subjects) != set(SUBJECTS) or args.peer_baseline is not None
    if args.out is None:
        args.out = HERE / ("oracle-results.json" if args.profile != "full"
                           else "partial-results.json" if subset else "results/live/results.json")
    paths = (args.out, args.checkpoint, args.save_peer_baseline, args.peer_baseline)
    if any(p and p.resolve() == ARCHIVE.resolve() for p in paths):
        p.error("results.json is an archive without a timing boundary")
    current = (HERE / "results/live/results.json").resolve()
    if (subset or args.profile != "full") and args.out.resolve() == current:
        p.error("only the full live competition can replace results.json")
    args.selection = dict(kind="partial" if partial else "complete", group=args.group,
                          tasks=None if args.tasks is None else sorted(
                              s.strip() for s in args.tasks.split(",")))
    if set(args.subjects) == set(TRIO) and (args.peer_baseline or args.order != "alternating"):
        p.error("the live Direct/Rust/Clang comparison requires alternating, uncached peers")
    if args.reuse_prepared:
        args.reuse_prepared = args.reuse_prepared.resolve(strict=True)
    if args.checkpoint and args.checkpoint.resolve() == args.out.resolve():
        p.error("checkpoint and output must use different paths")
    if args.save_peer_baseline and partial:
        p.error("--save-peer-baseline requires a complete selection (not --tasks or --group)")
    try:
        catalog = catalog_tasks(args.profile)
    except ValueError as exc:
        p.error(str(exc))
    chosen = set() if args.tasks is None else {s.strip() for s in args.tasks.split(",")}
    matched, tasks = set(), []
    for task in catalog:
        if args.group not in ("all", task["group"]):
            continue
        aliases = {task["id"], task["package"].split("/")[-1], f"{task['group']}/{task['id']}"}
        if chosen and not chosen.intersection(aliases):
            continue
        matched.update(chosen.intersection(aliases))
        tasks.append(task)
    if chosen != matched or not tasks:
        p.error(f"no matching task in group for {sorted(chosen - matched)}")
    return args, tasks


def main():
    args, tasks = options()
    provenance = harness()
    if args.profile == "full" and args.selection["kind"] == "complete":
        if not provenance["commit"] or provenance["dirty"]:
            sys.exit("a complete run needs a clean Git checkout of hirsel-benchmarks, not an exported copy")
        if len(os.sched_getaffinity(0)) < 4:
            sys.exit("a complete run needs four CPUs")
    subjects, compilers = [], {}
    for sid in args.subjects:
        desc, compilers[sid] = subject(sid, args.hirsel, args.package_store)
        if sid == CLANG and set(args.subjects) == set(TRIO):
            desc["flags_by_group"] = {GAME: C_FLAGS, BENCH: CLANG_BENCH}
        subjects.append({k: v for k, v in desc.items() if v is not None})
    peer_baseline = peer_baseline_sha256 = None
    if args.peer_baseline:
        peer_baseline, peer_baseline_sha256 = load_peer_baseline(
            args.peer_baseline, args, host(), subjects)
    doc = dict(schema="hirsel-speedtest/results/1", upstream=PIN, profile=args.profile, timing_boundary=TIMING_BOUNDARY,
               harness=provenance, subjects=subjects, tasks=tasks,
               selection=args.selection,
               rounds=dict(warmup=args.warmup, measured=args.rounds, order=args.order, seed=0,
                           stopping_rule="fixed"),
               qualified=False, refusals=[])
    with tempfile.TemporaryDirectory(prefix="speedtest-") as work:
        execute(args, doc, compilers, Path(work), peer_baseline, peer_baseline_sha256)
    doc["measured_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    qualify(doc)
    results_sha256 = None
    if str(args.out) == "-":
        text = json.dumps(doc, indent=2, allow_nan=False)
        results_sha256 = hashlib.sha256((text + "\n").encode()).hexdigest()
        print(text)
    else:
        write_json(args.out, doc, indent=2)
        results_sha256 = digest(args.out)
        print(f"{args.out}  qualified={doc['qualified']}  refusals={len(doc['refusals'])}")
        if "comparison" in doc:
            print("Live comparison only (fib includes reduced work from recursive sharing)")
            print(json.dumps(doc["comparison"], indent=2))
    if args.save_peer_baseline and doc["qualified"]:
        save_peer_baseline(args.save_peer_baseline, doc, results_sha256)
        print(f"peer baseline saved: {args.save_peer_baseline}", file=sys.stderr, flush=True)
    if args.profile == "full":
        return int(not doc["qualified"])
    return int(any(r["status"] != "pass" for task in tasks for r in task["results"].values()))


if __name__ == "__main__":
    sys.exit(main())
