#!/usr/bin/env bash
# Run in a sourced Kiln fork so the external Rust driver uses its target and admission.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/pins.env"
: "${KILN_REPO:?source the Kiln fork env.sh first}" "${CARGO_TARGET_DIR:?source the Kiln fork env.sh first}"
dest=${1:?supply an empty build directory in this fork}
mkdir -p "$dest"
dest=$(cd "$dest" && pwd)
git clone --quiet https://github.com/nanocodexyz/nanocode-durability-bench "$dest/reference"
git -C "$dest/reference" checkout --quiet --detach "$BENCH_SHA"
git -C "$dest/reference" apply "$here/workload-f-build.patch"
cd "$dest/reference/nanocode-driver"
# Upstream otherwise prepends the unmanaged cargo and assumes ./target.
sed -i '/^export PATH=.*\.cargo\/bin/d; s|"$B/target/dist/nanocode-driver"|"${CARGO_TARGET_DIR:-$B/target}/dist/nanocode-driver"|' build.sh
NC_SHA="$NC_SHA" BENCH_SRC="$dest/src" BENCH_OUT="$dest/out" NC_BUILD="$dest/build" bash ./build.sh
