#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
  hosted|self-hosted-paired) profile=$1; shift ;;
  *) echo 'Usage: run-hosted.sh hosted [--serial]
       run-hosted.sh self-hosted-paired --client bb02 --client-ssh sam@bazelbox-02
         --server bb04 --server-ssh sam@bazelbox-04 (or reverse)
         [--kit DIR | --bin FILE] [--store-root DIR] [--serial] [--dry-run]' >&2; exit 2 ;;
esac
for arg in "$@"; do
  case "$arg" in --config|--config=*) exit 2 ;; esac
done
node harness/run.mjs --config "config/$profile.json" "$@"
for arg in "$@"; do
  [[ $arg != --dry-run ]] || exit 0
done
node harness/verify.mjs results.json
cd ..
make -f tools/Makefile build
target/judge kyber < kyber/results.json
