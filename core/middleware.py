"""Security middleware.

Three guards on every request:

- **Security headers.** The Content-Security-Policy means injected script in
  model output cannot run and injected markup cannot load anything from
  another origin. No CDN, no exception for one.
- **Host check.** Only requests addressed to this computer by name
  (127.0.0.1, localhost, ::1) are served. A web page that points its own
  domain at 127.0.0.1 (DNS rebinding) sends its own name as Host and is
  refused, so it cannot read anything.
- **Origin check.** A write (POST, PUT, PATCH, DELETE) sent by another web
  page is refused. Project Athena has no login on this computer, so without
  this, any open tab could change a setting.

Plain ASGI rather than `BaseHTTPMiddleware`, so streamed responses pass
through untouched.
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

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


def _headers(scope: dict[str, Any]) -> dict[str, str]:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}


def _hostname(host_header: str) -> str:
    value = host_header.strip().lower()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _is_app_page(scope: dict[str, Any]) -> bool:
    """`GET /api/apps/<name>/page`: the only response with a policy of its own."""
    path = str(scope.get("path") or "")
    return scope.get("method", "GET").upper() == "GET" and path.startswith("/api/apps/") and path.endswith("/page") and path.count("/") == 4


def allowed_origins(port: int) -> set[str]:
    return {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}", *TAURI_ORIGINS}


async def _refuse(scope: Any, receive: Any, send: Any, kind: str, message: str) -> None:
    response = JSONResponse(status_code=403, content={"error": {"kind": kind, "message": message}})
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
        if _hostname(headers.get("host", "")) not in LOCAL_HOSTNAMES:
            await _refuse(scope, receive, send, "forbidden-host", "Project Athena only answers on this computer.")
            return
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
