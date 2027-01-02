#!/usr/bin/env bash
set -euo pipefail

# The compiler confines the package and the output to the working directory.
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
DIR=tasks/binary-trees
HIRSEL="${HIRSEL:-hirsel}"
TMP_DIR="$(mktemp -d "$DIR/.oracle.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

"$HIRSEL" build "$DIR" --frozen --offline -o "$TMP_DIR/binary-trees"
"$TMP_DIR/binary-trees" 10 > "$TMP_DIR/out.txt"
cmp -s "$TMP_DIR/out.txt" "$DIR/expected-10.txt"
echo "binary-trees N=10: OK"
