#!/usr/bin/env python3
"""Tiny MCP (streamable-HTTP) proxy in front of Playwright MCP.

What it adds, transparently for every client:
  1. `instructions` in the `initialize` result (clients feed this to the model).
  2. A usage note appended to the `browser_tabs` tool description.
  3. Auto-attach: Playwright MCP's `browser_tabs select` fails with "Tab N not found" in a
     session that has not yet run an attaching tool. The shim runs a `browser_tabs list` on
     that session first, so `select` just works.

  4. Session reaper: clients such as Muse open a new MCP session per task and never close it;
     Playwright MCP keeps every session (and its event buffers for the shared tab) forever and
     eventually runs out of heap. The shim DELETEs upstream sessions idle for SESSION_IDLE_SECONDS.
  5. Tab limit (optional, MAX_TABS > 0): agents also leave tabs open, and enough of them exhaust
     the machine's memory. Above the limit the shim closes the least recently used tabs, never
     one a live session is on, and tells the agents what it closed (see "Tab limit" below).

Everything else is streamed through unchanged (SSE tool responses, GET notification
streams, DELETE session end). Standard library only.
"""
import json
import os
import re
import sys
import threading
import time
from http.client import HTTPConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from urllib.request import urlopen

LISTEN_HOST = os.environ.get("LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8932"))
UPSTREAM = urlsplit(os.environ.get("UPSTREAM", "http://127.0.0.1:8931"))
UPSTREAM_HOST_HEADER = os.environ.get("UPSTREAM_HOST_HEADER", "localhost:8931")  # Playwright's allowlist
MCP_PATH = os.environ.get("MCP_PATH", "/mcp")
SESSION_IDLE_SECONDS = int(os.environ.get("SESSION_IDLE_SECONDS", "600"))
REAP_INTERVAL = int(os.environ.get("REAP_INTERVAL", "60"))
MAX_TABS = int(os.environ.get("MAX_TABS") or 0)          # 0 = no limit
CDP_HTTP = os.environ.get("CDP_HTTP", "http://127.0.0.1:9222")
CLOSED_NOTE_SECONDS = 3600   # how long a closure is still worth telling a session about

INSTRUCTIONS = (
    "This is a shared, headed Chromium running on a residential home connection; some sites are "
    "already logged in. Work in a single tab using browser_navigate. If you must switch tabs, call "
    "browser_tabs {action:'list'} before {action:'select'}; the current tab is tracked per session. "
    "Keep each call short (well under 45 seconds): prefer browser_snapshot over screenshots and "
    "avoid long waits. Do not use browser_run_code_unsafe unless the user explicitly asks for it. "
    "If you open extra tabs, close them when you are done."
)
LIMIT_INSTRUCTIONS = (
    f"At most {MAX_TABS} tabs stay open: when there are more, the tabs unused for longest are "
    "closed automatically, never the one you are on. A closed page can be reopened by its URL and "
    "is still signed in."
)
TABS_NOTE = (
    "Note: the current tab is per MCP session. Call {action:'list'} before {action:'select'} in "
    "the same session. Prefer a single tab with browser_navigate."
)

# Headers that must not be copied verbatim between the two legs.
HOP_BY_HOP = {
    "connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
    "proxy-connection", "content-length",
}

_attached: set[str] = set()
_last_seen: dict[str, float] = {}
_lock = threading.Lock()

# Tab limit state (only used when MAX_TABS > 0).
_current: dict[str, str] = {}                 # session -> URL of the tab it is on
_told: dict[str, float] = {}                  # session -> when it was last told about closures
_closed: list[tuple[float, str, str]] = []    # (when, title, URL) of tabs the limit closed
_tab_changed: dict[str, tuple[str, float]] = {}   # tab id -> (URL + title, when that last changed)

# A session's current tab as Playwright MCP reports it in a tool result. The patterns run on the
# raw response, where the result text is a JSON string, so a line ends with a literal "\n".
PAGE_URL = re.compile(rb'- Page URL: ([^\\"]{1,4000})\\n')
CURRENT_TAB = re.compile(rb'\(current\) \[.{0,600}?\]\(([^\\")\s]{1,4000})\)\\n')


def log(msg: str) -> None:
    print(msg, flush=True)


def touch(sid: str | None) -> None:
    if sid:
        with _lock:
            _last_seen[sid] = time.monotonic()


def forget(sid: str | None) -> None:
    if sid:
        with _lock:
            _last_seen.pop(sid, None)
            _attached.discard(sid)
            _current.pop(sid, None)
            _told.pop(sid, None)


def reaper() -> None:
    """Periodically DELETE upstream sessions that have been idle too long."""
    while True:
        time.sleep(REAP_INTERVAL)
        now = time.monotonic()
        with _lock:
            idle = [sid for sid, t in _last_seen.items() if now - t > SESSION_IDLE_SECONDS]
        for sid in idle:
            try:
                conn, resp = upstream("DELETE", MCP_PATH,
                                      {"Mcp-Session-Id": sid, "Host": UPSTREAM_HOST_HEADER,
                                       "Content-Length": "0"}, b"")
                resp.read()
                status = resp.status
                conn.close()
                log(f"reaped idle session {sid[:8]}… (upstream DELETE -> {status})")
            except Exception as exc:  # noqa: BLE001
                log(f"reap failed for session {sid[:8]}…: {exc}")
            forget(sid)
        enforce_tab_limit()


# --- Tab limit ------------------------------------------------------------------------------
def note_current_tab(sid: str | None, data: bytes) -> None:
    """Remember which tab a session is on, from a (piece of a) tool result."""
    if not sid or MAX_TABS <= 0:
        return
    found = PAGE_URL.findall(data) or CURRENT_TAB.findall(data)
    if found:
        with _lock:
            _current[sid] = found[-1].decode("utf-8", "replace")


def enforce_tab_limit() -> None:
    """Close the least recently used tabs above MAX_TABS.

    Never closed: the tab in front, a tab a live session is on, and a tab that was opened or
    navigated within the session idle time. If that leaves nothing to close, nothing is closed.
    """
    if MAX_TABS <= 0:
        return
    try:
        with urlopen(f"{CDP_HTTP}/json/list", timeout=5) as resp:
            pages = [t for t in json.load(resp) if t.get("type") == "page"]   # most recently used first
    except Exception:  # noqa: BLE001  (browser not up, or restarting)
        return
    now = time.monotonic()
    for tab in pages:
        state = f"{tab.get('url')}\n{tab.get('title')}"
        if _tab_changed.get(tab["id"], ("", 0.0))[0] != state:
            _tab_changed[tab["id"]] = (state, now)
    for gone in set(_tab_changed) - {tab["id"] for tab in pages}:
        del _tab_changed[gone]
    excess = len(pages) - MAX_TABS
    if excess <= 0:
        return
    with _lock:
        in_use = set(_current.values())
    closed = []
    for tab in reversed(pages[1:]):
        if len(closed) >= excess:
            break
        if tab.get("url") in in_use or now - _tab_changed[tab["id"]][1] < SESSION_IDLE_SECONDS:
            continue
        try:
            urlopen(f"{CDP_HTTP}/json/close/{tab['id']}", timeout=5).read()
            closed.append(tab)
        except Exception:  # noqa: BLE001
            pass
    if closed:
        with _lock:
            _closed[:] = [c for c in _closed if now - c[0] < CLOSED_NOTE_SECONDS]
            _closed.extend((now, tab.get("title") or "", tab.get("url") or "") for tab in closed)
        log(f"tab limit: {len(pages)} tabs open, limit {MAX_TABS}; closed the {len(closed)} least recently used")


class Note:
    """Text to append to a session's next tool result."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.delivered = False


def closure_note(sid: str | None) -> Note | None:
    """Closures by the tab limit that this session has not been told about yet."""
    if not sid or MAX_TABS <= 0:
        return None
    now = time.monotonic()
    with _lock:
        since = max(_told.get(sid, 0.0), now - CLOSED_NOTE_SECONDS)
        tabs = [(title, url) for when, title, url in _closed if when > since]
    if not tabs:
        return None
    shown = "; ".join(f"[{title[:80]}]({url[:300]})" for title, url in tabs[:8])
    more = f"; and {len(tabs) - 8} more" if len(tabs) > 8 else ""
    return Note(
        f"Note from the browser: more than {MAX_TABS} tabs were open, so the tab limit closed the "
        f"least recently used: {shown}{more}. The tab you are on was not touched. If you still "
        "need a closed page, reopen it with browser_tabs {action:'new', url:'...'}; it is still "
        "signed in.")


def rewrite_rpc(method: str, obj, note: Note | None = None):
    """Modify one JSON-RPC response object in place (initialize, tools/list, noted tools/call)."""
    if not isinstance(obj, dict) or not isinstance(obj.get("result"), dict):
        return obj
    result = obj["result"]
    if method == "initialize":
        extra = f"{INSTRUCTIONS} {LIMIT_INSTRUCTIONS}" if MAX_TABS > 0 else INSTRUCTIONS
        existing = result.get("instructions")
        result["instructions"] = f"{existing}\n\n{extra}" if existing else extra
    elif method == "tools/call":
        if note and isinstance(result.get("content"), list):
            result["content"].append({"type": "text", "text": note.text})
            note.delivered = True
    elif method == "tools/list":
        for tool in result.get("tools", []):
            if isinstance(tool, dict) and tool.get("name") == "browser_tabs":
                tool["description"] = (tool.get("description") or "").rstrip() + " " + TABS_NOTE
    return obj


def rewrite_body(method: str, content_type: str, raw: bytes, note: Note | None = None) -> bytes:
    text = raw.decode("utf-8", "replace")
    if "text/event-stream" in content_type:
        out = []
        for line in text.split("\n"):
            if line.startswith("data:"):
                try:
                    obj = json.loads(line[5:].strip())
                except ValueError:
                    out.append(line)
                    continue
                out.append("data: " + json.dumps(rewrite_rpc(method, obj, note)))
            else:
                out.append(line)
        return "\n".join(out).encode("utf-8")
    if "application/json" in content_type:
        try:
            obj = json.loads(text)
        except ValueError:
            return raw
        return json.dumps(rewrite_rpc(method, obj, note)).encode("utf-8")
    return raw


def upstream(method: str, path: str, headers: dict, body: bytes):
    conn = HTTPConnection(UPSTREAM.hostname, UPSTREAM.port or 80, timeout=600)
    conn.request(method, path, body=body, headers=headers)
    return conn, conn.getresponse()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):  # quiet; we log only what we change
        pass

    def _auto_attach(self, rpc: dict, headers: dict, sid: str | None) -> None:
        params = rpc.get("params") if isinstance(rpc.get("params"), dict) else {}
        name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if not name or not sid:
            return
        is_select = name == "browser_tabs" and args.get("action") == "select"
        is_close = name == "browser_tabs" and args.get("action") == "close"
        with _lock:
            attached = sid in _attached
        if is_select and not attached:
            attach = json.dumps({
                "jsonrpc": "2.0", "id": "shim-attach", "method": "tools/call",
                "params": {"name": "browser_tabs", "arguments": {"action": "list"}},
            }).encode("utf-8")
            h = dict(headers)
            h["Content-Length"] = str(len(attach))
            try:
                conn, resp = upstream("POST", self.path, h, attach)
                resp.read()
                conn.close()
                log(f"auto-attach: ran browser_tabs list for session {sid[:8]}… before select")
            except Exception as exc:  # noqa: BLE001
                log(f"auto-attach failed for session {sid[:8]}…: {exc}")
        # After a select (auto-attached or not) or any other tool, the session is attached.
        # `close` alone does not attach, so leave it out.
        if not is_close:
            with _lock:
                _attached.add(sid)

    def _proxy(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        rpc = None
        if self.command == "POST" and body:
            try:
                rpc = json.loads(body)
            except ValueError:
                rpc = None
        method = rpc.get("method") if isinstance(rpc, dict) else None
        sid = self.headers.get("Mcp-Session-Id")

        fwd = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        fwd["Content-Length"] = str(len(body))

        if method == "tools/call" and isinstance(rpc, dict):
            self._auto_attach(rpc, fwd, sid)

        try:
            conn, resp = upstream(self.command, self.path, fwd, body)
        except Exception as exc:  # noqa: BLE001
            self.send_error(502, f"upstream unavailable: {exc}")
            return

        new_sid = resp.getheader("Mcp-Session-Id")
        if self.command == "DELETE":
            forget(sid)
        else:
            touch(sid or new_sid)

        try:
            ctype = resp.getheader("Content-Type", "") or ""
            out_headers = [(k, v) for k, v in resp.getheaders() if k.lower() not in HOP_BY_HOP]
            self.send_response(resp.status)
            for k, v in out_headers:
                self.send_header(k, v)

            if method in ("initialize", "tools/list") and resp.status == 200:
                data = rewrite_body(method, ctype, resp.read())
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                log(f"rewrote {method} response for session {(resp.getheader('Mcp-Session-Id') or sid or '-')[:8]}…")
                return

            note = closure_note(sid) if method == "tools/call" and resp.status == 200 else None
            if note:
                # Rare path: buffer this one result to append the note about closed tabs.
                raw = resp.read()
                note_current_tab(sid, raw)
                data = rewrite_body(method, ctype, raw, note)
                if note.delivered:
                    with _lock:
                        _told[sid] = time.monotonic()
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            track = method == "tools/call" and MAX_TABS > 0
            tail = b""
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if track:
                    note_current_tab(sid, tail + chunk)
                    tail = chunk[-4096:]
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # client went away
        except (IncompleteRead, ConnectionError, OSError) as exc:
            # Upstream died mid-response (e.g. Playwright MCP crashed). Headers are already
            # sent, so the client sees a truncated stream; log once instead of a traceback.
            log(f"upstream stream ended early for {method or self.command}: {exc}")
        finally:
            conn.close()

    do_GET = do_POST = do_DELETE = do_PUT = do_HEAD = do_OPTIONS = _proxy


def main() -> None:
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    threading.Thread(target=reaper, name="reaper", daemon=True).start()
    log(f"mcp-shim listening on http://{LISTEN_HOST}:{LISTEN_PORT} -> {UPSTREAM.geturl()} "
        f"(reaping sessions idle > {SESSION_IDLE_SECONDS}s every {REAP_INTERVAL}s; "
        + (f"tab limit {MAX_TABS})" if MAX_TABS > 0 else "no tab limit)"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
