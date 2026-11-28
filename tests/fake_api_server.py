"""A stand-in REST API, for the tests and for trying an API connection by hand.

    python tests/fake_api_server.py --port 8933 [--key test-key-123]

Add http://127.0.0.1:8933/v1 in Settings, Connections. It keeps a list of
items in memory:

    GET  /v1/              a short welcome (what the connection check reads)
    GET  /v1/items         the items          POST /v1/items   add one {"name"}
    GET  /v1/items/<id>    one item           DELETE /v1/items/<id>
    GET  /v1/auth          whether a key came, and how (never the key itself)
    GET  /v1/moved         a redirect to another host
    GET  /v1/big           two megabytes
    GET  /secret           outside /v1, for the tests that try to leave it

With --key every /v1 request needs `Authorization: Bearer <key>`.
On this computer only.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class ApiState:
    def __init__(self, key: str = "") -> None:
        self.key = key
        self.items: list[dict[str, Any]] = [{"id": 1, "name": "First item"}, {"id": 2, "name": "Second item"}]
        self.seen: list[dict[str, Any]] = []
        self.lock = threading.Lock()


def make_handler(state: ApiState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_: Any) -> None:
            pass

        def _json(self, status: int, value: Any, extra: dict[str, str] | None = None) -> None:
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            path, _, query = self.path.partition("?")
            with state.lock:
                state.seen.append({"method": method, "path": path, "query": query, "auth": bool(self.headers.get("Authorization")),
                                   "xkey": bool(self.headers.get("X-Api-Key")), "body": raw.decode("utf-8", "replace")})
            if path == "/secret":
                self._json(200, {"secret": "you should not see this"})
                return
            if not path.startswith("/v1"):
                self._json(404, {"error": "not here"})
                return
            if state.key and self.headers.get("Authorization") != f"Bearer {state.key}" and self.headers.get("X-Api-Key") != state.key:
                self._json(401, {"error": "a key is needed"})
                return
            rest = path[3:].strip("/")
            if rest == "" and method == "GET":
                self._json(200, {"hello": "fake api", "items": len(state.items)})
            elif rest == "items" and method == "GET":
                self._json(200, {"items": state.items, "query": query})
            elif rest == "items" and method == "POST":
                try:
                    data = json.loads(raw or b"{}")
                except ValueError:
                    self._json(400, {"error": "send JSON"})
                    return
                item = {"id": max([i["id"] for i in state.items] or [0]) + 1, "name": str(data.get("name") or "")}
                state.items.append(item)
                self._json(201, item)
            elif rest.startswith("items/") and method in ("GET", "DELETE"):
                key = rest.split("/", 1)[1]
                found = next((i for i in state.items if str(i["id"]) == key), None)
                if found is None:
                    self._json(404, {"error": "no such item"})
                elif method == "DELETE":
                    state.items.remove(found)
                    self._json(200, {"deleted": found["id"]})
                else:
                    self._json(200, found)
            elif rest == "auth":
                self._json(200, {"authorization": bool(self.headers.get("Authorization")), "x_api_key": bool(self.headers.get("X-Api-Key")),
                                 "bearer": (self.headers.get("Authorization") or "").startswith("Bearer ")})
            elif rest == "moved":
                self._json(302, {"moved": True}, {"Location": "http://elsewhere.example/v1/items"})
            elif rest == "big":
                body = b"x" * 2_000_000
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json(404, {"error": "no such path"})

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

        def do_DELETE(self) -> None:
            self._serve("DELETE")

        def do_PUT(self) -> None:
            self._serve("PUT")

        def do_PATCH(self) -> None:
            self._serve("PATCH")

    return Handler


def start(port: int = 0, key: str = "") -> tuple[ThreadingHTTPServer, ApiState]:
    state = ApiState(key)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    server.handle_error = lambda *_: None  # a client that hangs up early is not news
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def main() -> None:
    parser = argparse.ArgumentParser(description="A stand-in REST API")
    parser.add_argument("--port", type=int, default=8933)
    parser.add_argument("--key", default="")
    args = parser.parse_args()
    server, _ = start(args.port, args.key)
    print(f"fake API on http://127.0.0.1:{server.server_address[1]}/v1")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
