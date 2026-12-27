#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo "Usage: $0 [--computation] [--web] [--validate]"
}

computation=false
web=false
validate=()
while (( $# )); do
    case "$1" in
        --computation) computation=true ;;
        --web) web=true ;;
        --validate) validate=(--validate) ;;
        -h|--help) usage; exit ;;
        *) usage >&2; exit 2 ;;
    esac
    shift
done
if ! $computation && ! $web; then
    computation=true
    web=true
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
bench=./target/release/sharkbench
if [[ ! -x "$bench" ]]; then
    echo "Build Sharkbench first with cargo build --release --locked --target-dir target" >&2
    exit 1
fi

computation_peers=(hirsel/llvm-0.1 c/gcc-10 rust/rust-1.40)
web_peers=(hirsel/std-http-0.1-llvm-0.1 rust/hyper-1-rust-1.98.1 rust/axum-0.8.9-rust-1.98.1)

run_suite() {
    local suite=$1 peer
    shift
    for peer in "$@"; do
        "$bench" "--$suite" --only "$peer" --only-latest "${validate[@]}" >&2
    done
}

print_suite() {
    local suite=$1
    shift
    python3 - "$suite" "$@" <<'PY'
import csv
import sys

suite, *peers = sys.argv[1:]
headers = {
    "path": "Benchmark",
    "version": "Language version",
    "framework_version": "Framework version",
    "time_median": "Median time (ms)",
    "memory_median": "Median memory (bytes)",
    "memory_p99": "P99 memory (bytes)",
    "build_time": "Build (ms)",
    "rps_median": "Median RPS",
    "rps_p99": "P99 RPS",
    "latency_median": "Median latency (µs)",
    "latency_p99": "P99 latency (µs)",
    "errors": "Errors",
}
columns = ["path", "version"]
if suite == "computation":
    columns += ["time_median", "memory_median", "build_time"]
else:
    columns += ["framework_version", "rps_median", "rps_p99", "latency_median",
                "latency_p99", "memory_median", "memory_p99", "errors", "build_time"]

with open(f"result/{suite}_result.csv", newline="") as results:
    # The writer appends each measured batch. Select the latest row
    # for each variant so older version rows do not appear in the comparison.
    latest = {row["path"]: row for row in csv.DictReader(results)}

missing = [peer for peer in peers if peer not in latest]
if missing:
    sys.exit(f"Missing {suite} results for {', '.join(missing)}")

def print_row(cells):
    print("| " + " | ".join(cells) + " |")

print(f"### {suite.capitalize()}\n")
print_row(headers[column] for column in columns)
print_row(["---"] * len(columns))
for peer in peers:
    print_row(latest[peer][column] for column in columns)
print()
PY
}

if $computation; then
    run_suite computation "${computation_peers[@]}"
fi
if $web; then
    run_suite web "${web_peers[@]}"
fi
if (( ${#validate[@]} )); then
    echo "Validation passed."
    exit
fi
if $computation; then
    print_suite computation "${computation_peers[@]}"
fi
if $web; then
    print_suite web "${web_peers[@]}"
fi
