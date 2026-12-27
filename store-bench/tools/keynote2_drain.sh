#!/usr/bin/env bash
# Run one or more commands separated by -- in a single bazelbox-02 drain.
set -euo pipefail
[[ $(hostname -s) == bazelbox-02 && $# -gt 0 ]]
exec 9>/workspace/tmp/box.lock
flock -x 9
# Type=simple reports active before NativeLink has subscribed to SIGTERM's drain broadcast.
registered() {
    local invocation
    systemctl is-active --quiet kiln-executor.service || return 1
    invocation=$(systemctl show -p InvocationID --value kiln-executor.service)
    sudo -n journalctl --no-pager -o cat "_SYSTEMD_INVOCATION_ID=$invocation" \
        '--grep=Worker registered with scheduler' --lines=1 | grep -q .
}
wait_registered() {
    local attempts
    for ((attempts=0; attempts<$1; attempts++)); do
        if registered; then return; fi
        sleep 1
    done
    return 1
}
wait_registered 150 || { echo 'executor has not registered with its scheduler' >&2; exit 1; }
restore() {
    local rc=$?
    trap - EXIT
    sudo -n systemctl start --no-block kiln-executor.service || rc=1
    if wait_registered 60; then
        systemctl is-active kiln-executor.service
        printf '%s executor registered after restore\n' "$(date -u +%FT%TZ)"
    else
        printf '%s executor registration could not be verified\n' "$(date -u +%FT%TZ)" >&2
        rc=1
    fi
    exit "$rc"
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
export KEYNOTE2_DRAIN_DEADLINE
KEYNOTE2_DRAIN_DEADLINE=$(python3 -c 'import time; print(time.monotonic() + 1100)')
printf '%s stopping executor\n' "$(date -u +%FT%TZ)"
timeout --foreground 900 sudo -n systemctl stop kiln-executor.service
printf '%s executor stopped\n' "$(date -u +%FT%TZ)"
admit() {
    python3 - <<'PY'
import os, time
end = float(os.environ['KEYNOTE2_DRAIN_DEADLINE']) - 100
while os.getloadavg()[0] >= 1:
    if time.monotonic() >= end:
        raise SystemExit('load1 failed admission after the drain')
    time.sleep(2)
print(f'load1 at admission {os.getloadavg()[0]}', flush=True)
PY
}
run_cell() {
    admit
    local remaining
    remaining=$(python3 -c 'import os,time; print(max(0, int(float(os.environ["KEYNOTE2_DRAIN_DEADLINE"]) - time.monotonic())))')
    [[ $remaining -gt 0 ]]
    timeout --foreground --kill-after=35 "${remaining}s" "$@" 9>&-
}
cell=()
for arg in "$@"; do
    if [[ $arg == -- ]]; then
        run_cell "${cell[@]}"
        cell=()
    else
        cell+=("$arg")
    fi
done
run_cell "${cell[@]}"
