#!/usr/bin/env bash
# Removes every Docker object the local tests create (all prefixed tsb-ha-): containers, network,
# volumes and the tsb-ha:dev image. Nothing else is touched.
set -Eeuo pipefail

docker info >/dev/null 2>&1 || { echo "Docker engine is not running: nothing to clean."; exit 0; }

docker rm -f tsb-ha-ingress tsb-ha-test tsb-ha-dev >/dev/null 2>&1 || true
docker network rm tsb-ha-dev >/dev/null 2>&1 || true
docker volume rm tsb-ha-dev-data tsb-ha-dev-config >/dev/null 2>&1 || true
docker image rm tsb-ha:dev >/dev/null 2>&1 || true

left=$( { docker ps -a --format '{{.Names}}'; docker network ls --format '{{.Name}}'; \
          docker volume ls --format '{{.Name}}'; docker images --format '{{.Repository}}:{{.Tag}}'; } \
        | grep -E '^tsb-ha' || true)
if [ -n "$left" ]; then
  echo "Still present:"; echo "$left"; exit 1
fi
echo "Clean: no tsb-ha-* containers, networks, volumes or images left."
