#!/usr/bin/env bash
set -euo pipefail
umask 077
case "$1" in bazelbox-02|bazelbox-04) ;; *) exit 2 ;; esac
[[ $(hostname -s) == "$1" ]] || { echo 'wrong host' >&2; exit 1; }
case "$5" in client|server) ;; *) exit 2 ;; esac
stage=$(mktemp -d -- "$2/kyber.XXXXXXXX")
cleanup() {
  local rc=$?
  trap '' HUP INT TERM PIPE
  rm -rf -- "$stage" || rc=1
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM PIPE
cd "$stage"
filesystem=$(stat -f -c %T .)
case "$filesystem" in tmpfs|ramfs) echo "disk-backed Store required" >&2; exit 1 ;; esac
head -c "$3" > bundle.tar
printf '%s  bundle.tar\n' "$4" | sha256sum --check --status
tar -xf bundle.tar
identity=$(./node harness/paired-worker.mjs "$5" --check)
printf '%s\n' "$identity"
read -r admission peer || exit 0
[[ $admission == start && -n $peer ]] || exit 1
# shellcheck disable=SC2016
systemd-run --user --scope --quiet -p MemoryMax=2G -p MemorySwapMax=0 -- \
  timeout --kill-after=5s 1170s bash -ec '
  read -r started _ < /proc/uptime
  exec ./node harness/paired-worker.mjs "$1" "$started" "$2"
' paired-worker "$5" "$peer"
