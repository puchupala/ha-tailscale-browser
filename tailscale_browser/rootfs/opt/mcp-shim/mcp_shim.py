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

Everything else is streamed through unchanged (SSE tool responses, GET notification
streams, DELETE session end). Standard library only.
"""
import json
import os
import sys
import threading
import time
from http.client import HTTPConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LISTEN_HOST = os.environ.get("LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8932"))
UPSTREAM = urlsplit(os.environ.get("UPSTREAM", "http://127.0.0.1:8931"))
UPSTREAM_HOST_HEADER = os.environ.get("UPSTREAM_HOST_HEADER", "localhost:8931")  # Playwright's allowlist
MCP_PATH = os.environ.get("MCP_PATH", "/mcp")
SESSION_IDLE_SECONDS = int(os.environ.get("SESSION_IDLE_SECONDS", "600"))
REAP_INTERVAL = int(os.environ.get("REAP_INTERVAL", "60"))

INSTRUCTIONS = (
    "This is a shared, headed Chromium running on a residential home connection; some sites are "
    "already logged in. Work in a single tab using browser_navigate. If you must switch tabs, call "
    "browser_tabs {action:'list'} before {action:'select'}; the current tab is tracked per session. "
    "Keep each call short (well under 45 seconds): prefer browser_snapshot over screenshots and "
    "avoid long waits. Do not use browser_run_code_unsafe unless the user explicitly asks for it."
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


def rewrite_rpc(method: str, obj):
    """Modify one JSON-RPC response object in place for initialize / tools/list."""
    if not isinstance(obj, dict) or not isinstance(obj.get("result"), dict):
        return obj
    result = obj["result"]
    if method == "initialize":
        existing = result.get("instructions")
        result["instructions"] = f"{existing}\n\n{INSTRUCTIONS}" if existing else INSTRUCTIONS
    elif method == "tools/list":
        for tool in result.get("tools", []):
            if isinstance(tool, dict) and tool.get("name") == "browser_tabs":
                tool["description"] = (tool.get("description") or "").rstrip() + " " + TABS_NOTE
    return obj


def rewrite_body(method: str, content_type: str, raw: bytes) -> bytes:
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
                out.append("data: " + json.dumps(rewrite_rpc(method, obj)))
            else:
                out.append(line)
        return "\n".join(out).encode("utf-8")
    if "application/json" in content_type:
        try:
            obj = json.loads(text)
        except ValueError:
            return raw
        return json.dumps(rewrite_rpc(method, obj)).encode("utf-8")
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

            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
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
        f"(reaping sessions idle > {SESSION_IDLE_SECONDS}s every {REAP_INTERVAL}s)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
