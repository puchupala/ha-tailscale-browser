#!/usr/bin/env python3
"""In-container smoke checks for the Tailscale Browser app (standard library only).

Run by tests/smoke.sh in a throw-away container made from the app image:
  inside   shares the app container's network namespace (127.0.0.1 = the app)
  outside  sits next to it on the Docker network (what another Home Assistant app would see)
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

MODE = sys.argv[1] if len(sys.argv) > 1 else "inside"
APP_HOST = os.environ.get("TSB_APP_HOST", "tsb-ha-dev") if MODE == "outside" else "127.0.0.1"
BASE = f"http://{APP_HOST}:8080"
OUT = os.environ.get("TSB_OUT", "/out")
with open("/tests/data/options.json", encoding="utf-8") as fh:
    TOKEN = json.load(fh)["mcp_token"]
IP_ECHO = "https://api.ipify.org"
INGRESS = "http://127.0.0.1:8099/api/hassio_ingress/test/"

results: list[tuple[bool, str]] = []


def check(ok: bool, name: str, detail: str = "") -> bool:
    results.append((bool(ok), name))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""), flush=True)
    return bool(ok)


def http(method: str, url: str, headers: dict | None = None, body: bytes | None = None, timeout: int = 60):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class Mcp:
    """Minimal streamable-HTTP MCP client."""

    def __init__(self, path: str, token: str | None = TOKEN):
        self.url = BASE + path
        self.token = token
        self.sid: str | None = None
        self._id = 0

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        return h

    def rpc(self, method: str, params: dict | None = None, notify: bool = False, timeout: int = 90):
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notify:
            self._id += 1
            payload["id"] = self._id
        status, headers, raw = http("POST", self.url, self._headers(), json.dumps(payload).encode(), timeout)
        sid = {k.lower(): v for k, v in headers.items()}.get("mcp-session-id")
        if sid:
            self.sid = sid
        if notify or status != 200:
            return status, None
        text = raw.decode("utf-8", "replace")
        ctype = {k.lower(): v for k, v in headers.items()}.get("content-type", "")
        if "text/event-stream" in ctype:
            for line in text.splitlines():
                if line.startswith("data:"):
                    try:
                        obj = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if obj.get("id") == payload["id"]:
                        return status, obj
            return status, None
        return status, json.loads(text)

    def initialize(self):
        status, obj = self.rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "tsb-smoke", "version": "0"},
        })
        if status == 200:
            self.rpc("notifications/initialized", notify=True)
        return status, obj

    def call(self, name: str, arguments: dict | None = None, timeout: int = 90) -> dict:
        _status, obj = self.rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        return (obj or {}).get("result") or {"isError": True, "content": [{"type": "text", "text": json.dumps(obj)}]}

    def close(self):
        if self.sid:
            http("DELETE", self.url, self._headers())


def text_of(result: dict) -> str:
    return "\n".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")


def page_text(mcp: "Mcp") -> str:
    """Visible text of the current page, whitespace collapsed."""
    res = mcp.call("browser_evaluate", {"function": "() => document.body.innerText.replace(/\\s+/g, ' ').slice(0, 400)"})
    return " ".join(text_of(res).split())


def direct_ip() -> str:
    _s, _h, body = http("GET", IP_ECHO, timeout=30)
    return body.decode().strip()


# --------------------------------------------------------------------------------------------
def outside() -> None:
    """What a neighbouring container may and may not reach."""
    status, _h, body = http("GET", f"{BASE}/healthz")
    check(status == 200 and body.strip() == b"ok", "/healthz answers 200 without a token", str(status))
    status, _h, _b = http("POST", f"{BASE}/mcp", {"Content-Type": "application/json"}, b"{}")
    check(status == 401, "/mcp refuses requests without a token", str(status))
    expect = int(os.environ.get("TSB_EXPECT_GUI", "200"))
    try:
        status, _h, _b = http("GET", f"http://{APP_HOST}:3000/", timeout=10)
    except Exception as exc:  # noqa: BLE001
        status = -1
        print(f"      desktop request failed: {exc}")
    label = "desktop refuses neighbours on the Docker network (ingress only)" if expect == 403 \
        else "desktop reachable (no Supervisor: unrestricted test mode)"
    check(status == expect, label, f"got {status}, expected {expect}")
    for port in (8000, 8931, 8932, 9222):
        try:
            http("GET", f"http://{APP_HOST}:{port}/", timeout=3)
            reachable = True
        except Exception:  # noqa: BLE001
            reachable = False
        check(not reachable, f"internal port {port} is loopback-only")


def inside() -> None:
    os.makedirs(OUT, exist_ok=True)

    # --- auth gate -------------------------------------------------------------------------
    status, _h, _b = http("GET", f"{BASE}/healthz")
    check(status == 200, "/healthz answers 200", str(status))
    for path in ("/mcp", "/scrapling/mcp"):
        s1, _ = Mcp(path, token=None).initialize()
        s2, _ = Mcp(path, token="wrong-" + TOKEN).initialize()
        check(s1 == 401 and s2 == 401, f"{path}: 401 without or with a wrong token", f"{s1}/{s2}")

    # --- Playwright MCP through the shim ----------------------------------------------------
    pw = Mcp("/mcp")
    status, init = pw.initialize()
    instructions = ((init or {}).get("result") or {}).get("instructions", "")
    check(status == 200 and "shared, headed Chromium" in instructions,
          "Playwright MCP: initialize returns the shim's instructions", f"{status} {instructions[:80]!r}")
    limit = int(os.environ.get("TSB_MAX_TABS", "0"))
    if limit > 0:
        check(f"At most {limit} tabs stay open" in instructions, "tab limit on: agents are told the rule when they connect",
              instructions[-200:])
    else:
        check("tabs stay open" not in instructions, "tab limit off: the instructions do not mention one", instructions[-200:])
    _s, tools = pw.rpc("tools/list", {})
    tool_list = ((tools or {}).get("result") or {}).get("tools", [])
    tabs = next((t for t in tool_list if t.get("name") == "browser_tabs"), {})
    check("current tab is per MCP session" in tabs.get("description", ""),
          "Playwright MCP: browser_tabs carries the usage note", f"{len(tool_list)} tools")

    want_ip = direct_ip()
    nav = pw.call("browser_navigate", {"url": IP_ECHO})
    check(not nav.get("isError"), "browser_navigate to an IP-echo site", text_of(nav)[:200])
    ev = pw.call("browser_evaluate", {"function": "() => ({ip: document.body.innerText.trim(), webdriver: navigator.webdriver})"})
    ev_text = text_of(ev)
    check(want_ip in ev_text, "browser egress IP equals the container's egress IP", f"want {want_ip}: {ev_text[:160]}")
    check('"webdriver": false' in ev_text or '"webdriver":false' in ev_text,
          "navigator.webdriver is false (attached over CDP)", ev_text[:160])

    fresh = Mcp("/mcp")
    fresh.initialize()
    sel = fresh.call("browser_tabs", {"action": "select", "index": 0})
    check(not sel.get("isError") and "not found" not in text_of(sel).lower(),
          "fresh session: browser_tabs select works (auto-attach)", text_of(sel)[:200])
    fresh.close()

    # --- desktop through a prefix-stripping proxy (Home Assistant ingress simulation) -------
    status, _h, body = http("GET", INGRESS)
    html = body.decode("utf-8", "replace")
    check(status == 200 and "./assets/" in html, "ingress sim: index.html served with relative asset URLs", str(status))
    asset = html.split('src="./', 1)[1].split('"', 1)[0] if 'src="./' in html else ""
    status, _h, body = http("GET", INGRESS + asset) if asset else (0, {}, b"")
    check(status == 200 and len(body) > 10000, "ingress sim: script asset loads under the prefix", f"{status} {asset}")

    nav = pw.call("browser_navigate", {"url": INGRESS})
    check(not nav.get("isError"), "ingress sim: desktop page opens in the browser", text_of(nav)[:200])
    time.sleep(10)
    probe = pw.call("browser_evaluate", {"function": """() => ({
        secure: window.isSecureContext,
        canvas: [...document.querySelectorAll('canvas')].map(c => [c.width, c.height]),
        ws: performance.getEntriesByType('resource').map(r => r.name).filter(n => n.includes('/api/')),
        title: document.title })"""})
    probe_text = text_of(probe)
    print("      desktop probe:", " ".join(probe_text.split())[:400])
    check("/api/hassio_ingress/test/api/" in probe_text, "ingress sim: client talks to <prefix>/api/ (relative URLs)", probe_text[:200])
    shot = pw.call("browser_take_screenshot", {"type": "png"})
    image = next((c for c in shot.get("content", []) if c.get("type") == "image"), None)
    if image:
        with open(os.path.join(OUT, "ingress-desktop.png"), "wb") as fh:
            fh.write(base64.b64decode(image["data"]))
    check(image is not None, "ingress sim: screenshot of the streamed desktop saved", text_of(shot)[:200])

    # --- trimmed desktop features -----------------------------------------------------------
    panel = page_text(pw)
    print("      side panel:", panel[:160])
    check(all(w in panel for w in ("CLIPBOARD", "FILES")) and not any(w in panel for w in ("SHARING", "APPS", "GAMEPADS")),
          "side panel keeps clipboard and files, and has no sharing, apps or gamepads sections", panel[:200])
    pw.call("browser_navigate", {"url": "about:blank"})
    pw.call("browser_navigate", {"url": INGRESS + "#shared"})
    time.sleep(8)
    refused = page_text(pw)
    check("Strict shared clients are not enabled" in refused,
          "a read-only viewer link is refused by the server", refused[:200])
    pw.call("browser_navigate", {"url": "about:blank"})

    # --- Scrapling MCP ----------------------------------------------------------------------
    sc = Mcp("/scrapling/mcp")
    status, _init = sc.initialize()
    check(status == 200, "Scrapling MCP: initialize", str(status))
    _s, tools = sc.rpc("tools/list", {})
    names = [t.get("name") for t in ((tools or {}).get("result") or {}).get("tools", [])]
    print("      Scrapling tools:", ", ".join(names))
    got = sc.call("make_request", {"url": IP_ECHO})
    check(want_ip in json.dumps(got), "Scrapling make_request: egress IP equals the container's egress IP",
          json.dumps(got)[:300])
    dyn = sc.call("browser_fetch_once", {"url": "https://example.com/"}, timeout=120)
    dyn_text = text_of(dyn)
    check(not dyn.get("isError") and '"status":200' in dyn_text.replace(" ", "") and "documentation examples" in dyn_text,
          "Scrapling browser_fetch_once: works with the image's Chromium", dyn_text[:300])

    # --- one viewer at a time: a second panel takes over, the first stays stopped -------------
    pw.call("browser_navigate", {"url": INGRESS})
    time.sleep(10)
    check("Connection Terminated" not in page_text(pw), "first viewer is streaming")
    sc.call("browser_fetch_once", {"url": f"http://127.0.0.1:3000/", "wait": 12000, "network_idle": False}, timeout=120)
    first = page_text(pw)
    check("a new primary client connected" in first,
          "a second viewer takes the desktop over; the first is told so", first[:200])
    time.sleep(10)
    check("a new primary client connected" in page_text(pw),
          "the displaced viewer stays stopped (no tug-of-war)")
    pw.call("browser_navigate", {"url": INGRESS})
    time.sleep(10)
    back = page_text(pw)
    check("Connection Terminated" not in back and "CLIPBOARD" in back,
          "reloading the first viewer takes the desktop back", back[:200])
    pw.call("browser_navigate", {"url": "about:blank"})
    sc.close()
    # `pw` is left open on purpose: tests/smoke.sh waits for the shim to reap it as idle.
    print(f"      left session {pw.sid[:8] if pw.sid else '?'} open for the idle-reaper check")


def after_restart() -> None:
    """MCP path works again after a service or browser restart."""
    deadline = time.time() + 90
    last = ""
    while time.time() < deadline:
        try:
            pw = Mcp("/mcp")
            status, _ = pw.initialize()
            if status == 200:
                nav = pw.call("browser_navigate", {"url": "about:blank"})
                last = text_of(nav)[:200]
                if not nav.get("isError"):
                    pw.close()
                    check(True, "MCP navigation works again")
                    return
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
        time.sleep(3)
    check(False, "MCP navigation works again", last)


DEAD_TAB_URL = "https://example.com/?tsb-dead-tab"


def dead_tab(action: str) -> None:
    """A tab whose process was killed (as the kernel does when memory runs out) must not block agents."""
    pw = Mcp("/mcp")
    pw.initialize()
    if action == "open":
        new = pw.call("browser_tabs", {"action": "new", "url": DEAD_TAB_URL})
        # Make this tab's process the largest one, so the test can pick it out.
        big = pw.call("browser_evaluate", {"function": "() => { window.big = new Array(3e7).fill(1.5); return window.big.length; }"})
        check(not new.get("isError") and "30000000" in text_of(big), "opened a tab to kill", text_of(big)[:160])
        pw.close()
        return
    started = time.time()
    tabs = pw.call("browser_tabs", {"action": "list"}, timeout=60)
    took = time.time() - started
    check(not tabs.get("isError") and took < 20,
          f"a new agent session attaches with a killed tab present ({took:.1f} s)", text_of(tabs)[:300])
    check("tsb-dead-tab" not in text_of(tabs), "the killed tab is left out of the agent's tab list", text_of(tabs)[:300])
    nav = pw.call("browser_navigate", {"url": "about:blank"})
    check(not nav.get("isError"), "the agent can keep working in another tab", text_of(nav)[:200])
    pw.close()


def tab_limit() -> None:
    """Above the limit the least recently used tabs are closed, never one in use, and agents are told."""
    limit = int(os.environ["TSB_MAX_TABS"])
    keep = "https://example.org/?tsb-limit-keep"
    a = Mcp("/mcp")
    a.initialize()
    a.call("browser_tabs", {"action": "new", "url": keep})          # session A works in this tab
    b = Mcp("/mcp")
    b.initialize()
    for i in range(limit + 2):                                        # another session piles tabs up
        b.call("browser_tabs", {"action": "new", "url": f"https://example.com/?tsb-limit-{i}"})
    print(f"      opened {limit + 3} tabs with a limit of {limit}; waiting for the limit to act")
    def note_in(text: str) -> str:
        return text[text.find("Note from the browser"):] if "Note from the browser" in text else ""

    res = note = ""
    deadline = time.time() + 180
    while time.time() < deadline and "tsb-limit-0" not in note:
        time.sleep(10)
        res = text_of(a.call("browser_snapshot", {}))                 # A stays active on its tab
        note = note_in(res) or note
        if note_in(res):
            print("      note:", " ".join(note.split())[:300])
    check("tsb-limit-0" in note, "tab limit: the agent's next result names the tabs that were closed", note[:300])
    check(f"Page URL: {keep}" in res, "tab limit: the tab the agent is on was not closed", res[:300])
    # The tabs were opened a few seconds apart, so they leave their protection window one by one.
    for _ in range(12):
        tabs = text_of(a.call("browser_tabs", {"action": "list"}))
        urls = [line for line in tabs.splitlines() if line.strip().startswith("- ")]
        if len(urls) <= limit:
            break
        time.sleep(5)
    check(len(urls) == limit, f"tab limit: {limit} tabs are left open", tabs[:400])
    check("tsb-limit-keep" in tabs and f"tsb-limit-{limit + 1}" in tabs and "tsb-limit-0" not in tabs,
          "tab limit: the least recently used tabs went, not the agent's own or the newest", tabs[:400])
    c = Mcp("/mcp")
    c.initialize()
    first = text_of(c.call("browser_tabs", {"action": "list"}))
    second = text_of(c.call("browser_tabs", {"action": "list"}))
    check("tsb-limit-0" in note_in(first),
          "tab limit: a session that starts afterwards is told as well", first[:300])
    check(not note_in(second), "tab limit: each session is told once", second[:300])
    for session in (a, b, c):
        session.close()


MARKER_URL = "https://example.com/?tsb-restore-marker"


def storage(action: str) -> None:
    """Persistence probes around a container restart: profile data, open tabs, session cookies."""
    pw = Mcp("/mcp")
    pw.initialize()
    if action == "set":
        pw.call("browser_navigate", {"url": "https://example.com/"})
        res = pw.call("browser_evaluate", {"function": """() => {
            localStorage.setItem('tsb-smoke', 'persisted');
            document.cookie = 'tsb_session=1; path=/';
            return localStorage.getItem('tsb-smoke') + ' ' + document.cookie; }"""})
        check("persisted" in text_of(res) and "tsb_session=1" in text_of(res),
              "profile: wrote a localStorage marker and a session cookie", text_of(res)[:160])
        nav = pw.call("browser_navigate", {"url": MARKER_URL})
        check(not nav.get("isError"), "session: left a marker tab open", text_of(nav)[:160])
        return  # the tab and the MCP session are left as they are; the container restarts next

    expect_restore = os.environ.get("TSB_EXPECT_RESTORE", "false") == "true"
    tabs = text_of(pw.call("browser_tabs", {"action": "list"}))
    restored = "tsb-restore-marker" in tabs
    print("      tabs after restart:", " ".join(tabs.split())[:300])
    if expect_restore:
        check(restored, "session restore on: the marker tab is back after the restart", tabs[:200])
    else:
        check(not restored, "session restore off: the browser started without the old tabs", tabs[:200])
    pw.call("browser_navigate", {"url": "https://example.com/"})
    res = text_of(pw.call("browser_evaluate", {"function": "() => localStorage.getItem('tsb-smoke') + ' | ' + document.cookie"}))
    check("persisted" in res, "profile: localStorage marker survived the container restart", res[:160])
    if expect_restore:
        check("tsb_session=1" in res, "session restore on: session cookie survived the restart", res[:160])
    else:
        print("      session cookie after a blank start:", "kept" if "tsb_session=1" in res else "dropped")
    pw.call("browser_navigate", {"url": "about:blank"})
    pw.close()


if __name__ == "__main__":
    {"inside": inside, "outside": outside, "after-restart": after_restart,
     "storage-set": lambda: storage("set"), "storage-get": lambda: storage("get"),
     "dead-tab-open": lambda: dead_tab("open"), "dead-tab-check": lambda: dead_tab("check"),
     "tab-limit": tab_limit}[MODE]()
    failed = [name for ok, name in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed ({MODE})")
    sys.exit(1 if failed else 0)
