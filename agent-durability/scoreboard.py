"""Generate the pinned parity scoreboard and report Lash I/O diagnostics."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from matrix import COMPACT_EVERY, LASH_STRICT, PINS, RESUME_MODES, cells, key, smoke_cells

RESUME_NAMES = {
    "resume": "Original cold resume",
    "resume-fresh": "Fresh cold resume",
    "resume-aged": "Aged cold resume",
}


def read_results(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def check_parity(rows):
    for row in rows:
        if row.get("dnf") or row["mode"] != "run":
            continue
        n, c = row["turns"], row["compactions"]
        if (row["tool_calls"], row["model_requests"], row["overflows"]) != (n, 2 * n + c, 0):
            raise SystemExit(f"provider parity failed at {key(row)}")
        if row["workload"] == "compact" and c < (n - 1) // row.get("compact_every", COMPACT_EVERY):
            raise SystemExit(f"missing scheduled compaction at {key(row)}")
        if row["backend"] == "memory" and any(row[k] for k in ("write_bytes", "log_write_bytes", "disk_bytes_after_close")):
            raise SystemExit(f"memory arm wrote persistent data at {key(row)}")


def table(headings, rows):
    return ["| " + " | ".join(headings) + " |",
            "| " + " | ".join("---" for _ in headings) + " |",
            *["| " + " | ".join(map(str, row)) + " |" for row in rows]]


def diagnostics(rows, title):
    lines = ["", f"## {title}", ""]
    runs = [r for r in rows if r["mode"] in ("run", "completions") and "completed_write_bytes" in r]
    reopens = [r for r in rows if r["arm"] == LASH_STRICT and r["mode"] in RESUME_MODES]
    if not runs and not any(r["mode"] != "resume" for r in reopens):
        return "\n".join(lines + ["This wave predates completion and image-age sampling.", ""])
    if runs:
        lines += [
            "The parity columns use bytes requested at `rw_verify_area`. VFS and ring columns use positive "
            "regular-file completion lengths. The difference also includes any short or failed writes.", "",
            *table(("Workload", "N", "Repeat", "rw_verify_area B", "VFS write B", "Ring write B",
                    "Completed write B", "Checks minus completions B", "VFS read B", "Ring read B"),
                   ([r["workload"], r["turns"], r["repeat"]] +
                    [f"{r[k]:,}" for k in ("log_write_bytes", "vfs_write_bytes", "ring_write_bytes",
                                          "completed_write_bytes", "rw_verify_write_excess_bytes",
                                          "vfs_read_bytes", "ring_read_bytes")] for r in runs)), "",
        ]
    if reopens:
        resume_rows = []
        for r in reopens:
            label = [r["workload"], r["turns"], r["repeat"], RESUME_NAMES[r["mode"]]]
            if r.get("dnf"):
                resume_rows.append(label + [f"DNF ({r['reason']})"] + ["–"] * 9)
                continue
            cold = r["cold_reopen"]
            due = cold["pending_deadlines"]
            resume_rows.append(label + [
                f"{cold['image_age_ms'] / 1000:.3f}", r.get("minimum_image_age_ms", 0) / 1000,
                f"{r['resume_ms']:.3f}", "pass" if r["resume_ms"] <= 10 else "fail",
                f"{r['resume_warm_ms']:.3f}", f"{cold['io_at_open_return']['read_bytes']:,}",
                f"{r['resume_read_bytes']:,}",
                *(f"{due[k]['due']}/{due[k]['pending']}" for k in ("model", "tool", "summary")),
            ])
        lines += [
            "Each cold cell reopens a copy of the repeat-one image. The age starts at Store close. "
            "Deadline columns show due/pending at open. Read columns use process-accounted storage reads.", "",
            *table(("Workload", "N", "Repeat", "Cell", "Age s", "Minimum age s", "Cold ms", "10 ms cap",
                    "Warm ms", "Read B at open return", "Read B at first request", "Model", "Tool",
                    "Summary"), resume_rows), "",
        ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--out", type=Path, default=Path("SCOREBOARD.md"))
    parser.add_argument("--note", action="append", default=[])
    parser.add_argument("--smoke-results", type=Path, help="append separately labeled local N=10 diagnostics")
    args = parser.parse_args()
    rows = read_results(args.results)
    keys = list(map(key, rows))
    if keys not in (list(cells()), list(cells(diagnostics=False))) or any(r.get("local_smoke") for r in rows):
        raise SystemExit("expected a complete rotated wave, including explicit DNFs")
    if any(r["mode"] == "run" and "completed_write_bytes" in r for r in rows):
        raise SystemExit("completion tracing on timed cells invalidates parity")
    check_parity(rows)
    extra = diagnostics(rows, "Lash I/O and reopen diagnostics")
    if args.smoke_results:
        smoke = read_results(args.smoke_results)
        if list(map(key, smoke)) != list(smoke_cells()) or any(not r.get("local_smoke") for r in smoke):
            raise SystemExit("expected the five local N=10 smoke cells")
        check_parity(smoke)
        extra += diagnostics(smoke, "Local N=10 smoke diagnostics")
        extra += "\n".join([
            "", f"Local host `{smoke[0]['host']['box']}`, kernel `{smoke[0]['host']['kernel']}`. "
            "The smoke compacts after turn 5 and evicts only its copied Store files. Its values stay outside the parity tables.", "",
        ])
    pin = PINS["BENCH_SHA"]
    source = subprocess.check_output(["git", "-C", str(args.reference), "show", f"{pin}:scoreboard.py"], text=True)
    guard = 'if not i["gatelog"] or (a, hi) not in table'
    assert source.count(guard) == 1
    source = source.replace(guard, 'if (not i["gatelog"] and a != "lash-store-strict") or (a, hi) not in table')
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "scoreboard.py"
        script.write_text(source)
        (Path(tmp) / "scripts").symlink_to(args.reference.resolve() / "scripts", target_is_directory=True)
        scored = Path(tmp) / "scored.jsonl"
        scored.write_text("".join(json.dumps(r) + "\n" for r in rows if r["mode"] != "completions"))
        subprocess.run([sys.executable, str(script), "--out", str(args.out),
                        *[arg for note in args.note for arg in ("--note", note)], str(scored)], check=True)
    with args.out.open("a") as out:
        out.write(extra)


if __name__ == "__main__":
    main()
