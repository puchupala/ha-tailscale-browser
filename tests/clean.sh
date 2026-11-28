#!/usr/bin/env bash
# Removes every Docker object the local tests create: the tsb-ha-* containers, network and
# volumes, the tsb-ha:dev image, and earlier builds of it that lost their tag when the image was
# rebuilt (found by this project's source label). Nothing else is touched. The build cache is
# left alone; clear it with `docker builder prune` if you want the space back.
set -Eeuo pipefail

SOURCE_LABEL="org.opencontainers.image.source=https://github.com/puchupala/ha-tailscale-browser"

docker info >/dev/null 2>&1 || { echo "Docker engine is not running: nothing to clean."; exit 0; }

untagged_builds() { docker images -q -f dangling=true -f "label=$SOURCE_LABEL" | sort -u; }

docker rm -f tsb-ha-ingress tsb-ha-test tsb-ha-dev >/dev/null 2>&1 || true
docker network rm tsb-ha-dev >/dev/null 2>&1 || true
docker volume rm tsb-ha-dev-data tsb-ha-dev-config >/dev/null 2>&1 || true
docker image rm tsb-ha:dev >/dev/null 2>&1 || true
while read -r id; do
  [ -n "$id" ] && docker image rm "$id" >/dev/null 2>&1 || true
done < <(untagged_builds)

left=$( { docker ps -a --format '{{.Names}}'; docker network ls --format '{{.Name}}'; \
          docker volume ls --format '{{.Name}}'; docker images --format '{{.Repository}}:{{.Tag}}'; } \
        | grep -E '^tsb-ha' || true)
stale=$(untagged_builds)
if [ -n "$left" ] || [ -n "$stale" ]; then
  echo "Still present:"
  [ -z "$left" ] || echo "$left"
  [ -z "$stale" ] || echo "untagged test builds: $(echo "$stale" | tr '\n' ' ')"
  exit 1
fi
echo "Clean: no tsb-ha-* containers, networks or volumes, and no test images (tagged or untagged) left."
