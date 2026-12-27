#!/usr/bin/env bash
# The upstream controller checks its source with git archive and requires a
# clean tree. Keep that checkout and its generated commit local to this study.
set -euo pipefail
cd "$(dirname "$0")"
pin=5c35bf8d33ec8566dab439035e1adacbd672d089
repo=${1:-https://github.com/clockworklabs/SpacetimeDB.git}
mkdir .upstream
git init -q .upstream
git -C .upstream fetch --quiet --depth=1 "$repo" "$pin"
git -C .upstream checkout --quiet --detach "$pin"
test "$(git -C .upstream rev-parse HEAD)" = "$pin"
node install.mjs
git -C .upstream add tools/stack-bench
git -C .upstream commit -qm 'Register Hirsel in the StackBench 1.2 appliance'
cd .upstream/tools/stack-bench
pnpm install --ignore-scripts --frozen-lockfile
pnpm exec tsc -p tsconfig.build.json
cd ../../..
node check.mjs
