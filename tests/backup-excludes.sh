#!/usr/bin/env bash
# Checks the backup_exclude patterns in config.yaml against sample paths (see backup-excludes.py).
# Runs in a throw-away container made from tsb-ha:dev; needs no running app.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

docker info >/dev/null 2>&1 || { echo "Docker engine is not running. Start it, then retry." >&2; exit 1; }
docker image inspect tsb-ha:dev >/dev/null 2>&1 || { echo "Image tsb-ha:dev not found. Run: tests/run-local.sh build" >&2; exit 1; }

docker run --rm --name tsb-ha-test --network none --entrypoint /usr/bin/python3 \
  -v "$PWD/tests:/tests:ro" -v "$PWD/tailscale_browser/config.yaml:/config.yaml:ro" \
  tsb-ha:dev -I /tests/backup-excludes.py /config.yaml
