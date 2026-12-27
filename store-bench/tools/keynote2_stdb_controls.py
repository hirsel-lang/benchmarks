#!/usr/bin/env python3
"""Live admission controls for the SpacetimeDB Rust peer, through each launcher's engine.

  keynote2_stdb_controls.py native --stdb-bin DIR --out DIR   (keynote2_split.NativeSpacetime)
  keynote2_stdb_controls.py image --out DIR                   (keynote2_run.Engine over the image)

One accepted case (attest, seed, a short untimed transfer run, account oracle, SIGKILL and
reopen without seeding) and one case per refusal: stale bindings, JavaScript module, wrong
program, missing evidence, in-memory server, early reply. Untimed; never in a drain window.
Writes OUT/controls.json and exits non-zero unless every case ends as expected.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import keynote2_run as k2
import keynote2_split as split
import keynote2_stdb as stdb


def make(kind, args, name, **over):
    work = args.out / name
    work.mkdir(parents=True)
    run_args = SimpleNamespace(cpus=args.cpus, memory_max="2G", strict_limits=False,
                               k2_client_cpus=args.k2_client_cpus, k2_cell_timeout=600,
                               stdb_bin=args.stdb_bin, **over)
    if kind == "native":
        return split.NativeSpacetime("spacetimedb", run_args, work, work)
    return k2.Engine("spacetimedb", run_args, work, work)


def refused(fn):
    try:
        fn()
    except stdb.Refused as e:
        return {"outcome": "refused", "reason": str(e)[:400]}
    return {"outcome": "accepted"}


def accepted_case(kind, args, pin):
    engine = make(kind, args, "accepted")
    try:
        engine.start()
        k2.seed(engine, engine.args)
        seed_transport = stdb.admit_transport(stdb.ws_audits([engine.logs / "client-seed.log"]))
        result = {"provenance": {k: engine.provenance[k] for k in ("artifact", "program_hash", "bindings")},
                  "attestation": engine.attestation, "seed_transport": seed_transport}
        env = {**k2.window_env(3, 1, 0, 32, "off"), "SB_ACCOUNT_ORACLE": "1"}
        out = engine.work / "run.json"
        k2.client(engine, "run", env, out, engine.args, 600, "run")
        data = json.loads(out.read_text())
        totals = data["verify"]["totals"]
        if k2.oracle(totals) or not int(totals["changed"]) or data["result"]["failed"]:
            raise RuntimeError(f"transfer run: {data['verify']} {data['result']['failed']}")
        result["run_transport"] = stdb.admit_transport(stdb.ws_audits([engine.logs / "client-run.log"]))
        result["transfers"] = data["result"]["completed_total"]
        result["reopen"] = k2.reopen_readback(engine, engine.args, totals)
        facts = stdb.server_facts("http://127.0.0.1:3300")
        return {"outcome": "accepted", **result}, facts
    finally:
        engine.stop()


def wrong_program(kind, args):
    """The right module is published, then replaced in place by other bytes with the same schema."""
    engine = make(kind, args, "wrong-program")
    try:
        engine.start()
        raw = stdb.STDB / "module.raw.wasm"
        if kind == "native":
            subprocess.run([args.stdb_bin / "spacetimedb-cli", "publish", "--server", "http://127.0.0.1:3300",
                            "--bin-path", raw, "-y", stdb.DATABASE], env={"HOME": str(engine.work), "PATH": "/usr/bin:/bin"},
                           check=True, capture_output=True, timeout=60)
            argv = Path(f"/proc/{engine.durable.proc.pid}/cmdline").read_bytes().decode().split("\0")
        else:
            home = engine.work / "stdb-home"
            subprocess.run(["docker", "run", "--rm", "--user", f"{k2.os.getuid()}:{k2.os.getgid()}",
                            "-e", "HOME=/home/stdb", "-v", f"{home}:/home/stdb", "-v", f"{stdb.STDB}:/module:ro",
                            "--network", "host", "--entrypoint", "spacetime", k2.IMAGES["spacetimedb"], "publish",
                            "--server", "http://127.0.0.1:3300", "--bin-path", "/module/module.raw.wasm",
                            "-y", stdb.DATABASE], check=True, capture_output=True, timeout=120)
            argv = json.loads(k2.base.sh(["docker", "inspect", "-f", "{{json .Args}}", engine.durable.name]).stdout)
        facts = stdb.server_facts("http://127.0.0.1:3300")
        return refused(lambda: stdb.admit_server(facts, argv, engine.work / "stdb", engine.provenance))
    finally:
        engine.stop()


def in_memory_server(args, pin):
    """A native server really running in memory, judged without its argv: no commitlog."""
    work = args.out / "in-memory-live"
    work.mkdir()
    env = {**k2.os.environ, "HOME": str(work)}
    data = work / "stdb"
    keys = []
    for name in ("jwt-private.pem", "jwt-public.pem"):
        keys.append(work / name)
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-out", keys[0]], check=True, timeout=15)
    subprocess.run(["openssl", "pkey", "-in", keys[0], "-pubout", "-out", keys[1]], check=True, timeout=15)
    proc = k2.Proc("stdb", [args.stdb_bin / "spacetimedb-standalone", "start", "--listen-addr", "127.0.0.1:3300",
                            "--data-dir", data, "--in-memory", "--non-interactive",
                            "--jwt-priv-key-path", keys[0], "--jwt-pub-key-path", keys[1]],
                   env, args.cpus, "2G", work)
    try:
        k2.wait_tcp(3300, alive=proc.alive)
        subprocess.run([args.stdb_bin / "spacetimedb-cli", "publish", "--server", "http://127.0.0.1:3300",
                        "--bin-path", stdb.ARTIFACT, "-y", stdb.DATABASE], env=env, check=True,
                       capture_output=True, timeout=60)
        record = stdb.admit_inputs(pin)
        facts = stdb.wait_facts("http://127.0.0.1:3300", proc.alive)
        return refused(lambda: stdb.admit_server(facts, ["spacetimedb-standalone", "start"], data, record))
    finally:
        proc.stop()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("launcher", choices=("native", "image"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--stdb-bin", type=lambda p: Path(p).resolve())
    ap.add_argument("--cpus", default="0-3")
    ap.add_argument("--k2-client-cpus", default="4-7")
    args = ap.parse_args()
    if (args.launcher == "native") != bool(args.stdb_bin):
        ap.error("the native launcher needs --stdb-bin, the image launcher none")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    manifest = json.loads(k2.base.MANIFEST.read_text())
    pin = manifest["peers"]["keynote2"]["rust_module"]
    k2.IMAGES.update({k: v["ref"] for k, v in manifest["peers"]["keynote2"]["images"].items()})
    cases = {}

    def record(name, expected, fn):
        try:
            got = fn()
        except Exception as e:  # an unexpected failure is a failed control, never a refusal
            got = {"outcome": "error", "reason": f"{type(e).__name__}: {e}"[:400]}
        cases[name] = dict(got, expected=expected, ok=got["outcome"] == expected)
        print(f"{name}: {got['outcome']} (expected {expected}) {got.get('reason', '')}", flush=True)

    facts = {}

    def accepted():
        got, live = accepted_case(args.launcher, args, pin)
        facts.update(live)
        return got

    record("accepted", "accepted", accepted)
    with tempfile.TemporaryDirectory() as tmp:
        stale = Path(tmp) / "module_bindings"
        shutil.copytree(stdb.BINDINGS, stale)
        index = stale / "index.ts"
        index.write_text(index.read_text().replace("2.16.3", "2.0.3"))
        record("stale-bindings", "refused", lambda: refused(lambda: stdb.admit_inputs(pin, bindings=stale)))
        record("missing-provenance", "refused",
               lambda: refused(lambda: stdb.admit_inputs(pin, provenance=Path(tmp) / "module.json")))
    if facts:
        record_ = stdb.admit_inputs(pin)
        data = args.out / "accepted" / "stdb"
        js = dict(facts, database=dict(facts["database"], host_type={"Js": []}),
                  st_module=[[1, facts["st_module"][0][1]]])
        record("javascript-module", "refused", lambda: refused(lambda: stdb.admit_server(js, [], data, record_)))
        bare = {k: v for k, v in facts.items() if k != "st_module"}
        record("missing-server-evidence", "refused",
               lambda: refused(lambda: stdb.admit_server(bare, [], data, record_)))
    record("wrong-program", "refused", lambda: wrong_program(args.launcher, args))
    record("in-memory-flag", "refused",
           lambda: refused(lambda: make(args.launcher, args, "in-memory-flag", stdb_flags=["--in-memory"]).start()))
    if args.launcher == "native":
        record("in-memory-server", "refused", lambda: in_memory_server(args, pin))

    def early_reply():
        engine = make(args.launcher, args, "early-reply", stdb_confirmed="0")
        try:
            engine.start()
            k2.seed(engine, engine.args)
            return refused(lambda: stdb.admit_transport(stdb.ws_audits([engine.logs / "client-seed.log"])))
        finally:
            engine.stop()

    record("early-reply", "refused", early_reply)
    (args.out / "controls.json").write_text(json.dumps({"launcher": args.launcher, "cases": cases}, indent=2) + "\n")
    return 0 if all(c["ok"] for c in cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
