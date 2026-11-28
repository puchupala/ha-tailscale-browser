# Tailscale Browser for Home Assistant

A Home Assistant app that runs a real Chromium browser on your Home Assistant machine for AI
agents to drive over MCP. Pages load from your home IP address. Agents reach the browser only
through your Tailscale tailnet and need a bearer token.

- **Playwright MCP** at `https://<name>.<tailnet>.ts.net/mcp`: click, type, snapshot, screenshot
- **Scrapling MCP** at `https://<name>.<tailnet>.ts.net/scrapling/mcp`: stealth fetch to markdown
- **Browser desktop** inside Home Assistant, for signing in to sites by hand
- No ports opened on your network; logins persist across restarts

## Install

1. In Home Assistant go to **Settings → Apps → Install app → ⋮ → Repositories** and add:

   ```
   https://github.com/puchupala/ha-tailscale-browser
   ```

2. Install **Tailscale Browser**, fill in the configuration and start it.

Setup, client examples and troubleshooting are in the [documentation](tailscale_browser/DOCS.md).
Runs on `aarch64` (Raspberry Pi 4/5 with Home Assistant OS) and `amd64`.

## Development

Everything runs in Docker; nothing is installed on the host.

```sh
tests/run-local.sh build && tests/run-local.sh up --supervisor-sim   # build and start locally
tests/smoke.sh --full                                               # end-to-end checks
tests/config-modes.sh && tests/backup-excludes.sh                   # configuration checks
tests/clean.sh                                                      # remove all test containers and images
```

To release, bump `version` in `tailscale_browser/config.yaml`, add a changelog entry and push to
`main`. GitHub Actions builds both architectures and publishes the image.

## License

MIT, see [LICENSE](LICENSE). The image bundles third-party software under its own licenses
(linuxserver/chromium, Playwright MCP, Scrapling, Caddy, Tailscale).
