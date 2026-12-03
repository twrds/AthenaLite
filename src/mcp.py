"""A small Model Context Protocol client, with no dependencies beyond httpx.

MCP is JSON-RPC 2.0. A session starts with `initialize`, then the
`notifications/initialized` notification; after that `tools/list` gives the
tools and `tools/call` runs one. Two transports:

    StdioTransport  a program on this computer. One JSON message per line on
                    its stdin and stdout; what it writes to stderr is kept
                    for the error message.
    HttpTransport   a link (streamable HTTP). Every message is a POST; the
                    answer is JSON or an event stream (SSE) that carries it.
                    The session id the server gives on `initialize` is sent
                    back on every later request.

Everything here is synchronous and thread-safe, so a call can come from any
event loop (chat, agent runs) through `asyncio.to_thread`. A stdio server may
answer requests in any order; answers are matched by id.

Limits: one message at most `MAX_MESSAGE` bytes, at most `MAX_TOOLS` tools.
Requests the server sends back (`ping`) get an answer; others are refused,
since this client offers no sampling or roots. HTTP requests are checked by
the network guard first and never follow a redirect.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

import httpx

from core import config, netlog
from core.egress import Guard, assert_allowed
from core.exceptions import AthenaError

PROTOCOL_VERSION = "2025-06-18"
CONNECT_TIMEOUT = 60.0
CALL_TIMEOUT = 120.0
MAX_MESSAGE = 4_000_000
MAX_TOOLS = 200
STDERR_KEEP = 4_000
RESULT_LIMIT = 12_000


class McpError(AthenaError):
    kind = "connection"
    status_code = 502


class NeedsKey(McpError):
    """The server wants a key or token, or refused the one it was given."""

    status_code = 401


class SessionGone(McpError):
    """The server forgot the session (HTTP 404 on a session id): start again."""


class RpcError(McpError):
    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


def _rpc_error(error: Any) -> RpcError:
    if not isinstance(error, dict):
        return RpcError("The server answered with an error.")
    message = str(error.get("message") or "The server answered with an error.")[:500]
    return RpcError(message, int(error.get("code") or 0))


# Stdio: a program on this computer.


class StdioTransport:
    """Runs `argv` and speaks JSON-RPC over its stdin and stdout."""

    def __init__(self, argv: list[str], *, env: dict[str, str] | None = None, cwd: str | None = None) -> None:
        if not argv:
            raise McpError("There is no command to run.")
        self.argv = list(argv)
        self.env = env
        self.cwd = cwd
        self.process: subprocess.Popen[bytes] | None = None
        self._pending: dict[int, Future] = {}
        self._next = 0
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stderr: deque[str] = deque(maxlen=200)
        self._closed = False

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None and not self._closed

    def start(self) -> None:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            self.process = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            env=self.env, cwd=self.cwd, bufsize=0, **kwargs)
        except FileNotFoundError as exc:
            raise McpError(f"{self.argv[0]} was not found on this computer.") from exc
        except OSError as exc:
            raise McpError(f"Could not start {self.argv[0]}: {exc.strerror or exc}") from exc
        threading.Thread(target=self._read, name="mcp-stdout", daemon=True).start()
        threading.Thread(target=self._read_errors, name="mcp-stderr", daemon=True).start()

    def last_words(self) -> str:
        """The last line the program wrote to stderr, for an error message."""
        lines = [line for line in self._stderr if line.strip()]
        return lines[-1].strip()[:300] if lines else ""

    def _read_errors(self) -> None:
        stream = self.process.stderr if self.process else None
        if stream is None:
            return
        for raw in iter(lambda: stream.readline(STDERR_KEEP), b""):
            self._stderr.append(raw.decode("utf-8", errors="replace").rstrip("\n"))

    def _read(self) -> None:
        stream = self.process.stdout if self.process else None
        if stream is None:
            return
        while True:
            raw = stream.readline(MAX_MESSAGE + 1)
            if not raw:
                break
            if len(raw) > MAX_MESSAGE and not raw.endswith(b"\n"):
                # Too big: skip the rest of the line and fail what waits.
                while raw and not raw.endswith(b"\n"):
                    raw = stream.readline(MAX_MESSAGE + 1)
                self._fail_all(McpError("The server sent a message that is too big."))
                continue
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                message = json.loads(text)
            except ValueError:
                continue  # a program printing a banner on stdout
            for item in message if isinstance(message, list) else [message]:
                if isinstance(item, dict):
                    self._dispatch(item)
        why = self.last_words()
        self._fail_all(McpError(f"The server stopped{': ' + why if why else '.'}"))

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "method" in message:
            if "id" in message:
                self._answer_server(message)
            return
        try:
            key = int(message.get("id"))
        except (TypeError, ValueError):
            return
        with self._lock:
            future = self._pending.pop(key, None)
        if future is None or future.done():
            return
        if "error" in message:
            future.set_exception(_rpc_error(message["error"]))
        else:
            future.set_result(message.get("result") if isinstance(message.get("result"), dict) else {})

    def _answer_server(self, message: dict[str, Any]) -> None:
        if message.get("method") == "ping":
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"], "result": {}}
        else:
            reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "Not offered by this client."}}
        try:
            self._send(reply)
        except McpError:
            pass

    def _fail_all(self, error: Exception) -> None:
        with self._lock:
            waiting = list(self._pending.values())
            self._pending.clear()
        for future in waiting:
            if not future.done():
                future.set_exception(error)

    def _send(self, message: dict[str, Any]) -> None:
        if not self.alive or self.process is None or self.process.stdin is None:
            raise McpError(f"The server is not running{': ' + self.last_words() if self.last_words() else '.'}")
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                self.process.stdin.write(data)
                self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise McpError(f"The server stopped{': ' + self.last_words() if self.last_words() else '.'}") from exc

    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = CALL_TIMEOUT) -> dict[str, Any]:
        with self._lock:
            self._next += 1
            key = self._next
            future: Future = Future()
            self._pending[key] = future
        try:
            self._send({"jsonrpc": "2.0", "id": key, "method": method, "params": params or {}})
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            with self._lock:
                self._pending.pop(key, None)
            try:
                self.notify("notifications/cancelled", {"requestId": key, "reason": "timed out"})
            except McpError:
                pass
            raise McpError(f"The server did not answer in {int(timeout)} seconds.") from exc
        finally:
            with self._lock:
                self._pending.pop(key, None)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params
        self._send(message)

    def close(self) -> None:
        self._closed = True
        process = self.process
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            try:
                process.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                _terminate(process)
        self._fail_all(McpError("The server was stopped."))


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """Stop the program and what it started (npx starts node, uvx starts python)."""
    try:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass
    try:
        process.wait(timeout=3)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "nt":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


# Streamable HTTP: a link.


class HttpTransport:
    """POSTs each message to `url`. Thread-safe; a new client per request, so
    nothing is tied to one event loop."""

    def __init__(self, url: str, *, headers: dict[str, str] | None = None, guard: Guard | None = None,
                 purpose: str = "connection", transport: httpx.BaseTransport | None = None,
                 timeout: float = CALL_TIMEOUT) -> None:
        self.url = url
        self.headers = dict(headers or {})
        self.guard = guard or Guard()
        self.purpose = purpose
        self.transport = transport
        self.timeout = timeout
        self.session_id: str | None = None
        self.protocol: str | None = None
        self._next = 0
        self._lock = threading.Lock()
        self.alive = True

    def start(self) -> None:
        assert_allowed(self.url, self.guard)

    def _headers(self) -> dict[str, str]:
        out = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "User-Agent": f"ProjectAthena/{config.VERSION}", **self.headers}
        if self.session_id:
            out["Mcp-Session-Id"] = self.session_id
        if self.protocol:
            out["MCP-Protocol-Version"] = self.protocol
        return out

    def _client(self, timeout: float) -> httpx.Client:
        return httpx.Client(trust_env=False, follow_redirects=False, transport=self.transport,
                            timeout=httpx.Timeout(timeout, connect=10.0))

    def request(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = CALL_TIMEOUT) -> dict[str, Any]:
        with self._lock:
            self._next += 1
            key = self._next
        message = {"jsonrpc": "2.0", "id": key, "method": method, "params": params or {}}
        return self._post(message, key, timeout)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params
        self._post(message, None, 15.0)

    def _post(self, message: dict[str, Any], key: int | None, timeout: float) -> dict[str, Any]:
        assert_allowed(self.url, self.guard)
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        with netlog.purpose(self.purpose), self._client(timeout) as client:
            try:
                with client.stream("POST", self.url, content=body, headers=self._headers()) as response:
                    self._check(response)
                    if message.get("method") == "initialize":
                        sid = response.headers.get("mcp-session-id")
                        self.session_id = sid.strip() if sid and len(sid) < 500 else None
                    if key is None:
                        return {}
                    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if mime == "text/event-stream":
                        return self._from_stream(response, key, client)
                    if mime in ("application/json", "") or mime.endswith("+json"):
                        return self._from_json(_read_capped(response), key)
                    raise McpError("The link did not answer as an MCP server.")
            except httpx.TimeoutException as exc:
                raise McpError(f"The server did not answer in {int(timeout)} seconds.") from exc
            except httpx.HTTPError as exc:
                raise McpError(f"Could not reach {httpx.URL(self.url).host}.") from exc

    def _check(self, response: httpx.Response) -> None:
        status = response.status_code
        if status in (401, 403):
            raise NeedsKey("The server wants a key or token." if status == 401 else "The server refused the key or token.")
        if status == 404 and self.session_id:
            self.session_id = None
            raise SessionGone("The server ended the session.")
        if status in (301, 302, 303, 307, 308):
            where = response.headers.get("location", "")
            raise McpError(f"The server moved{f' to {where[:200]}' if where else ''}. Add the new link instead.")
        if status == 405:
            raise McpError("This link does not take MCP messages. Older servers that only use SSE are not supported.")
        if status >= 400:
            raise McpError(f"The server answered HTTP {status}.")

    def _from_json(self, raw: bytes, key: int) -> dict[str, Any]:
        try:
            data = json.loads(raw.decode("utf-8", errors="replace") or "null")
        except ValueError as exc:
            raise McpError("The link did not answer as an MCP server.") from exc
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("id") == key and ("result" in item or "error" in item):
                if "error" in item:
                    raise _rpc_error(item["error"])
                return item.get("result") if isinstance(item.get("result"), dict) else {}
        raise McpError("The link did not answer as an MCP server.")

    def _from_stream(self, response: httpx.Response, key: int, client: httpx.Client) -> dict[str, Any]:
        """Read events until the one that answers `key`."""
        size = 0
        data: list[str] = []
        for line in response.iter_lines():
            size += len(line) + 1
            if size > MAX_MESSAGE:
                raise McpError("The server sent a message that is too big.")
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
                continue
            if line.strip() or not data:
                continue
            text, data = "\n".join(data), []
            try:
                event = json.loads(text)
            except ValueError:
                continue
            for item in event if isinstance(event, list) else [event]:
                if not isinstance(item, dict):
                    continue
                if "method" in item and "id" in item:
                    self._answer_server(item, client)
                elif item.get("id") == key and ("result" in item or "error" in item):
                    if "error" in item:
                        raise _rpc_error(item["error"])
                    return item.get("result") if isinstance(item.get("result"), dict) else {}
        if data:
            return self._from_json("\n".join(data).encode(), key)
        raise McpError("The server closed the stream without an answer.")

    def _answer_server(self, message: dict[str, Any], client: httpx.Client) -> None:
        if message.get("method") == "ping":
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"], "result": {}}
        else:
            reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "Not offered by this client."}}
        try:
            client.post(self.url, content=json.dumps(reply).encode(), headers=self._headers())
        except httpx.HTTPError:
            pass

    def close(self) -> None:
        """End the session on the server, when it gave one. Best effort."""
        self.alive = False
        if not self.session_id:
            return
        try:
            assert_allowed(self.url, self.guard)
            with netlog.purpose(self.purpose), self._client(5.0) as client:
                client.delete(self.url, headers=self._headers())
        except (AthenaError, httpx.HTTPError):
            pass
        self.session_id = None


def _read_capped(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > MAX_MESSAGE:
            raise McpError("The server sent a message that is too big.")
        chunks.append(chunk)
    return b"".join(chunks)


# The client.


class Client:
    """One session with one server, over either transport."""

    def __init__(self, transport: StdioTransport | HttpTransport) -> None:
        self.transport = transport
        self.server: dict[str, Any] = {}
        self.instructions = ""

    def open(self, *, timeout: float = CONNECT_TIMEOUT) -> Client:
        self.transport.start()
        try:
            self._initialize(timeout)
        except SessionGone:
            self._initialize(timeout)
        except BaseException:
            self.close()
            raise
        return self

    def _initialize(self, timeout: float) -> None:
        result = self.transport.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "Project Athena", "version": config.VERSION},
        }, timeout=timeout)
        if not isinstance(result.get("capabilities"), dict) and "protocolVersion" not in result:
            raise McpError("The server did not answer as an MCP server.")
        self.server = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
        self.instructions = str(result.get("instructions") or "")[:2000]
        if isinstance(self.transport, HttpTransport):
            self.transport.protocol = str(result.get("protocolVersion") or PROTOCOL_VERSION)[:40]
        self.transport.notify("notifications/initialized")

    def _again(self, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """An HTTP server that forgot the session gets a new one, once."""
        try:
            return call()
        except SessionGone:
            self._initialize(CONNECT_TIMEOUT)
            return call()

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _page in range(20):
            params = {"cursor": cursor} if cursor else {}
            result = self._again(lambda p=params: self.transport.request("tools/list", p, timeout=CONNECT_TIMEOUT))
            for item in result.get("tools") or []:
                tool = clean_tool(item)
                if tool is not None and all(t["name"] != tool["name"] for t in tools):
                    tools.append(tool)
                if len(tools) >= MAX_TOOLS:
                    return tools
            cursor = result.get("nextCursor")
            if not cursor or not isinstance(cursor, str):
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None, *, timeout: float = CALL_TIMEOUT) -> dict[str, Any]:
        params = {"name": name, "arguments": arguments if isinstance(arguments, dict) else {}}
        return self._again(lambda: self.transport.request("tools/call", params, timeout=timeout))

    def close(self) -> None:
        self.transport.close()

    @property
    def alive(self) -> bool:
        return bool(self.transport.alive)


def clean_tool(item: Any) -> dict[str, Any] | None:
    """A tool as the server described it, cut to what is used and sized."""
    if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
        return None
    schema = item.get("inputSchema") if isinstance(item.get("inputSchema"), dict) else {}
    if schema.get("type") != "object":
        schema = {"type": "object", "properties": schema.get("properties") if isinstance(schema.get("properties"), dict) else {}}
    if len(json.dumps(schema)) > 20_000:
        schema = {"type": "object", "properties": {}}
    annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
    return {
        "name": item["name"].strip()[:128],
        "title": str(item.get("title") or annotations.get("title") or "")[:120],
        "description": str(item.get("description") or "")[:1500],
        "inputSchema": schema,
        "readOnly": annotations.get("readOnlyHint") is True,
    }


def result_text(result: dict[str, Any], limit: int = RESULT_LIMIT) -> tuple[str, bool]:
    """A tools/call result as text for the model, and whether it is an error."""
    parts: list[str] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text") or ""))
        elif kind == "image":
            parts.append(f"[an image, {item.get('mimeType') or 'unknown type'}]")
        elif kind == "audio":
            parts.append(f"[a sound, {item.get('mimeType') or 'unknown type'}]")
        elif kind == "resource_link":
            parts.append(f"[link: {item.get('name') or ''} {item.get('uri') or ''}]".replace("  ", " "))
        elif kind == "resource":
            resource = item.get("resource") if isinstance(item.get("resource"), dict) else {}
            parts.append(str(resource.get("text")) if resource.get("text") else f"[file: {resource.get('uri') or ''}]")
    if not any(p.strip() for p in parts) and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n\n".join(p for p in parts if p) or "(no output)"
    if len(text) > limit:
        text = text[:limit] + f"\n[cut at {limit} characters]"
    return text, result.get("isError") is True


def base_env() -> dict[str, str]:
    """What a command server gets from this computer's environment: enough to
    find programs and its own caches, nothing else (no keys, no tokens)."""
    names = ["PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TERM", "SHELL"]
    if os.name == "nt":
        names += ["SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                  "TEMP", "TMP", "PROGRAMFILES", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "HOMEDRIVE", "HOMEPATH"]
    env = {name: os.environ[name] for name in names if os.environ.get(name)}
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.platform == "darwin" and "/opt/homebrew/bin" not in env.get("PATH", ""):
        # A Mac app started from the Dock has a short PATH; Homebrew's npx and uvx live here.
        env["PATH"] = os.pathsep.join(p for p in (env.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin") if p)
    return env


def wait_until(check: Callable[[], bool], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return check()
