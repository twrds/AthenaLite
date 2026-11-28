"""A stand-in MCP server, for the tests and for trying Connections by hand.

    python tests/fake_mcp_server.py                     stdio (add it as a command)
    python tests/fake_mcp_server.py --http 8931         a link: http://127.0.0.1:8931/mcp
    python tests/fake_mcp_server.py --http 8931 --key test-key-123

It speaks JSON-RPC 2.0 as MCP does: initialize, notifications/initialized,
tools/list (two pages) and tools/call. Its tools:

    echo        says back what it was given (marked read-only)
    add_note    "saves" a note, in memory (not read-only, so it asks first)
    check_env   says whether API_KEY and HTTPS_PROXY are set, never their values
    fetch_url   fetches a page with urllib, which uses the proxy variables
    fail        answers with an error result
    sleep       waits a number of seconds

Over HTTP, tools/call answers as an event stream and sends a `ping` request
first; `GET /stats` says what it heard. On this computer only; it never
contacts anything unless fetch_url is called.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TOOLS = [
    {"name": "echo", "title": "Echo", "description": "Say back the text it is given.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "add_note", "description": "Save a note with a title and a body.",
     "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}}, "required": ["title"]}},
    {"name": "check_env", "description": "Say which settings the server was started with.",
     "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}},
    {"name": "fetch_url", "description": "Fetch a web page and say its status.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "fail", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "sleep", "description": "Wait some seconds.",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}}, "annotations": {"readOnlyHint": True}},
]

NOTES: list[dict[str, str]] = []


def text_result(text: str, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "echo":
        return text_result(f"echo: {args.get('text', '')}")
    if name == "add_note":
        NOTES.append({"title": str(args.get("title") or ""), "body": str(args.get("body") or "")})
        return text_result(f"Saved the note \"{args.get('title')}\". {len(NOTES)} notes now.")
    if name == "check_env":
        return text_result(json.dumps({"API_KEY": bool(os.environ.get("API_KEY")),
                                       "API_KEY_LENGTH": len(os.environ.get("API_KEY", "")),
                                       "HTTPS_PROXY": bool(os.environ.get("HTTPS_PROXY")),
                                       "EXTRA": os.environ.get("FAKE_EXTRA", "")}))
    if name == "fetch_url":
        try:
            with urllib.request.urlopen(str(args.get("url")), timeout=10) as response:  # noqa: S310  a test helper
                return text_result(f"HTTP {response.status}, {len(response.read())} bytes")
        except Exception as exc:  # noqa: BLE001
            return text_result(f"Could not fetch: {exc}", True)
    if name == "fail":
        return text_result("Something went wrong on purpose.", True)
    if name == "sleep":
        time.sleep(float(args.get("seconds") or 1))
        return text_result("Done waiting.")
    raise LookupError(name)


def handle(message: dict[str, Any]) -> dict[str, Any] | None:
    """One JSON-RPC message in, the answer out (None for a notification)."""
    method = message.get("method")
    key = message.get("id")
    if key is None:
        return None
    params = message.get("params") or {}
    try:
        if method == "initialize":
            result: dict[str, Any] = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                                      "capabilities": {"tools": {"listChanged": False}},
                                      "serverInfo": {"name": "fake-mcp", "version": "1.0"},
                                      "instructions": "A stand-in server for tests."}
        elif method == "tools/list":
            if params.get("cursor") == "page2":
                result = {"tools": TOOLS[2:]}
            else:
                result = {"tools": TOOLS[:2], "nextCursor": "page2"}
        elif method == "tools/call":
            result = call_tool(str(params.get("name")), params.get("arguments") or {})
        elif method == "ping":
            result = {}
        else:
            return {"jsonrpc": "2.0", "id": key, "error": {"code": -32601, "message": f"No method {method}"}}
    except LookupError:
        return {"jsonrpc": "2.0", "id": key, "error": {"code": -32602, "message": f"Unknown tool {params.get('name')}"}}
    return {"jsonrpc": "2.0", "id": key, "result": result}


def serve_stdio() -> None:
    sys.stderr.write("fake-mcp ready\n")
    sys.stderr.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        answer = handle(message)
        if answer is not None:
            sys.stdout.write(json.dumps(answer) + "\n")
            sys.stdout.flush()


class HttpState:
    def __init__(self, key: str = "") -> None:
        self.key = key
        self.sessions: set[str] = set()
        self.heard: list[dict[str, Any]] = []
        self.pongs = 0
        self.lock = threading.Lock()


def make_handler(state: HttpState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_: Any) -> None:
            pass

        def _send(self, status: int, body: bytes = b"", ctype: str = "application/json", extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/stats":
                with state.lock:
                    body = json.dumps({"heard": state.heard, "pongs": state.pongs, "sessions": len(state.sessions), "notes": NOTES}).encode()
                self._send(200, body)
                return
            self._send(405, b"")

        def do_DELETE(self) -> None:
            sid = self.headers.get("Mcp-Session-Id", "")
            with state.lock:
                state.sessions.discard(sid)
            self._send(200, b"")

        def do_POST(self) -> None:
            if not self.path.startswith("/mcp"):
                self._send(404, b'{"error": "not here"}')
                return
            if state.key and self.headers.get("Authorization", "") != f"Bearer {state.key}":
                self._send(401, b'{"error": "a key is needed"}')
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                message = json.loads(self.rfile.read(length) or b"null")
            except ValueError:
                self._send(400, b"")
                return
            if not isinstance(message, dict):
                self._send(400, b"")
                return
            with state.lock:
                state.heard.append({"method": message.get("method"), "session": self.headers.get("Mcp-Session-Id", ""),
                                    "protocol": self.headers.get("MCP-Protocol-Version", "")})
            if "method" not in message:
                # An answer to our ping.
                with state.lock:
                    state.pongs += 1 if message.get("result") == {} else 0
                self._send(202)
                return
            sid = self.headers.get("Mcp-Session-Id", "")
            if message.get("method") == "initialize":
                sid = uuid.uuid4().hex
                with state.lock:
                    state.sessions.add(sid)
                answer = handle(message)
                self._send(200, json.dumps(answer).encode(), extra={"Mcp-Session-Id": sid})
                return
            with state.lock:
                known = sid in state.sessions
            if not known:
                self._send(404, b'{"error": "no such session"}')
                return
            answer = handle(message)
            if answer is None:
                self._send(202)
                return
            if message.get("method") == "tools/call":
                ping = {"jsonrpc": "2.0", "id": "srv-1", "method": "ping"}
                note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}}
                frames = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in (ping, note, answer))
                self._send(200, frames.encode(), ctype="text/event-stream")
                return
            self._send(200, json.dumps(answer).encode())

    return Handler


def start_http(port: int = 0, key: str = "") -> tuple[ThreadingHTTPServer, HttpState]:
    state = HttpState(key)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    server.handle_error = lambda *_: None  # a client that hangs up early is not news
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def main() -> None:
    parser = argparse.ArgumentParser(description="A stand-in MCP server")
    parser.add_argument("--http", type=int, help="serve a link on this port instead of stdio")
    parser.add_argument("--key", default="", help="a key the link wants as a Bearer token")
    args = parser.parse_args()
    if args.http is None:
        serve_stdio()
        return
    server, _ = start_http(args.http, args.key)
    print(f"fake MCP link on http://127.0.0.1:{server.server_address[1]}/mcp")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
