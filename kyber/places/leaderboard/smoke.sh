#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
hirsel=${HIRSEL_BIN:-hirsel}

if [[ ${1:-} == --init ]]; then
    exec node ../../harness/init-issuer.mjs
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
"$hirsel" check
"$hirsel" fmt --check .
"$hirsel" test
# sdk ts expects a single program. With app.hirsel present the 0.6.0-pre
# CLI builds an App directory instead. Keep the same package and lock here.
mkdir -p "$tmp/package/issuer"
cp hirsel.hdata hirsel.lock main.hirsel auth.hirsel tests.hirsel "$tmp/package/"
(
    cd "$tmp/package"
    "$hirsel" sdk ts . --set place.n_place=134217728 -o sdk/main
)
test -s "$tmp/package/sdk/main/entries.js"
test -s "$tmp/package/sdk/client/live.js"
