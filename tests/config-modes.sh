#!/usr/bin/env bash
# Checks what the app's configuration step writes for every combination of the two graphics
# switches (GPU rendering, hardware encoding), including the Raspberry Pi case, using a fake
# /sys tree. Runs in a throw-away container made from tsb-ha:dev; needs no running app.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

docker info >/dev/null 2>&1 || { echo "Docker engine is not running. Start it, then retry." >&2; exit 1; }
docker image inspect tsb-ha:dev >/dev/null 2>&1 || { echo "Image tsb-ha:dev not found. Run: tests/run-local.sh build" >&2; exit 1; }

docker run --rm --name tsb-ha-test --network none --entrypoint /bin/bash \
  -v "$PWD/tests:/tests:ro" tsb-ha:dev /tests/config-modes-inner.sh
