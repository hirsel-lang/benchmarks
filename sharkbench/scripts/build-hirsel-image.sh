#!/usr/bin/env bash
set -euo pipefail

if (( $# > 1 )); then
    echo "Usage: $0 [self-hosted-kit]" >&2
    exit 2
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
kit=$(cd -- "${1:-$HOME/.cache/hirsel/self-host}" && pwd -P)
revision=$(<"$kit/revision")

docker build --tag hirsel:local --build-arg "HIRSEL_REVISION=$revision" \
    --file "$root/docker/hirsel-local/Dockerfile" "$kit"
