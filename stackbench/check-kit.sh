#!/bin/bash
# Exercise the read-only installation with the same non-root identity as the builder.
set -euo pipefail
cd "$(dirname "$0")"
: "${HIRSEL_KIT:?set HIRSEL_KIT to the complete Linux kit}"
test -x "$HIRSEL_KIT/hirsel"
docker compose -f .upstream/tools/stack-bench/appliance/start.compose.yaml config --quiet

IMAGE="stackbench-test-kit-$$"
cleanup() {
    docker image rm -f "$IMAGE" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Install the kit identically to container/Dockerfile: root-owned (0:0),
# non-group/world-writable, readable/executable by UID 10001.
docker build --network=none --build-context "hirsel=$HIRSEL_KIT" -t "$IMAGE" -f - . >/dev/null <<'EOF'
FROM node:22-slim@sha256:f86be15afa9a8277608e141ce2a8aa55d3d9c40845921b8511f4fb7897be2554
COPY --from=hirsel --chown=0:0 / /opt/hirsel/
RUN chmod -R u+w,go-w,a+rX /opt/hirsel && ln -s /opt/hirsel/hirsel /usr/local/bin/hirsel
EOF

docker run --rm --platform linux/amd64 --network none --read-only --memory=3g --memory-swap=3g \
    --pids-limit=100 --user 10001:10001 --cap-drop=ALL --security-opt=no-new-privileges \
    --tmpfs /tmp:rw,exec,nosuid,nodev,size=2g -w /tmp -e HOME=/tmp/home \
    "$IMAGE" bash -euc '
        mkdir "$HOME"
        hirsel --version
        hirsel help >help
        grep -F "hirsel explain index" help
        hirsel explain index >index.md
        test -s index.md
        hirsel explain primer >primer.md
        test -s primer.md
        hirsel inspect --std --module http --interface >http.txt
        test -s http.txt
        hirsel new app
        cd app
        hirsel build --offline -o /tmp/native
        /tmp/native
    '
