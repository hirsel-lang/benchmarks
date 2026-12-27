#!/usr/bin/env python3
"""What a compiler revision costs to run, apart from how good its output is, for workload.json.

generations.py prepare SEED CHECKOUT COMMIT
    stage COMMIT's compiler with the compiler SEED (first) and again with that result (second)
    into bin/, beside the corpus. workload.json pins the seed and the corpus
generations.py setup TOOLCHAIN SETUP SEED_SHA256 CORPUS_COMMIT
    refuse compilers of another commit or seed and any other corpus, then compile the corpus
    with both compilers, which must produce the same images
generations.py compile SETUP first|second
    compile the corpus once without reuse on CPU 2 and print one JSON line

SEED compiled the first compiler, so its time follows how much work the revision's passes do.
The revision compiled the second, so its time also follows the code those passes emit."""
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess as sp
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BIN = HERE / "bin"
CORPUS = BIN / "corpus"
GENERATIONS = ["first", "second"]
# A one-generation stage carries no Tasks shell, so matmul stays out.
MODULES = ["base64", "binarytrees", "brainfuck", "cache_simulation", "calculator", "clbg", "compress",
           "distance", "game_of_life", "graph", "hash", "json", "maze", "neural_net", "sieve",
           "sort", "template", "text_raytracer", "words"]


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pins():
    argv = json.loads((HERE / "workload.json").read_text())["setup"][0]
    return argv[-2], argv[-1]


def prepare(seed, checkout, commit):
    seed = Path(seed).resolve()
    seed_pin, corpus_pin = pins()
    if sha256(seed) != seed_pin:
        raise SystemExit(f"{seed} is {sha256(seed)}, not the seed workload.json pins")
    with tempfile.TemporaryDirectory(dir=HERE, prefix=".stage-") as work:
        root = Path(work) / "hirsel"
        sp.run(["git", "clone", "-q", "--shared", "--no-checkout", checkout, root], check=True)
        sp.run(["git", "-C", root, "checkout", "-q", "--detach", commit], check=True)
        head = sp.run(["git", "-C", root, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        sys.path.insert(0, str(root))
        sys.dont_write_bytecode = True
        from tools.compiler_cycle.cache import _stage_from_seed, stage_hirsel
        by = None
        for name in GENERATIONS:
            if by is None:
                # Takes the revision's dependency pins when they moved after the seed.
                _stage_from_seed(root / "target" / name, root=root, seed=seed)
            else:
                stage_hirsel(root / "target" / name, root=root, seed=by)
            by = root / "target" / name / "hirsel"
        if BIN.exists():
            sp.run(["chmod", "-R", "u+w", BIN], check=True)
            shutil.rmtree(BIN)
        BIN.mkdir()
        for name in GENERATIONS:
            shutil.copytree(root / "target" / name, BIN / name, symlinks=True)
        packed = sp.run(["git", "-C", HERE.parent, "archive", f"{corpus_pin}:langarena"], check=True,
                        capture_output=True).stdout
        CORPUS.mkdir()
        sp.run(["tar", "-x", "-C", CORPUS], input=packed, check=True)
    # An entry without Tasks refuses a package whose other modules spawn tasks.
    manifest = CORPUS / "hirsel.hdata"
    manifest.write_text("".join(line for line in manifest.read_text().splitlines(True)
                                if '"matmul"' not in line and '"waiting"' not in line))
    (BIN / "revision").write_text(head + "\n")
    (BIN / "seed").write_text(seed_pin + "\n")
    (BIN / "corpus-commit").write_text(corpus_pin + "\n")


def compile_corpus(compiler, package, out, cache):
    env = dict(os.environ, HIRSEL_CACHE_DIR=str(cache), HIRSEL_NO_RESIDENT="1", HIRSEL_MAX_JOBS="1")
    compiled = 0
    for name in MODULES:
        report = sp.run(["taskset", "-c", "2", compiler, "build", ".", "--release", "--frozen", "--offline",
                         "--json", "--entry", f"local/langarena@1/{name}/main", "--grant", "Stdout", "--grant",
                         "Args", "--dir", CORPUS / "rust", "-o", out / name],
                        cwd=package, env=env, check=True, stdout=sp.PIPE, text=True).stdout
        compiled += json.loads(report.strip().splitlines()[-1])["result"]["native"]["compiled"]
    return compiled


def recorded(name):
    path = BIN / name
    return path.read_text().strip() if path.exists() else "nothing"


def setup_all(toolchain, setup, seed, corpus):
    for name, want in [("revision", (Path(toolchain) / "revision").read_text().strip()), ("seed", seed),
                       ("corpus-commit", corpus)]:
        if recorded(name) != want:
            raise SystemExit(f"bin/{name} is {recorded(name)}, not {want}; run `generations.py prepare`")
    setup = Path(setup)
    shutil.copytree(CORPUS, setup / "corpus")
    for name in GENERATIONS:
        (setup / name).mkdir()
        compile_corpus(BIN / name / "hirsel", setup / "corpus", setup / name, setup / f"cache-{name}")
    different = [m for m in MODULES if sha256(setup / "first" / m) != sha256(setup / "second" / m)]
    if different:
        raise SystemExit(f"the two generations compile {', '.join(different)} differently")


def compile_once(setup, generation):
    out = Path("out").resolve()
    out.mkdir()
    shutil.copytree(Path(setup) / "corpus", "corpus")
    begin = time.monotonic_ns()
    compiled = compile_corpus(BIN / generation / "hirsel", "corpus", out, Path("cache").resolve())
    wall = time.monotonic_ns() - begin
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    same = all(sha256(out / m) == sha256(Path(setup) / "first" / m) for m in MODULES)
    print(json.dumps({"wall_ns": wall, "cpu_ns": round((used.ru_utime + used.ru_stime) * 1e9),
                      "peak_bytes": used.ru_maxrss * 1024, "output_bytes": sum((out / m).stat().st_size for m in MODULES),
                      "compiled": compiled, "ok": same and compiled > 0}))


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    {"prepare": prepare, "setup": setup_all, "compile": compile_once}[command](*rest)
