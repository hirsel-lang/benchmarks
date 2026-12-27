#!/usr/bin/env bash
# Run on the selected box from the staged suite, after rollout verification.
set -euo pipefail
state=${1:?state directory}
reference=${2:?reference checkout}
exec 9>>/workspace/tmp/box.lock
flock -x 9
# A Directory session holds several descriptors. Use the same process-local
# soft limit for all four arms so 1,000 open sessions fit.
ulimit -S -n 65536
systemctl is-active --quiet kiln-executor.service
clock_start=$(date +%s)
until=$((clock_start + 1170))
registered() {
    local health
    health=$(/opt/kiln-executor/current/kiln-executor health 2>/dev/null) || return 1
    python3 -c 'import json, sys; sys.exit(not any(item.get("status", {}).get("Ok", {}).get("struct_name") == "WorkerRegistration" and "registered with the scheduler" in item["status"]["Ok"].get("message", "") for item in json.load(sys.stdin)))' <<<"$health" || return 1
    echo "$health" >&2
}
restore() {
    sudo -n systemctl start kiln-executor.service || return 1
    while systemctl is-active --quiet kiln-executor.service; do
        if registered; then return 0; fi
        sleep 3
    done
    return 1
}
registered || { echo "executor is not registered at entry" >&2; exit 1; }
trap 'status=$?; trap - EXIT; restore || exit 1; exit "$status"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
sudo -n systemctl stop --no-block kiln-executor.service
while [[ $(systemctl show -p ActiveState --value kiln-executor.service) != inactive ]]; do
    (( $(date +%s) < until )) || exit 75
    sleep 2
done
# timeout includes all descendants of the cell. On interruption the next window
# recreates its private store and repeats only the unreceipted cell.
remaining=$((until - $(date +%s)))
(( remaining > 15 )) || exit 75
set +e
timeout --kill-after=5 "$remaining" python3 "$(dirname "$0")/matrix.py" "$state" "$reference" --until "$until" 9>&-
status=$?
set -e
if [[ $status == 124 ]]; then exit 75; fi
exit "$status"
