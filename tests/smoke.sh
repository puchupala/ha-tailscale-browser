#!/usr/bin/env bash
# End-to-end smoke test against the container started by tests/run-local.sh up.
# Test clients run in throw-away containers made from the app image; nothing runs on the host
# except docker itself. Output (screenshots) goes to tests/.out/.
#
#   tests/smoke.sh            main checks (auth gate, both MCP servers, ingress simulation, reaper,
#                             a killed tab, and the tab limit when max_tabs is set)
#   tests/smoke.sh --full     also: service/browser self-healing, profile persistence across a
#                             restart, and refusal to start with an invalid token (takes ~3 min)
set -Euo pipefail
cd "$(dirname "$0")/.." || exit 1

IMAGE=tsb-ha:dev
NET=tsb-ha-dev
APP=tsb-ha-dev
FULL=0; [ "${1:-}" = "--full" ] && FULL=1
FAILS=0

docker info >/dev/null 2>&1 || { echo "Docker engine is not running. Start it, then retry." >&2; exit 1; }
[ "$(docker inspect -f '{{.State.Running}}' "$APP" 2>/dev/null)" = true ] \
  || { echo "$APP is not running. Run: tests/run-local.sh up" >&2; exit 1; }
mkdir -p tests/.out

# Search the app log. The log is captured first: piping `docker logs` into `grep -q` under
# pipefail reports "not found" when grep exits on an early match.
log_has() { local log; log=$(docker logs "$APP" 2>&1); grep -q "$@" <<<"$log"; }

# Command line of the main browser process ("" when it is not running).
browser_cmdline() {
  local all; all=$(docker exec "$APP" ps -eo args)
  grep -m1 -E '^/usr/lib/chromium/chromium .*--remote-debugging-port' <<<"$all" || true
}

pass() { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAILS=$((FAILS + 1)); }

# Run tests/smoke.py in a throw-away container. $1 = docker network argument, $2 = mode.
py() {
  local net="$1" mode="$2"; shift 2
  docker run --rm --name tsb-ha-test --network "$net" --entrypoint /usr/bin/python3 \
    -v "$PWD/tests:/tests:ro" -v "$PWD/tests/.out:/out" "$@" \
    "$IMAGE" -I /tests/smoke.py "$mode" || FAILS=$((FAILS + 1))
}

wait_ready() {   # CDP + Playwright MCP + Scrapling listening
  for _ in $(seq 1 90); do
    if docker exec "$APP" bash -c 'curl -sf -o /dev/null http://127.0.0.1:9222/json/version \
         && curl -s -o /dev/null http://127.0.0.1:8931/ && curl -s -o /dev/null http://127.0.0.1:8000/'; then
      return 0
    fi
    sleep 2
  done
  return 1
}

if docker exec "$APP" printenv SUPERVISOR_TOKEN >/dev/null 2>&1; then EXPECT_GUI=403; else EXPECT_GUI=200; fi

echo "== waiting for the services"
wait_ready && pass "Chromium debugging port, Playwright MCP and Scrapling MCP are listening" \
  || fail "services did not come up (see: docker logs $APP)"

# Read only once the app is up: the file does not exist before the configuration step has run,
# and an empty search string would match every log line.
TOKEN=$(docker exec "$APP" cat /run/tsb/mcp_token 2>/dev/null || true)
if [ "${#TOKEN}" -lt 32 ]; then
  echo "FAIL  could not read the test token from the app container; aborting"; exit 1
fi

health=""
for _ in $(seq 1 30); do
  health=$(docker inspect -f '{{.State.Health.Status}}' "$APP" 2>/dev/null)
  [ "$health" = healthy ] && break
  sleep 2
done
[ "$health" = healthy ] && pass "container health check reports healthy" || fail "container health is '$health'"

MAX_TABS=$(docker exec "$APP" cat /run/tsb/max_tabs 2>/dev/null || echo 0)
# Close leftover test tabs by a marker in their URL (also reaches a tab whose process is gone).
# A blank tab is opened first: closing the last tab would close the browser window.
close_tabs() {
  docker exec "$APP" bash -c 'curl -s -o /dev/null -X PUT "http://127.0.0.1:9222/json/new?about:blank"; for id in $(curl -s http://127.0.0.1:9222/json/list | jq -r --arg m "$1" ".[] | select(.type == \"page\" and (.url | contains(\$m))) | .id"); do curl -s -o /dev/null "http://127.0.0.1:9222/json/close/$id"; done' _ "$1"
}

echo "== from inside the app's network namespace"
py "container:$APP" inside -e TSB_MAX_TABS="$MAX_TABS"

echo "== from a neighbouring container on the Docker network"
py "$NET" outside -e TSB_EXPECT_GUI="$EXPECT_GUI"

echo "== idle session reaper (session idle limit 60 s in tests/data/options.json)"
reaped=0
for _ in $(seq 1 45); do
  if log_has 'reaped idle session'; then reaped=1; break; fi
  sleep 3
done
[ "$reaped" = 1 ] && pass "shim closed the idle Playwright MCP session" || fail "no idle session was reaped within 135 s"

echo "== a tab whose process is killed (what the kernel does when memory runs out)"
py "container:$APP" dead-tab-open
victim=$(docker exec "$APP" bash -c 'ps -eo pid,rss,args --sort=-rss | grep -- "--type=renderer" | grep -v grep | head -1' | awk '{print $1}')
if [ -n "$victim" ] && docker exec "$APP" kill -9 "$victim"; then
  sleep 3
  py "container:$APP" dead-tab-check
else
  fail "could not find a tab process to kill"
fi
close_tabs tsb-dead-tab

if [ "$MAX_TABS" -gt 0 ]; then
  echo "== tab limit (max_tabs is $MAX_TABS)"
  py "container:$APP" tab-limit -e TSB_MAX_TABS="$MAX_TABS"
  log_has 'tab limit: .* closed the .* least recently used' && pass "the app log records the closures as counts" || fail "no tab limit line in the app log"
  if log_has -E 'tsb-limit-[0-9]'; then fail "the app log contains tab addresses"; else pass "the app log contains no tab addresses"; fi
  close_tabs tsb-limit
else
  echo "== tab limit: off in this configuration (tests/run-local.sh up --hw turns it on)"
  log_has 'no tab limit' && pass "the shim reports that no tab limit is set" || fail "the shim's start line does not mention the tab limit"
fi

echo "== browser sign-in integration"
# Chromium's own Google account integration must be off, or Google web logins are lost at every
# start (see the Dockerfile comment on --allow-browser-signin).
main_browser=$(browser_cmdline)
if grep -q -- '--allow-browser-signin=false' <<<"$main_browser"; then
  pass "the browser runs with browser-level sign-in switched off"
else
  fail "the browser's command line lacks --allow-browser-signin=false"
fi
signin_allowed=$(docker exec "$APP" jq -r '.signin.allowed' /config/profile/Default/Preferences 2>/dev/null || true)
if [ "$signin_allowed" = false ]; then
  pass "the profile reports browser sign-in as not allowed"
else
  fail "the profile reports signin.allowed = '${signin_allowed}'"
fi

echo "== trimmed desktop features"
streamer_env=$(docker exec -u abc "$APP" bash -c 'tr "\0" "\n" < "/proc/$(pgrep -f "^/lsiopy/bin/python3 /lsiopy/bin/selkies" | head -1)/environ"' 2>/dev/null)
missing=""
for want in SELKIES_ENABLE_SHARING=false SELKIES_ENABLE_SHARED=false SELKIES_ENABLE_COLLAB=false \
            SELKIES_COMMAND_ENABLED=false SELKIES_PRINTING_ENABLED=false SELKIES_WEBCAM_ENABLED=false \
            SELKIES_UI_SIDEBAR_SHOW_SHARING=false SELKIES_UI_SIDEBAR_SHOW_APPS=false; do
  grep -qx "$want" <<<"$streamer_env" || missing="$missing $want"
done
# The base image writes these itself (as "false|locked") once NO_GAMEPAD is set.
for name in SELKIES_GAMEPAD_ENABLED SELKIES_ENABLE_PLAYER2 SELKIES_ENABLE_PLAYER3 SELKIES_ENABLE_PLAYER4; do
  grep -qE "^$name=false" <<<"$streamer_env" || missing="$missing $name=false"
done
if [ -z "$missing" ]; then pass "sharing, command channel, apps, gamepads, webcam and printing are switched off for the streamer"
else fail "streamer settings missing:$missing"; fi
mic=$(docker exec "$APP" cat /run/tsb/microphone 2>/dev/null)
if grep -qx "SELKIES_MICROPHONE_ENABLED=$mic" <<<"$streamer_env" && [ -n "$mic" ]; then
  pass "microphone forwarding follows the option (currently: $mic)"
else
  fail "microphone setting does not match the option ('$mic')"
fi
if docker exec "$APP" pgrep cupsd >/dev/null 2>&1; then fail "a print server is running"; else pass "no print server is running"; fi
preload=$(docker exec -u abc "$APP" bash -c 'tr "\0" "\n" < "/proc/$(pgrep -f "^/usr/lib/chromium/chromium .*--remote-debugging-port" | head -1)/environ" | sed -n "s/^LD_PRELOAD=//p"' 2>/dev/null)
if [ -z "$preload" ]; then pass "no helper libraries are preloaded into the browser"; else fail "the browser has LD_PRELOAD=$preload"; fi
log_has 'Refusing legacy client .*Strict shared clients are not enabled' && pass "the app log records the refused viewer link" || fail "no refusal of the viewer link in the app log"

echo "== graphics mode"
hw=$(docker exec "$APP" cat /run/tsb/hardware_acceleration 2>/dev/null)
# Environment of the running desktop streamer (proves the settings reached the service).
selkies_env=$(docker exec -u abc "$APP" bash -c 'tr "\0" "\n" < "/proc/$(pgrep -f "^/lsiopy/bin/python3 /lsiopy/bin/selkies" | head -1)/environ"' 2>/dev/null)
[ -n "$selkies_env" ] || fail "could not read the desktop streamer's environment"
has_env() { grep -qx "$1" <<<"$selkies_env"; }
if [ "$hw" = false ]; then
  if has_env "SELKIES_AUTO_GPU=false" && has_env "SELKIES_GPU_ID=-1" && has_env "SELKIES_USE_CSS_SCALING=true" \
     && ! grep -qE '^(DRINODE|DRI_NODE)=' <<<"$selkies_env"; then
    pass "software mode: GPU selection and hardware encoding are switched off for the desktop streamer"
  else
    fail "software mode: unexpected streamer environment"; grep -E 'SELKIES_(AUTO_GPU|GPU_ID|USE_CSS)|DRI' <<<"$selkies_env"
  fi
  if log_has 'GPU renderer failed'; then fail "software mode still tried the GPU"; else pass "software mode: no GPU attempt in the log"; fi
elif [ "$hw" = true ] && docker exec "$APP" test -e /run/tsb/separate_encoder; then
  if has_env "SELKIES_GPU_ID=1" && ! grep -qE '^(DRI_NODE|SELKIES_AUTO_GPU)=' <<<"$selkies_env"; then
    pass "hardware mode (separate encoder): the streamer encodes on a node other than the render node"
  else
    fail "hardware mode (separate encoder): unexpected streamer environment"; grep -E 'SELKIES_(AUTO_GPU|GPU_ID|USE_CSS)|DRI' <<<"$selkies_env"
  fi
elif [ "$hw" = true ]; then
  if ! grep -qE '^SELKIES_(AUTO_GPU|GPU_ID|USE_CSS_SCALING)=' <<<"$selkies_env"; then
    pass "hardware mode: the base image's GPU auto-detection is left untouched"
  else
    fail "hardware mode: unexpected streamer environment"; grep -E 'SELKIES_(AUTO_GPU|GPU_ID|USE_CSS)|DRI' <<<"$selkies_env"
  fi
else
  fail "graphics mode marker is missing"
fi
log_has '\[tsb-config\] Graphics:' && pass "graphics mode is stated in the log" || fail "no graphics line in the log"

echo "== log hygiene"
if log_has -E 'dockerd|mount: /tmp: permission denied|/sys/kernel/security'; then
  fail "the base image tried to start a nested Docker daemon"
else
  pass "no nested Docker daemon attempts in the log"
fi

echo "== secrets hygiene"
if log_has -F "$TOKEN"; then fail "the MCP token appears in the app log"; else pass "the MCP token does not appear in the app log"; fi
procs=$(docker exec "$APP" ps -eo args)
if grep -qF "$TOKEN" <<<"$procs"; then fail "the MCP token appears in a process command line"; else pass "the MCP token does not appear in any process command line"; fi
perm=$(docker exec "$APP" stat -c '%a %U' /run/tsb/mcp_token)
[ "$perm" = "600 root" ] && pass "token file is root-only (600)" || fail "token file permissions are $perm"

if [ "$FULL" = 1 ]; then
  echo "== self-healing: Playwright MCP is killed"
  docker exec "$APP" pkill -f 'node /opt/playwright-mcp/cli.js'
  py "container:$APP" after-restart

  echo "== self-healing: Chromium is killed"
  docker exec "$APP" pkill -x chromium
  sleep 3
  wait_ready && pass "Chromium was relaunched (debugging port is back)" || fail "Chromium did not come back"
  py "container:$APP" after-restart

  echo "== persistence across a container restart"
  py "container:$APP" storage-set
  sleep 35   # let Chromium flush its storage to disk
  docker rm -f tsb-ha-ingress >/dev/null 2>&1
  docker restart "$APP" >/dev/null
  wait_ready && pass "app restarted" || fail "app did not come back after the restart"
  restore=$(docker exec "$APP" cat /run/tsb/restore_session 2>/dev/null)
  py "container:$APP" storage-get -e TSB_EXPECT_RESTORE="$restore"
  browser_args=$(browser_cmdline)
  if [ "$restore" = true ]; then
    grep -q -- '--restore-last-session' <<<"$browser_args" && pass "session restore on: the browser runs with the restore flag" || fail "the restore flag is missing from the browser's command line"
  else
    grep -q -- '--restore-last-session' <<<"$browser_args" && fail "the restore flag is set although the option is off" || pass "session restore off: the browser runs without the restore flag"
  fi
  docker exec "$APP" test -d /data/tailscale && pass "Tailscale state directory persists in /data" || fail "/data/tailscale is missing"

  echo "== invalid configuration is refused"
  docker rm -fv tsb-ha-test >/dev/null 2>&1
  docker run -d --name tsb-ha-test --entrypoint /bin/bash "$IMAGE" -c \
    'mkdir -p /data && echo "{\"mcp_token\":\"too-short\",\"ts_hostname\":\"x\"}" > /data/options.json && exec /init' >/dev/null
  exited=0
  for _ in $(seq 1 30); do
    if [ "$(docker inspect -f '{{.State.Running}}' tsb-ha-test 2>/dev/null)" = false ]; then exited=1; break; fi
    sleep 2
  done
  out=$(docker logs tsb-ha-test 2>&1)
  docker rm -fv tsb-ha-test >/dev/null 2>&1
  if [ "$exited" = 1 ] && grep -q 'FATAL: mcp_token must be at least 32 characters' <<<"$out" \
     && ! grep -q 'server running' <<<"$out"; then
    pass "a short token stops the app with a clear message and Caddy never starts"
  else
    fail "a short token was not refused cleanly (container exited: $exited)"; echo "$out" | tail -15
  fi
  if grep -q 'too-short' <<<"$out"; then fail "the rejected token was printed"; else pass "the rejected token is not printed"; fi
fi

echo
if [ "$FAILS" = 0 ]; then echo "ALL SMOKE CHECKS PASSED"; else echo "$FAILS check group(s) FAILED"; exit 1; fi
