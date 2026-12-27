#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
hirsel="${HIRSEL_BIN:-hirsel}"
if [[ ${1:-} == --init ]]; then
    exec node ../../harness/init-issuer.mjs
fi

tmp="$(mktemp -d "${TMPDIR:-/tmp}/kyber-rooms.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT

"$hirsel" check .
"$hirsel" fmt --check .
"$hirsel" test . --rerun
"$hirsel" sdk ts . -o "$tmp/sdk/main"
test -s "$tmp/sdk/main/entries.js"
test -s "$tmp/sdk/client/live.js"
test -s "$tmp/sdk/client/memory.js"
