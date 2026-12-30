#!/usr/bin/env bash
# Runs INSIDE a throw-away container made from the app image (see tests/config-modes.sh).
# Executes the configuration step alone for every combination of the two graphics switches and
# checks the environment it leaves for the desktop services.
set -uo pipefail

ENVDIR=/run/s6/container_environment
SCRIPT=/custom-cont-init.d/10-tsb-config
FAILS=0

BASE_CLI="--user-data-dir=/config/profile --remote-debugging-port=9222"

# run_case <rendering true|false> <encoding true|false> <render-node driver or ""> <v4l2 encoder yes|no>
#          [restore_session true|false] [microphone true|false] [max_tabs: any JSON value]
run_case() {
  rm -rf "$ENVDIR" /run/tsb /fake /data
  mkdir -p "$ENVDIR" /data /fake/sys/class/drm /fake/sys/class/video4linux
  # What the base image's auto-detection leaves behind when a render node exists.
  printf '/dev/dri/renderD128' > "$ENVDIR/DRINODE"
  printf '/dev/dri/renderD128' > "$ENVDIR/DRI_NODE"
  printf 'true' > "$ENVDIR/AUTO_GPU"
  printf '%s' "$BASE_CLI" > "$ENVDIR/CHROME_CLI"
  if [ -n "$3" ]; then
    mkdir -p /fake/sys/class/drm/renderD128/device
    printf 'DRIVER=%s\n' "$3" > /fake/sys/class/drm/renderD128/device/uevent
  fi
  if [ "$4" = yes ]; then
    mkdir -p /fake/sys/class/video4linux/video11
    echo "bcm2835-codec-encode" > /fake/sys/class/video4linux/video11/name
  fi
  jq -n --argjson r "$1" --argjson e "$2" --argjson s "${5:-false}" --argjson m "${6:-false}" --argjson t "${7:-null}" \
    '{mcp_token: "0123456789abcdef0123456789abcdef", ts_hostname: "t", restore_session: $s,
      microphone: $m, hardware_acceleration: $r, hardware_encoding: $e, hidpi_stream: false}
     + (if $t == null then {} else {max_tabs: $t} end)' > /data/options.json
  if ! TSB_SYSFS=/fake/sys CHROME_CLI="$BASE_CLI" bash "$SCRIPT" > /tmp/out 2>&1; then
    echo "FAIL  configuration step exited with an error"; cat /tmp/out; FAILS=$((FAILS + 1))
  fi
  MODE_LINE=$(grep -o 'Graphics: .*' /tmp/out || true)
}

val() { if [ -e "$ENVDIR/$1" ]; then cat "$ENVDIR/$1"; else echo "<unset>"; fi; }

# expect <case name> VAR=value ...   ("<unset>" means the variable must not exist)
expect() {
  local name="$1" ok=1 pair var want got; shift
  for pair in "$@"; do
    var=${pair%%=*}; want=${pair#*=}; got=$(val "$var")
    if [ "$got" != "$want" ]; then ok=0; echo "      $var is '$got', expected '$want'"; fi
  done
  if [ "$ok" = 1 ]; then echo "PASS  $name"; else echo "FAIL  $name"; FAILS=$((FAILS + 1)); fi
  echo "      $MODE_LINE"
}

NODE=/dev/dri/renderD128

run_case false false v3d yes
expect "rendering off, encoding off: everything in software" \
  SELKIES_AUTO_GPU=false WLR_RENDERER=pixman "DRINODE=<unset>" "AUTO_GPU=<unset>" \
  SELKIES_GPU_ID=-1 "DRI_NODE=<unset>" SELKIES_USE_CSS_SCALING=true

run_case true false v3d yes
expect "rendering on, encoding off: GPU renders, no hardware encoder" \
  "SELKIES_AUTO_GPU=<unset>" "WLR_RENDERER=<unset>" "DRINODE=$NODE" \
  SELKIES_GPU_ID=-1 "DRI_NODE=<unset>"

run_case false true v3d yes
expect "rendering off, encoding on: software renders, encoder left to auto-detection" \
  SELKIES_AUTO_GPU=false WLR_RENDERER=pixman "DRINODE=<unset>" \
  "SELKIES_GPU_ID=<unset>" "DRI_NODE=$NODE"

run_case true true v3d yes
expect "both on, Raspberry Pi style (GPU without encoder + V4L2 encoder): separate encode node" \
  "SELKIES_AUTO_GPU=<unset>" "DRINODE=$NODE" SELKIES_GPU_ID=1 "DRI_NODE=<unset>"

run_case true true i915 yes
expect "both on, Intel GPU: same-node auto-detection untouched" \
  "SELKIES_AUTO_GPU=<unset>" "DRINODE=$NODE" "SELKIES_GPU_ID=<unset>" "DRI_NODE=$NODE"

run_case true true v3d no
expect "both on, GPU without any V4L2 encoder: auto-detection untouched" \
  "DRINODE=$NODE" "SELKIES_GPU_ID=<unset>" "DRI_NODE=$NODE"

run_case true true "" no
expect "both on, no render node driver visible: auto-detection untouched" \
  "DRINODE=$NODE" "SELKIES_GPU_ID=<unset>" "DRI_NODE=$NODE"

run_case false false "" no false
expect "session restore off: browser flags unchanged" "CHROME_CLI=$BASE_CLI"

run_case false false "" no true
expect "session restore on: flag appended to the browser flags" "CHROME_CLI=$BASE_CLI --restore-last-session"

run_case false false "" no false false
expect "microphone off (default): forwarding disabled" SELKIES_MICROPHONE_ENABLED=false

run_case false false "" no false true
expect "microphone on: forwarding enabled" SELKIES_MICROPHONE_ENABLED=true

# expect_file <case name> <file under /run/tsb> <content>
expect_file() {
  local got; got=$(cat "/run/tsb/$2" 2>/dev/null || echo "<missing>")
  if [ "$got" = "$3" ]; then echo "PASS  $1"; else echo "FAIL  $1"; echo "      $2 is '$got', expected '$3'"; FAILS=$((FAILS + 1)); fi
}

run_case false false "" no false false
expect_file "tab limit not configured (options saved by an older version): no limit" max_tabs 0

run_case false false "" no false false 12
expect_file "tab limit 12: handed to the shim" max_tabs 12

run_case false false "" no false false '"many"'
expect_file "tab limit that is not a number: no limit" max_tabs 0

echo
if [ "$FAILS" = 0 ]; then echo "ALL CONFIGURATION MODE CHECKS PASSED"; else echo "$FAILS check(s) FAILED"; exit 1; fi
