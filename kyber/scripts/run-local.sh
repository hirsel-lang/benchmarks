#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
node harness/run.mjs --config config/local.json "$@"
node harness/verify.mjs results.json
