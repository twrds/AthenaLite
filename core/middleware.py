"""Security middleware.

Three guards on every request:

- **Security headers.** The Content-Security-Policy means injected script in
  model output cannot run and injected markup cannot load anything from
  another origin. No CDN, no exception for one.
- **Host check.** Only requests addressed to this computer by name
  (127.0.0.1, localhost, ::1) are served, and, while remote access is on
  (src/remote.py), this computer's tailnet names. A web page that points its
  own domain at 127.0.0.1 (DNS rebinding) sends its own name as Host and is
  refused, so it cannot read anything.
- **Devices.** A request through the tailnet (its Host is a tailnet name, or
  `tailscale serve` marked it as passed on) needs a device key (src/devices.py),
  except for the page itself and signing in. A browser sends the key as a
  cookie; the phone app sends it as `Authorization: Bearer`. Things that change this computer
  (model servers, Docker, folders, the Claude Desktop extension, updates,
  remote access and the device list) can only be changed on it.
- **Origin check.** A write (POST, PUT, PATCH, DELETE) sent by another web
  page is refused. Project Athena has no login on this computer, so without
  this, any open tab could change a setting.

Plain ASGI rather than `BaseHTTPMiddleware`, so streamed responses pass
through untouched.
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

from src import devices, remote

CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "font-src 'self' data:",
        "img-src 'self' data: blob:",
        "media-src 'self' data: blob:",
        "connect-src 'self'",
        "object-src 'none'",
        "frame-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ]
)

_SECURITY_HEADERS = (
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"geolocation=(), microphone=(), camera=(), payment=(), usb=()"),
)

LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1", "tauri.localhost"})
TAURI_ORIGINS = frozenset({"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"})
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: Headers `tailscale serve` adds to what it passes on.
_PASSED_ON = ("x-forwarded-for", "tailscale-user-login", "tailscale-user-name")

#: What a device reaches before it is signed in: the page itself and signing in.
OPEN_PAGES = ("/", "/favicon.ico", "/manifest.webmanifest", "/api/session", "/api/health", "/api/version")
OPEN_PREFIXES = ("/static/",)
SIGN_IN = "/api/devices/signin"
#: Never through the tailnet: Claude Desktop's own endpoint and the extension with its key.
NEVER_REMOTE = ("/mcp", "/api/claude/extension", "/api/claude/config", "/api/claude/reset-key", "/api/claude/build",
                "/api/claude/install")
#: Changes to this computer: only on it. GET still works, so the settings show.
HOST_ONLY_WRITES = ("/api/remote", "/api/devices", "/api/endpoints", "/api/setup", "/api/claude", "/api/updates/apply",
                    "/api/chat/files/open", "/api/chat/files/reveal", "/api/connections", "/api/schedules/python/fetch",
                    "/api/background")
#: Writes a signed-in device may still make under those.
DEVICE_WRITES = (SIGN_IN, "/api/devices/signout", "/api/claude/proposals")


def _headers(scope: dict[str, Any]) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def _hostname(host_header: str) -> str:
    value = host_header.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _is_app_page(scope: dict[str, Any]) -> bool:
    """`GET /api/apps/<name>/page` and `GET /api/chat/answer-frame`: the only responses with a policy of their own."""
    path = str(scope.get("path") or "")
    if scope.get("method", "GET").upper() != "GET":
        return False
    return path == "/api/chat/answer-frame" or (path.startswith("/api/apps/") and path.endswith("/page") and path.count("/") == 4)


def allowed_origins(port: int) -> set[str]:
    return {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}", *TAURI_ORIGINS, *remote.origins()}


def passed_on(headers: dict[str, str]) -> bool:
    """`tailscale serve` passed this request on from the tailnet."""
    return any(name in headers for name in _PASSED_ON)


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes)


def _cookie(headers: dict[str, str], name: str) -> str:
    for part in (headers.get("cookie") or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value.strip()
    return ""


def device_key(headers: dict[str, str]) -> str:
    """The device key a request carries: `Authorization: Bearer` (the phone app), else the cookie (a browser)."""
    scheme, _, value = (headers.get("authorization") or "").strip().partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return _cookie(headers, devices.COOKIE)


def remote_gate(method: str, path: str, headers: dict[str, str]) -> tuple[str, str, dict[str, str] | None]:
    """For a request through the tailnet: ("ok", "", device), or (kind, message, None) to refuse it."""
    method = method.upper()
    if _under(path, NEVER_REMOTE):
        return "host-only", "This works only on the computer Project Athena runs on.", None
    device = devices.lookup(device_key(headers))
    if device is None:
        if (method in ("GET", "HEAD") and (path in OPEN_PAGES or _under(path, OPEN_PREFIXES))) or (method == "POST" and path == SIGN_IN):
            return "ok", "", None
        return "signin", "Sign in to Project Athena on this device.", None
    if method in _WRITE_METHODS and _under(path, HOST_ONLY_WRITES) and not _under(path, DEVICE_WRITES):
        return "host-only", "Change this on the computer Project Athena runs on.", None
    return "ok", "", device


async def _refuse(scope: Any, receive: Any, send: Any, kind: str, message: str, *, status: int = 403) -> None:
    response = JSONResponse(status_code=status, content={"error": {"kind": kind, "message": message}})
    await response(scope, receive, send)


class SecurityMiddleware:
    def __init__(self, app: Any, *, port: int) -> None:
        self.app = app
        self.port = port

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = _headers(scope)
        hostname = _hostname(headers.get("host", ""))
        if hostname not in LOCAL_HOSTNAMES or passed_on(headers):
            if not remote.accepts(hostname):
                await _refuse(scope, receive, send, "forbidden-host", "Project Athena only answers on this computer.")
                return
            kind, message, device = remote_gate(scope.get("method", "GET"), str(scope.get("path") or ""), headers)
            if kind != "ok":
                await _refuse(scope, receive, send, kind, message, status=401 if kind == "signin" else 403)
                return
            state = scope.setdefault("state", {})
            state["remote"] = True
            state["device"] = device
            if device is not None:
                devices.touch(device["id"])
        if scope.get("method", "GET").upper() in _WRITE_METHODS and self._foreign_write(headers):
            await _refuse(scope, receive, send, "forbidden", "This request came from another web page, so it was refused.")
            return

        async def with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                given = message.get("headers", [])
                # An app's page (routes/app_routes.py) brings a stricter policy of
                # its own and must be framed by Project Athena: it keeps both.
                own = (_is_app_page(scope) and any(k.lower() == b"content-security-policy" for k, _ in given))
                mine = {b"content-security-policy", b"x-frame-options"} if own else set()
                kept = [(k, v) for k, v in given if k.lower() not in {n for n, _ in _SECURITY_HEADERS} or k.lower() in mine]
                message = {**message, "headers": kept + [(n, v) for n, v in _SECURITY_HEADERS if n not in mine]}
            await send(message)

        await self.app(scope, receive, with_headers)

    def _foreign_write(self, headers: dict[str, str]) -> bool:
        origin = (headers.get("origin") or "").strip().rstrip("/").lower()
        if origin:
            return origin not in allowed_origins(self.port)
        # No Origin: a browser still says where the request came from.
        site = (headers.get("sec-fetch-site") or "").lower()
        return site not in ("", "same-origin", "none")
