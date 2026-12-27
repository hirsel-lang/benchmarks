#!/usr/bin/env bash
set -euo pipefail

# SpeedTest verification queue entrypoint:
#   baseline --hirsel KIT --package-store STORE --upstream UPSTREAM --peer-baseline BASELINE.json --out RESULTS.json [extra run.py args...]
#   weekly   --hirsel KIT --package-store STORE --upstream UPSTREAM --peer-baseline BASELINE.json --out RESULTS.json --losses-dir DIR [extra run.py args...]
#   partial  --hirsel KIT --package-store STORE --upstream UPSTREAM --group GROUP --tasks TASKS [--peer-baseline BASELINE.json] [--out PARTIAL.json] [extra run.py args...]

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CPUS="${SPEEDTEST_CPUS:-2-5}"

usage() {
  echo "Usage: $0 {baseline|weekly|partial} [options]" >&2
  exit 2
}

[[ $# -ge 1 ]] || usage
mode="$1"
shift

hirsel=""
package_store=""
upstream="/tmp/ref-vx-speedtest"
peer_baseline=""
out=""
checkpoint=""
losses_dir=""
losses_limit="3"
allow_partial_peers="0"
sudo_prof="0"
extra=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --hirsel) hirsel="$2"; shift 2 ;;
    --package-store) package_store="$2"; shift 2 ;;
    --upstream) upstream="$2"; shift 2 ;;
    --peer-baseline) peer_baseline="$2"; shift 2 ;;
    --out) out="$2"; shift 2 ;;
    --checkpoint) checkpoint="$2"; shift 2 ;;
    --losses-dir) losses_dir="$2"; shift 2 ;;
    --losses-limit) losses_limit="$2"; shift 2 ;;
    --allow-partial-peers) allow_partial_peers="1"; shift ;;
    --sudo-prof) sudo_prof="1"; shift ;;
    *) extra+=("$1"); shift ;;
  esac
done

[[ -n "$hirsel" ]] || { echo "--hirsel is required" >&2; exit 2; }
[[ -n "$package_store" ]] || { echo "--package-store is required" >&2; exit 2; }

common=(
  python3 -uB "$HERE/run.py"
  --profile full
  --upstream "$upstream"
  --hirsel "$hirsel"
  --package-store "$package_store"
)

case "$mode" in
  baseline)
    [[ -n "$peer_baseline" ]] || { echo "baseline mode requires --peer-baseline (output path)" >&2; exit 2; }
    [[ -n "$out" ]] || out="$HERE/results/live/results.json"
    [[ -n "$checkpoint" ]] || checkpoint="/tmp/speedtest-baseline.ckpt"
    taskset -c "$CPUS" "${common[@]}" \
      --save-peer-baseline "$peer_baseline" \
      --checkpoint "$checkpoint" \
      --out "$out" \
      "${extra[@]}"
    ;;
  weekly)
    [[ -n "$peer_baseline" ]] || { echo "weekly mode requires --peer-baseline (cached peer baseline)" >&2; exit 2; }
    [[ -n "$out" ]] || out="$HERE/weekly-results.json"
    [[ -n "$checkpoint" ]] || checkpoint="/tmp/speedtest-weekly.ckpt"
    [[ -n "$losses_dir" ]] || losses_dir="/tmp/speedtest-losses"
    rc=0
    taskset -c "$CPUS" "${common[@]}" \
      --peer-baseline "$peer_baseline" \
      --checkpoint "$checkpoint" \
      --out "$out" \
      "${extra[@]}" || rc=$?
    [[ "$rc" -le 1 && ! "$out" -ef "$HERE/results.json" ]] || exit "$rc"
    prof_args=(
      python3 -uB "$HERE/profile_losses.py" "$out"
      --out-dir "$losses_dir"
      --limit "$losses_limit"
      --upstream "$upstream"
      --hirsel "$hirsel"
      --package-store "$package_store"
    )
    if [[ "$allow_partial_peers" == "1" ]]; then
      prof_args+=(--allow-partial-peers)
    fi
    if [[ "$sudo_prof" == "1" ]]; then
      prof_args+=(--sudo)
    fi
    taskset -c "$CPUS" "${prof_args[@]}"
    exit "$rc"
    ;;
  partial)
    [[ -n "$out" ]] || out="$HERE/partial-results.json"
    [[ -n "$checkpoint" ]] || checkpoint="/tmp/speedtest-partial.ckpt"
    if [[ -n "$peer_baseline" ]]; then
      common+=(--peer-baseline "$peer_baseline")
    fi
    taskset -c "$CPUS" "${common[@]}" \
      --checkpoint "$checkpoint" \
      --out "$out" \
      "${extra[@]}"
    ;;
  *)
    usage
    ;;
esac
