#!/usr/bin/env bash
# Usage: portable-row.sh SETUP computation|web PEER
# Runs one Sharkbench peer for workload.json and prints its CSV row as one JSON line.
set -euo pipefail
setup=$1 suite=$2 peer=$3
cd -- "$setup/sharkbench"
rm -f "result/${suite}_result.csv"
SHARKBENCH_KEEP_PAGE_CACHE=1 ./target/release/sharkbench "--$suite" --only "$peer" --only-latest >&2
python3 -I - "result/${suite}_result.csv" "$suite" "$peer" <<'PY'
import csv, json, sys
path, suite, peer = sys.argv[1:]
with open(path, newline="") as f:
    rows = [r for r in csv.DictReader(f) if r["path"] == peer]
if len(rows) != 1:
    sys.exit(f"{peer}: {len(rows)} result rows")
r = rows[0]
out = {"peer": peer, "build_ms": float(r["build_time"]), "memory_bytes": int(r["memory_median"]),
       "validated": True}
if suite == "computation":
    out["median_ns"] = float(r["time_median"]) * 1e6
else:
    out.update(median_rps=float(r["rps_median"]), latency_p99_ns=float(r["latency_p99"]) * 1e3,
               attempts=int(r["attempts"]), errors=int(r["errors"]))
print(json.dumps(out))
PY
