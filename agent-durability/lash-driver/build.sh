#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../pins.env"
: "${HIRSEL:=hirsel}" "${LASH_SRC:?set LASH_SRC to a clone of hirsel-lang/lash}"
version=$("$HIRSEL" --version | sed -n '1p')
[[ $version == "hirsel $HIRSEL_RELEASE" ]] || { echo "expected Hirsel $HIRSEL_RELEASE; got $version" >&2; exit 1; }
workspace=$(mktemp -d)
trap 'rm -rf "$workspace"' EXIT
git -C "$LASH_SRC" archive "$LASH_SHA" harness hirsel.hdata hirsel.lock \
    lash_hub lash_session notes vendor | tar -xf - -C "$workspace"
cd "$workspace"
# Lash's lock names its libraries by root, so they come from its vendored archive.
"$HIRSEL" vendor import . --archive vendor/lash.hpkg-set --package-store packages
mkdir "$workspace/driver"
cp "$here/"*.hirsel "$workspace/driver/"
cp "$here/hirsel.hdata.in" "$workspace/driver/hirsel.hdata"
echo 'pkg_v1.Workspace(members: ["harness", "driver"])' > "$workspace/hirsel.hdata"
"$HIRSEL" lock . --package-store packages
"$HIRSEL" check driver --frozen --package-store packages --compile-timeout 30m
"$HIRSEL" build driver --frozen --package-store packages --compile-timeout 30m -o lash-driver
install -Dm755 lash-driver "$here/bin/lash-driver"
