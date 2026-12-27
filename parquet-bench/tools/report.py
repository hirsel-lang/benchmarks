"""Markdown tables from a parquet-bench results document and its judge verdict.

    python3 tools/report.py RESULTS.json [VERDICT.json]

Medians (ms), IQR and peak RSS per cell, one table per dataset, compression
and worker count, plus the Hirsel phase split. With a verdict from
`target/judge parquet < RESULTS.json`, refused cells are marked and listed.
"""
import json
import sys

PEERS = ("hirsel", "rust", "polars", "duckdb", "pyarrow")
OPS = ("full", "proj", "pred", "ramwrite", "streamwrite")


def main():
    doc = json.load(open(sys.argv[1]))
    verdict = json.load(open(sys.argv[2])) if len(sys.argv) > 2 else None
    bad = {r["case"]: r["reason"] for r in (verdict or {}).get("refusals", [])}
    ident = doc["identity"]
    build = ident["build"]
    print(f"# parquet-bench {'baseline' if doc['publishable'] else 'smoke (not publishable)'}: "
          f"{ident['host']} {ident['started']}\n")
    print(f"- Hirsel {build['hirsel']['version'].splitlines()[0]}, parquet {build['hirsel']['parquet']['commit'][:12]}, "
          f"rust parquet crate {build.get('rust', {}).get('parquet_crate', '?')}, "
          + ", ".join(f"{k} {v}" for k, v in ident["python_packages"].items()))
    print(f"- {doc['config']['warm']} warm + {doc['config']['iters']} timed iterations per cell; "
          f"load1 {ident['loadavg_start'][0]} at start, {ident['loadavg_end'][0]} at end")
    if verdict is not None:
        print(f"- judge: {'green' if verdict['green'] else 'refused'} ({len(bad)} refusals)")
    if doc["refusals"]:
        print("- run refusals: " + "; ".join(doc["refusals"]))
    by = {(c["dataset"], c["comp"], c["op"], c["peer"], c["w"]): c for c in doc["cells"]}
    cfg = doc["config"]
    for ds in cfg["datasets"]:
        for comp in cfg["comps"]:
            for w in cfg["workers"]:
                print(f"\n## {ds} {comp} w={w}: median ms (IQR) / peak RSS MiB\n")
                print("| op | " + " | ".join(p for p in PEERS if p in cfg["peers"]) + " |")
                print("|---|" + "---|" * len([p for p in PEERS if p in cfg["peers"]]))
                for op in OPS:
                    if op not in cfg["ops"]:
                        continue
                    row = []
                    for p in PEERS:
                        if p not in cfg["peers"]:
                            continue
                        c = by.get((ds, comp, op, p, w))
                        case = f"{ds}/{comp}/{op}/{p}/w{w}"
                        if c is None:
                            row.append("missing")
                        elif not c["ok"]:
                            row.append("FAIL")
                        else:
                            s = c["stats"]
                            mark = " ✗" if case in bad else ""
                            row.append(f"{s['median_ms']:.1f} ({s['iqr_ms']:.1f}) / {c['rss_mib']:.0f}{mark}")
                    print(f"| {op} | " + " | ".join(row) + " |")
    if doc["phases"]:
        print("\n## Hirsel phase split: median ms\n")
        print("| dataset | comp | w | read (full) | rmem: decode only | fetch: I/O only | ramwrite | wmem: encode only |")
        print("|---|---|---|---|---|---|---|---|")
        ph = {(c["dataset"], c["comp"], c["phase"], c["w"]): c for c in doc["phases"]}
        def med(c):
            return f"{c['stats']['median_ms']:.1f}" if c and c["ok"] else "FAIL" if c else "-"
        for ds in cfg["datasets"]:
            for comp in cfg["comps"]:
                for w in cfg["workers"]:
                    print(f"| {ds} | {comp} | {w} | {med(by.get((ds, comp, 'full', 'hirsel', w)))} | "
                          f"{med(ph.get((ds, comp, 'rmem', w)))} | {med(ph.get((ds, comp, 'fetch', w)))} | "
                          f"{med(by.get((ds, comp, 'ramwrite', 'hirsel', w)))} | {med(ph.get((ds, comp, 'wmem', w)))} |")
    failed = [c for c in doc["cells"] + doc["phases"] if not c["ok"]]
    if failed or bad:
        print("\n## Failures and refusals\n")
        for c in failed:
            print(f"- {c['dataset']}/{c['comp']}/{c['op']}/{c.get('phase', c['peer'])}/w{c['w']}: {c.get('error', '')}")
        for case, why in bad.items():
            print(f"- judge {case}: {why}")


if __name__ == "__main__":
    main()
