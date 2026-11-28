#!/usr/bin/env bash
# Local development loop without a Supervisor. Everything runs in Docker; nothing is installed on
# the host and no host port is published unless --gui is given.
#
#   tests/run-local.sh build            build the image (native architecture) as tsb-ha:dev
#   tests/run-local.sh up [--gui] [--supervisor-sim] [--hw] [--pi-sim]
#                                       start the app container (and the ingress simulator)
#                                       --gui             also publish the desktop on 127.0.0.1:3000
#                                       --hw              use tests/data/options-hw.json
#                                                         (GPU rendering, hardware encoding, HiDPI on)
#                                       --pi-sim          like --supervisor-sim --hw, plus a fake /sys
#                                                         that looks like a Raspberry Pi 4 (V3D GPU
#                                                         and a separate V4L2 video encoder)
#                                       --supervisor-sim  pretend a Supervisor is present, so the
#                                                         desktop only answers 172.30.32.2 / loopback
#   tests/run-local.sh logs             follow the app log
#   tests/run-local.sh down             stop the containers (volumes are kept)
#
# All Docker objects are prefixed tsb-ha-; tests/clean.sh removes them.
set -Eeuo pipefail
cd "$(dirname "$0")/.."

IMAGE=tsb-ha:dev
NET=tsb-ha-dev
APP=tsb-ha-dev
INGRESS=tsb-ha-ingress
CADDY_IMAGE=caddy@sha256:ce773ec7a742ce15ee6bf2bb5f65882b9e2a4487b10733e6f1484f86e6b5d8bc

# Detect only: this script never launches a Docker engine.
ensure_docker() {
  docker info >/dev/null 2>&1 && return 0
  echo "Docker engine is not running. Start it (e.g. Rancher Desktop), then retry." >&2
  exit 1
}

cmd_build() {
  ensure_docker
  docker buildx build -t "$IMAGE" --load tailscale_browser/
}

cmd_up() {
  ensure_docker
  local gui=() sim=() options=tests/data/options.json
  for a in "$@"; do
    case "$a" in
      --gui) gui=(-p 127.0.0.1:3000:3000) ;;
      --hw) options=tests/data/options-hw.json ;;
      --pi-sim) options=tests/data/options-hw.json
                sim=(-e SUPERVISOR_TOKEN=local-simulation -v /dev/null:/dev/cpu_dma_latency
                     -v /dev/null:/dev/dri/renderD128
                     -e TSB_SYSFS=/pi-sys -v "$PWD/tests/pi-sys:/pi-sys:ro") ;;
      # The Supervisor also exposes the host's /dev, which the base image takes as a sign of a
      # privileged container (/dev/cpu_dma_latency) and of a GPU (/dev/dri/renderD128); imitate
      # both. The fake render node cannot render, so the GPU path must fall back to software.
      --supervisor-sim) sim=(-e SUPERVISOR_TOKEN=local-simulation -v /dev/null:/dev/cpu_dma_latency
                             -v /dev/null:/dev/dri/renderD128) ;;
      *) echo "unknown option: $a" >&2; exit 1 ;;
    esac
  done
  docker image inspect "$IMAGE" >/dev/null 2>&1 || cmd_build
  cmd_down >/dev/null 2>&1 || true
  docker network inspect "$NET" >/dev/null 2>&1 || docker network create "$NET" >/dev/null
  # /dev/shm: the Supervisor mounts a default-size tmpfs there; --shm-size approximates it.
  # Fixed desktop size: the smoke test views the desktop from the browser inside it, and with
  # client-driven resizing that loop would shrink the desktop to nothing. Production keeps
  # the default (the desktop follows the viewer's window).
  docker run -d --name "$APP" --hostname "$APP" --network "$NET" \
    --shm-size 1g \
    -e TZ="${TZ:-UTC}" \
    -e REAP_INTERVAL=5 \
    -e SELKIES_MANUAL_WIDTH=1280 -e SELKIES_MANUAL_HEIGHT=800 \
    ${sim[@]+"${sim[@]}"} ${gui[@]+"${gui[@]}"} \
    -v tsb-ha-dev-data:/data \
    -v tsb-ha-dev-config:/config \
    -v "$PWD/$options:/data/options.json:ro" \
    "$IMAGE" >/dev/null
  docker run -d --rm --name "$INGRESS" --network "container:$APP" \
    -v "$PWD/tests/ingress-sim/Caddyfile:/etc/caddy/Caddyfile:ro" \
    "$CADDY_IMAGE" >/dev/null
  echo "Started $APP (network $NET) and $INGRESS."
  [ ${#gui[@]} -eq 0 ] || echo "Desktop: http://127.0.0.1:3000/  (this machine only)"
  echo "Next: tests/smoke.sh"
}

cmd_logs() { ensure_docker; docker logs -f "$APP"; }

cmd_down() {
  ensure_docker
  docker rm -f "$INGRESS" "$APP" >/dev/null 2>&1 || true
  echo "Stopped (volumes tsb-ha-dev-data and tsb-ha-dev-config are kept)."
}

case "${1:-}" in
  build|up|logs|down) c="$1"; shift; "cmd_$c" "$@" ;;
  *) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
