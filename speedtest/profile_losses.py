#!/usr/bin/env python3
"""Profile the largest verified fastest-peer losses of a SpeedTest results file with Flight.

    python3 speedtest/profile_losses.py RESULTS --out-dir DIR [--limit 3] [--dry-run]
        --upstream CHECKOUT --hirsel KIT/bin/hirsel [--package-store STORE]

The results file is validated first by target/judge speedtest. A loss is a Benchmarks Game task
whose fastest-peer claim is classified "loss" (the whole 95% interval of H/P above the
equivalence band); inconclusive tasks, withheld claims and the direct Rust and Vx ratios never
qualify. The largest H/P go first. Each is profiled in its own process with
`hirsel prof run` on the same package, flags, grants, arguments and stdin as the timed run,
pinned to the same CPU count, and its output is checked against the same oracle. The profiles
and DIR/losses.json, which links each to its claim, stay apart from the results file: nothing
here is a timed sample. The Hirsel compiler must be the one the results file measured.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run  # noqa: E402


def losses(verdict, limit, *, allow_partial=False):
    """[(sid, task id, entry)] of the claimed losses, largest H/P first.

    With allow_partial=True, tasks lacking a full 8-peer claim solely because some external
    peers are unavailable (missing_toolchain) are evaluated with the same whole-round bootstrap
    over their verified peers."""
    flags = ["--allow-partial-peers"] if allow_partial else []
    result = run.native_judge(verdict, "losses", str(limit), *flags)
    result.check_returncode()
    return [tuple(row) for row in json.loads(result.stdout)]


def profile(doc, sid, task, args, work, out_dir, upstream_error):
    """Build nothing timed: one `hirsel prof run` of the measured program, output verified."""
    desc, compiler = run.subject(sid, args.hirsel, args.package_store)
    measured = next(s for s in doc["subjects"] if s["id"] == sid)
    if not desc["available"]:
        raise RuntimeError(desc["missing_reason"])
    if desc["binary_sha256"] != measured.get("binary_sha256"):
        raise RuntimeError(f"{args.hirsel} is not the compiler the results measured "
                           f"({desc['binary_sha256'][:12]} != {str(measured.get('binary_sha256'))[:12]})")
    package = run.hirsel_package(task, work)
    stdin = run.prepare_input(task, work, upstream_error)
    hprof = out_dir / f"{task['group']}-{task['id']}-{sid}.hprof"
    cpus = sorted(os.sched_getaffinity(0))[:len(doc["host"]["pinned_cpus"][task["group"]])]
    prof_flags = [f for f in desc["flags"] if f != "--no-debug-bundle"]
    cmd = [compiler, "prof", "run", package, *prof_flags, *run.grants(task, package),
           "--out", hprof, "--", *task["input_spec"]["args"]]
    run_cmd = ["taskset", "-c", ",".join(map(str, cpus)), *map(str, cmd)]
    if getattr(args, "sudo", False):
        sp.run(["sudo", "-n", "rm", "-f", str(hprof)], check=False)
        run_cmd = ["sudo", "-n", "env", "HIRSEL_NO_RESIDENT=1", *run_cmd]
    else:
        hprof.unlink(missing_ok=True)
    output = work / "stdout"
    with stdin.open("rb") as source, output.open("wb") as sink:
        sp.run(run_cmd, cwd=work,
               stdin=source, stdout=sink, stderr=sp.PIPE, check=True, timeout=args.timeout,
               env=dict(os.environ, HIRSEL_NO_RESIDENT="1"))
    if getattr(args, "sudo", False) and hprof.exists():
        sp.run(["sudo", "-n", "chown", f"{os.getuid()}:{os.getgid()}", str(hprof)], check=True)
        sp.run(["sudo", "-n", "chmod", "0644", str(hprof)], check=True)
    evidence = run.verify(task, output)
    return dict(profile=hprof.name, profile_sha256=run.digest(hprof), cpus=cpus,
                command=[str(c) for c in cmd], output_sha256=evidence["output_sha256"])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("results", type=Path)
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--limit", type=int, default=3, help="losses to profile, largest H/P first")
    p.add_argument("--dry-run", action="store_true", help="list the losses without profiling")
    p.add_argument("--upstream", type=Path, default=Path("/tmp/ref-vx-speedtest"))
    p.add_argument("--hirsel", default="hirsel")
    p.add_argument("--package-store", type=Path)
    p.add_argument("--timeout", type=int, default=900, help="seconds per profiled run")
    p.add_argument("--allow-partial-peers", action="store_true",
                   help="also profile verified losses when some peers are missing_toolchain")
    p.add_argument("--sudo", action="store_true",
                   help="run `hirsel prof run` under `sudo -n` (for hosts with perf_event_paranoid > 2)")
    args = p.parse_args()
    raw = args.results.read_bytes()
    doc = json.loads(raw)
    verdict = run.judge(doc)
    chosen = losses(verdict, args.limit, allow_partial=args.allow_partial_peers)
    report = {"schema": "hirsel-speedtest/loss-profiles/1",
              "results": {"path": str(args.results), "sha256": hashlib.sha256(raw).hexdigest(),
                          "measured_at": doc.get("measured_at"),
                          "competition": verdict["summary"]["trend"]["competition"]},
              "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "profiles": [], "refusals": []}
    for sid, tid, entry in chosen:
        report["profiles"].append({"backend": sid, "group": run.GAME, "task": tid,
                                   "peer": entry["peer"], "claim": bool(entry.get("claim")),
                                   "partial_peers": bool(entry.get("partial_peers")),
                                   "peers_verified": list(entry.get("peers_verified") or []),
                                   "hirsel_ms": entry["hirsel_ms"],
                                   "peer_ms": entry["peer_ms"], "ratio": entry["ratio"],
                                   "ci95": entry["ci95"]})
    if not args.dry_run and chosen:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        tasks = {(t["group"], t["id"]): t for t in run.catalog_tasks("full")}
        with tempfile.TemporaryDirectory(prefix="speedtest-prof-") as tmp:
            work = Path(tmp)
            upstream_error = run.snapshot(args.upstream, work)
            run.prepare_native(work, [args.hirsel], args.package_store)
            for item in report["profiles"]:
                try:
                    item.update(profile(doc, item["backend"], tasks[(run.GAME, item["task"])],
                                        args, work, args.out_dir.resolve(), upstream_error))
                except (OSError, sp.SubprocessError, RuntimeError, ValueError) as exc:
                    row = run.error_row(exc)
                    report["refusals"].append({"backend": item["backend"], "task": item["task"],
                                               "status": row["status"],
                                               "reason": row["refusal_reason"]})
    text = json.dumps(report, indent=2, allow_nan=False)
    if args.dry_run:
        print(text)
    else:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        run.write_json(args.out_dir / "losses.json", report, indent=2)
        print(f"{args.out_dir / 'losses.json'}  profiles="
              f"{sum('profile' in x for x in report['profiles'])}  refusals={len(report['refusals'])}")
    return int(bool(report["refusals"]))


if __name__ == "__main__":
    sys.exit(main())
