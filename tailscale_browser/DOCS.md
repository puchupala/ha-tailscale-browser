# Tailscale Browser

A real Chromium browser that AI agents drive over MCP, browsing **from your home connection**.
Agents reach it only through your Tailscale tailnet. You reach its desktop inside Home Assistant
to sign in to sites by hand.

```
agent on your tailnet ──HTTPS──▶ https://<name>.<tailnet>.ts.net
                                   /mcp            Playwright MCP  (click, type, snapshot, screenshot)
                                   /scrapling/mcp  Scrapling MCP   (stealth fetch → markdown)
you in Home Assistant ──────────▶ browser desktop (the "Browser" panel)
```

Both endpoints require `Authorization: Bearer <mcp_token>` on top of tailnet access. The app
opens no ports on your LAN or the Internet and never enables Tailscale Funnel.

## Setup

You need:

1. A tailnet with **MagicDNS** and **HTTPS certificates** enabled (Tailscale admin console → DNS).
2. A Tailscale **auth key** (admin console → Settings → Keys). Recommended: reusable, not ephemeral.
3. A random **MCP token** of at least 32 characters, for example from `openssl rand -hex 32`.

Enter them in the **Configuration** tab, press **Save**, then **Start**. The **Log** tab shows
the two MCP addresses once the node is online; the token is never printed. Turn on **Show in
sidebar** to get the *Browser* panel. The app runs only when you start it, unless you turn on
*Start on boot*.

## Options

| Option | Default | Meaning |
|---|---|---|
| Tailscale auth key | – | Needed only until the node has joined the tailnet; you can clear it afterwards. |
| Tailscale machine name | `browser-pi` | The node's name: `https://<name>.<tailnet>.ts.net`. |
| Tailscale tags | – | Optional, for example `tag:container`. Must exist in your tailnet policy. |
| MCP bearer token | – | Required. Letters, digits and `. _ ~ + / = -`, 32 characters or more. |
| Idle MCP session timeout | 10 min | Idle Playwright MCP sessions are closed after this long. |
| Maximum open tabs | 0 (no limit) | See *Tab limit*. |
| Reopen the previous tabs when the app starts | off | Restore the open tabs after a restart. |
| Microphone | off | Let the Browser panel send your microphone to the browser, for sites that need your voice. |
| GPU rendering | off | See *Hardware acceleration*. |
| Hardware video encoding | off | See *Hardware acceleration*. |
| Full-resolution desktop on HiDPI screens | off | Off streams at your window's logical size, which is much lighter. |

## The Browser panel

The panel shows the browser's desktop. Sign in to a site there (two-factor included). The agent
uses the same browser and profile, so it is signed in too.

- **Open Home Assistant over HTTPS.** Over plain `http://` the panel only says it requires a
  secure connection.
- **One shared keyboard and mouse.** Wait for the agent to finish before typing.
- **One viewer at a time.** Opening the panel on another device or tab takes it over; reload
  the first to switch back.
- **Paste with Ctrl+V.** Direct paste works from Chrome and Edge. In Safari and the Home Assistant
  Mac app, first paste into the *Clipboard* box of the desktop's side panel (tab on the left edge).
- **Administrators only.** The desktop includes a terminal with root access inside the app's
  container.
- **Close the panel when done.** Streaming the desktop is the app's main CPU cost.

## Connecting agents

Any MCP client on your tailnet that speaks streamable HTTP works:

```json
{ "mcpServers": { "home-browser": {
    "url": "https://<name>.<tailnet>.ts.net/mcp",
    "headers": { "Authorization": "Bearer <mcp_token>" } } } }
```

Claude Code:

```sh
claude mcp add --transport http home-browser https://<name>.<tailnet>.ts.net/mcp \
  --header "Authorization: Bearer <mcp_token>"
```

Meta Muse: connect Muse's **Tailscale** connector, then ask it to create a custom connector for a
streamable-HTTP MCP server at `https://<name>.<tailnet>.ts.net/mcp`, reached through its tailnet
proxy, with an `Authorization: Bearer <token>` header. Give the token in Muse's secure credential
prompt, not in chat. Muse accepts only port 443 and caps each call at about 45 seconds; the app is
set up for both.

Use `/scrapling/mcp` in the same way for the Scrapling server. To test, ask the agent to open
`https://api.ipify.org`: it should report your home IP address.

## Tailscale access

Limit who can reach the node with your tailnet policy. A minimal grant for a tagged node:

```jsonc
"tagOwners": { "tag:container": ["autogroup:admin"] },
"grants": [
  { "src": ["autogroup:member"], "dst": ["tag:container"], "ip": ["tcp:443"] }
]
```

## Tab limit

Agents tend to leave tabs open. Each heavy tab takes about 150 MB, and enough of them exhaust
the machine's memory. *Maximum open tabs* keeps that in check: when more tabs are open, the
least recently used are closed, about once a minute.

- **Never closed:** the tab in front, a tab an agent session is on, and a tab opened or
  navigated within the idle session timeout.
- **Agents are told.** They learn the rule when they connect, and their next result lists the
  tabs that were closed so they can reopen them.
- **What is lost:** the page's state, such as scroll position and unsent form input. Sign-ins
  are kept. Tabs you leave open in the panel count too.

## Hardware acceleration (experimental)

By default the desktop is drawn and its video stream encoded in software. Two switches change
that; both take effect after a restart.

- **GPU rendering** draws the desktop on the GPU. Smoother picture, about the same CPU use.
- **Hardware video encoding** uses the machine's video encoder. Lower CPU use while the panel is open.

On a Raspberry Pi 4, turn both on and select **H.264** in the desktop's side panel (*Video
settings → Encoder*); a JPEG stream is always encoded on the CPU. The Pi's encoder handles up to
1920 pixels a side at 30 frames a second, so leave *Full-resolution desktop on HiDPI screens*
off. Larger desktops fall back to software encoding.

To check, open the panel and look in the **Log** tab: `[Wayland] Renderer:` names the renderer
and `[Wayland] Encoder:` the encoder (`V4L2M2M` or `VAAPI` means hardware). If the picture breaks
or the browser becomes unstable, switch both off and restart.

For these switches the app has access to the machine's graphics and video devices. None of this
matters while nobody is watching the panel; agents work the same in every mode.

## Good to know

- **Agent helpers.** A small proxy in front of Playwright MCP adds usage hints for the agent,
  makes tab switching work in new sessions, closes idle sessions and applies the tab limit.
- **Switched off on purpose.** The desktop's sharing links, app installer, command channel,
  gamepads and printing are disabled; the app has no use for them. Webcam forwarding is not
  available on Home Assistant.
- **Google sign-in.** Chromium's own account sign-in and sync are switched off, because in this
  build they sign you out of Google at every start. Signing in to Google sites in a tab works
  and persists.
- **Reopening tabs.** When on, all tabs reload at start, tabs left open by agents come back each
  time, and closing the browser window reopens it with the same tabs. Close tabs you no longer need.
- **Node named `<name>-1`.** A stale machine holds the name. In the Tailscale admin console remove
  the old machine, rename the new one, then restart the app.
- **Key expiry.** Untagged nodes expire after 180 days unless you disable key expiry for the
  machine. If the node is logged out, enter a new auth key and restart.
- **Changing the token.** Change it in the configuration, restart, and update each client.
- **Backups.** Logins, history, settings, site data and the Tailscale identity are backed up.
  Browser caches are left out; they are re-created automatically. Uninstalling removes the data;
  also remove the machine in the Tailscale admin console.
- **Storage.** Logging is light. Most writes come from the browser's cache and site data while
  pages load, a few megabytes per page.
- **Performance.** On a Raspberry Pi 4 expect 10–20 seconds for heavy pages and about 1 GB of
  memory with a few tabs open. Memory grows with every open tab.
- **Security.** Playwright MCP can run arbitrary JavaScript in the browser. Anyone with the token
  and tailnet access controls the browser and its signed-in sessions, so keep the token secret
  and the Tailscale grant narrow.
- **Network.** Traffic leaves through your home router, not a Tailscale exit node.

## Troubleshooting

| Symptom | What to do |
|---|---|
| Log: *not logged in … no auth key is configured* | Enter a Tailscale auth key, save, restart. |
| Log: *Login failed* | The key is invalid, expired or already used. Create a new one. |
| Log: *tailscale serve failed*, or no certificate | Enable MagicDNS and HTTPS certificates for the tailnet. |
| Log: *FATAL: mcp_token must be…* | Use a token of at least 32 allowed characters. |
| Client gets `401` | The `Authorization: Bearer` header is missing or wrong. |
| Agent calls slow down or fail as tabs pile up | Close tabs in the panel, or set *Maximum open tabs*. |
| Panel says it requires a secure connection | Open Home Assistant over HTTPS. |

## Tested with

| Component | Version |
|---|---|
| linuxserver/chromium | f1bb645d-ls62 (Chromium 156, Selkies 2.1.0) |
| Playwright MCP | 0.0.88 |
| Scrapling | 0.5.1 |
| Caddy | 2.11.9 |
| Tailscale | 1.104.7 |
