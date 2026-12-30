# Tailscale Browser: one image with headed Chromium (Selkies web desktop), Playwright MCP,
# Scrapling MCP, a Caddy Bearer gate and a userspace Tailscale node.
# Every upstream is pinned by multi-arch digest (amd64 + arm64); the versions are the combination
# listed in DOCS.md "Tested with". To upgrade: change a digest/version, rebuild, run tests/smoke.sh.

FROM caddy@sha256:ce773ec7a742ce15ee6bf2bb5f65882b9e2a4487b10733e6f1484f86e6b5d8bc AS caddy
# caddy 2.11.9

FROM mcr.microsoft.com/playwright/mcp@sha256:e2b408bd18452f9fcdbdda0d00c8377c430aaa6525cdc647e06557e4ec240fd3 AS playwright-mcp
# @playwright/mcp 0.0.88 (playwright 1.67.0-alpha). 0.0.84 and 0.0.86 made attaching tolerate tabs
# that do not answer (crashed, discarded, blocked); older versions time out on every new session.

FROM tailscale/tailscale@sha256:72c1e19e0aedca96b8533bbb0b4368564410ff20b17e53b804eb6c1f04a31be4 AS tailscale
# tailscale v1.104.7

FROM lscr.io/linuxserver/chromium@sha256:59d1bfa98a6ab759fce078e5a714de3920f4c618b8939a0df6e1dec7d25c7aba
# f1bb645d-ls62: Debian trixie, s6-overlay v3, Selkies, Chromium 156

ARG BUILD_ARCH
ARG BUILD_VERSION
ARG SCRAPLING_VERSION=0.5.1

# Node.js runs Playwright MCP (the base image already carries the NodeSource 22.x apt source).
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /var/tmp/* /tmp/*

# Scrapling MCP in its own venv, built on the system Python (not the base image's /lsiopy venv).
# No `scrapling install`: browser-based tools reuse the image's Chromium via --executable-path.
RUN /usr/bin/python3 -m venv /opt/scrapling \
    && /opt/scrapling/bin/pip install --no-cache-dir "scrapling[ai]==${SCRAPLING_VERSION}" \
    && rm -rf /root/.cache /tmp/*

COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
COPY --from=tailscale /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
COPY --from=playwright-mcp /app /opt/playwright-mcp

COPY rootfs/ /
RUN chown -R root:root /custom-cont-init.d /custom-services.d /etc/caddy /opt/mcp-shim \
    && chmod 755 /custom-cont-init.d/* /custom-services.d/* \
    && chmod 644 /etc/caddy/Caddyfile /opt/mcp-shim/mcp_shim.py \
    && caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile \
    && node /opt/playwright-mcp/cli.js --version \
    && /opt/scrapling/bin/scrapling mcp --help >/dev/null \
    && tailscale version

# A non-default --user-data-dir is mandatory: Chromium 136+ ignores --remote-debugging-port on the
# default profile directory. /config is the persistent app_config folder.
# --hide-crash-restore-bubble: stopping the app can end Chromium abruptly; skip the "Restore pages?" prompt.
# --allow-browser-signin=false: turns off Chromium's own Google account integration ("Allow
#   Chromium sign-in"). This build cannot complete a browser-level sign-in, and with the
#   integration on it clears Google's web cookies at every start, signing the user out of Google.
#   Debian disables it through /etc/chromium/master_preferences, which --no-first-run skips.
#   Signing in to Google web sites is unaffected.
# RESTART_APP makes the base image's watchdog relaunch Chromium if its window is closed.
# START_DOCKER=false: the base image starts a nested Docker daemon when it sees /dev/cpu_dma_latency
# (its test for a privileged container). Home Assistant exposes the host's /dev to apps, so the
# test passes there and dockerd would fail and restart in a loop.
ENV CHROME_CLI="--user-data-dir=/config/profile --remote-debugging-port=9222 --no-first-run --no-default-browser-check --hide-crash-restore-bubble --allow-browser-signin=false" \
    TITLE="Tailscale Browser" \
    RESTART_APP="true" \
    START_DOCKER="false"

# Desktop features this app has no use for are switched off. All of them sit behind the Home
# Assistant login; this only keeps unused code paths closed.
# - Sharing: no viewer/player links, and a second panel takes the desktop over instead of joining.
#   The server refuses such connections; it is not just the links that are hidden.
# - Command channel: lets the panel's web page run commands on the server (the base image turns
#   it on). The Apps installer section depends on it and is hidden.
# - Gamepads and webcam: NO_GAMEPAD / NO_WEBCAM also keep the base image from creating device
#   placeholders and preloading its helper libraries into the browser.
# - Printing: no print queue and no print-server process.
# Microphone forwarding is an app option (off by default), set at start by 10-tsb-config.
ENV SELKIES_ENABLE_SHARING="false" \
    SELKIES_ENABLE_SHARED="false" \
    SELKIES_ENABLE_COLLAB="false" \
    SELKIES_ENABLE_PLAYER2="false" \
    SELKIES_ENABLE_PLAYER3="false" \
    SELKIES_ENABLE_PLAYER4="false" \
    SELKIES_UI_SIDEBAR_SHOW_SHARING="false" \
    SELKIES_COMMAND_ENABLED="false" \
    SELKIES_UI_SIDEBAR_SHOW_APPS="false" \
    NO_GAMEPAD="true" \
    SELKIES_GAMEPAD_ENABLED="false" \
    SELKIES_UI_SIDEBAR_SHOW_GAMEPADS="false" \
    NO_WEBCAM="true" \
    SELKIES_WEBCAM_ENABLED="false" \
    SELKIES_UI_SIDEBAR_SHOW_WEBCAM="false" \
    SELKIES_PRINTING_ENABLED="false"

# Liveness: Caddy's unauthenticated /healthz. Home Assistant shows the app as started once this
# passes, and its Watchdog option restarts the app when the container turns unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --start-interval=5s --retries=3 \
    CMD curl -fsS -o /dev/null --max-time 4 http://127.0.0.1:8080/healthz || exit 1

LABEL \
    org.opencontainers.image.title="Home Assistant App: Tailscale Browser" \
    org.opencontainers.image.description="Headed Chromium for AI agents over MCP, reachable only through Tailscale." \
    org.opencontainers.image.source="https://github.com/puchupala/ha-tailscale-browser" \
    org.opencontainers.image.licenses="MIT"
