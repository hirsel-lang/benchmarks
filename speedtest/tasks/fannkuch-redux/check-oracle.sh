#!/usr/bin/env bash
set -euo pipefail

# The compiler confines the package and the output to the working directory.
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
DIR=tasks/fannkuch-redux
HIRSEL="${HIRSEL:-hirsel}"
TMP_DIR="$(mktemp -d "$DIR/.oracle.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

"$HIRSEL" build "$DIR" --frozen --offline -o "$TMP_DIR/fannkuch-redux"
"$TMP_DIR/fannkuch-redux" 7 > "$TMP_DIR/out.txt"
cmp -s "$TMP_DIR/out.txt" "$DIR/expected-7.txt"
echo "fannkuch-redux N=7: OK"
