"""Reaching Project Athena from other devices, over the person's own tailnet.

Project Athena keeps listening only on 127.0.0.1. Tailscale's own
`tailscale serve` passes requests from the tailnet to it, so Project Athena
never opens a port to the network, and only devices on the person's tailnet
reach it (docs/PLAN-project-athena.md, part 2):

- Tailscale: `tailscale serve --bg http://127.0.0.1:PORT` gives
  `https://<computer>.<tailnet>.ts.net`, with a real certificate.
- Headscale: it cannot hand out those certificates, so it is
  `tailscale serve --bg --http=80 http://127.0.0.1:PORT`, giving
  `http://<computer>.<domain>`. The tailnet still encrypts the traffic.

Project Athena does not install Tailscale. It finds the `tailscale` command
(on PATH, else where the apps put it, as for Docker), reads
`tailscale status --json`, and runs `tailscale serve` with one button.

While remote access is on, the address check (core/middleware.py) accepts this
computer's tailnet names, and every request through them needs a device key
(src/devices.py).
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from core import config

KINDS = ("tailscale", "headscale")
CHECK_SECONDS = 10.0
SERVE_SECONDS = 30.0

#: Tests point this at a stand-in (`[python, tests/fake_tailscale.py]`).
override: list[str] | None = None
#: Tests point this at folders to look in instead of the usual places.
places_override: list[Path] | None = None

#: What the address check reads on every request: kept here, not in the database.
_lock = threading.Lock()
_state: dict[str, Any] = {"on": False, "kind": "tailscale", "hosts": (), "url": ""}


# Finding it.


def places() -> list[Path]:
    """Where the tailscale command usually is, on this system."""
    if places_override is not None:
        return list(places_override)
    if sys.platform == "darwin":
        return [Path("/usr/local/bin"), Path("/opt/homebrew/bin"), Path("/Applications/Tailscale.app/Contents/MacOS")]
    if os.name == "nt":
        program = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
        return [program / "Tailscale"]
    return [Path("/usr/bin"), Path("/usr/local/bin"), Path("/snap/bin")]


def find() -> Path | None:
    found = shutil.which("tailscale")
    if found:
        return Path(found)
    names = ["tailscale.exe"] if os.name == "nt" else ["tailscale", "Tailscale"]
    for folder in places():
        for name in names:
            candidate = folder / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return None


def command() -> list[str] | None:
    if override:
        return list(override)
    found = find()
    return [str(found)] if found else None


def _call(args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    base = command()
    if base is None:
        return None
    try:
        return subprocess.run([*base, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace", check=False)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess([*base, *args], 124, out, "")
    except (OSError, subprocess.SubprocessError):
        return None


# Reading its state.


def clean_host(name: Any) -> str:
    return str(name or "").strip().rstrip(".").lower()


def target(port: int | None = None) -> str:
    return f"http://127.0.0.1:{port or config.settings.port}"


def _serving(port: int) -> dict[str, bool]:
    """Whether `tailscale serve` passes HTTPS (443) or plain HTTP (80) to this app's port."""
    answer = _call(["serve", "status", "--json"], CHECK_SECONDS)
    found = {"https": False, "http": False}
    if answer is None or answer.returncode != 0:
        return found
    try:
        data = json.loads(answer.stdout or "{}") or {}
    except ValueError:
        return found
    tcp = data.get("TCP") or {}
    mine = {f"127.0.0.1:{port}", f"localhost:{port}"}
    for host_port, web in (data.get("Web") or {}).items():
        handlers = (web or {}).get("Handlers") or {}
        proxy = str(((handlers.get("/") or {}).get("Proxy")) or "")
        if not any(proxy.rstrip("/").endswith(m) for m in mine):
            continue
        listen = str(host_port).rsplit(":", 1)[-1]
        if (tcp.get(listen) or {}).get("HTTPS"):
            found["https"] = True
        else:
            found["http"] = True
    return found


def status(port: int | None = None) -> dict[str, Any]:
    """What Settings shows: installed, signed in, this computer's tailnet name, and whether it serves."""
    port = port or config.settings.port
    if command() is None:
        return {"installed": False, "running": False, "state": "", "dnsName": "", "hostName": "", "tailnet": "",
                "serving": {"https": False, "http": False}}
    answer = _call(["status", "--json"], CHECK_SECONDS)
    data: dict[str, Any] = {}
    if answer is not None and answer.stdout:
        try:
            data = json.loads(answer.stdout) or {}
        except ValueError:
            data = {}
    me = data.get("Self") or {}
    state = str(data.get("BackendState") or ("NoState" if answer is None or answer.returncode != 0 else ""))
    dns = clean_host(me.get("DNSName"))
    tailnet = data.get("CurrentTailnet") or {}
    running = state == "Running" and bool(dns)
    return {
        "installed": True,
        "running": running,
        "state": state,
        "dnsName": dns,
        "hostName": dns.split(".", 1)[0] if dns else "",
        "tailnet": str(tailnet.get("Name") or data.get("MagicDNSSuffix") or ""),
        "serving": _serving(port) if running else {"https": False, "http": False},
    }


def address(kind: str, dns: str) -> str:
    dns = clean_host(dns)
    if not dns:
        return ""
    return f"https://{dns}" if kind == "tailscale" else f"http://{dns}"


def hosts_for(dns: str) -> tuple[str, ...]:
    """The names a device may use for this computer: the full tailnet name and its first part."""
    dns = clean_host(dns)
    if not dns:
        return ()
    short = dns.split(".", 1)[0]
    return tuple(dict.fromkeys([dns, short]))


# Turning it on and off.


class ServeError(Exception):
    def __init__(self, message: str, link: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.link = link


_LINK = re.compile(r"https://login\.tailscale\.com/\S+|https://\S+/admin/\S+")


def serve_on(kind: str, port: int | None = None) -> None:
    """Run `tailscale serve` in the background for this app's port."""
    if kind not in KINDS:
        raise ServeError("Pick Tailscale or Headscale.")
    if command() is None:
        raise ServeError("Tailscale is not installed on this computer.")
    args = ["serve", "--bg", target(port)] if kind == "tailscale" else ["serve", "--bg", "--http=80", target(port)]
    answer = _call(args, SERVE_SECONDS)
    if answer is None:
        raise ServeError("Tailscale did not start.")
    text = f"{answer.stdout or ''}\n{answer.stderr or ''}"
    if answer.returncode != 0:
        found = _LINK.search(text)
        link = found.group(0).rstrip(".,)") if found else ""
        if link or ("HTTPS" in text and "enable" in text.lower()):
            raise ServeError("Turn on HTTPS certificates for your tailnet in Tailscale's admin page, then try again.", link)
        last = next((line.strip() for line in reversed(text.strip().splitlines()) if line.strip()), "")
        raise ServeError(f"Tailscale said: {last[:300]}" if last else "Tailscale could not pass requests on.")


def serve_off(kind: str) -> None:
    """Stop passing requests on: only the listener this app set up."""
    if command() is None:
        return
    _call(["serve", "--https=443", "off"] if kind == "tailscale" else ["serve", "--http=80", "off"], SERVE_SECONDS)


# The state the address check reads.


def load(saved: Any) -> None:
    """From the `remote` pref: {on, kind, hosts, url}."""
    saved = saved if isinstance(saved, dict) else {}
    with _lock:
        _state.update(
            on=bool(saved.get("on")),
            kind=saved.get("kind") if saved.get("kind") in KINDS else "tailscale",
            hosts=tuple(clean_host(h) for h in saved.get("hosts") or () if clean_host(h)),
            url=str(saved.get("url") or ""),
        )


#: This computer's name as people know it, read once.
_computer: str | None = None


def computer_name() -> str:
    """"Sam's Mac mini" on a Mac (its Sharing name), else the host name before the first dot."""
    global _computer
    if _computer is None:
        name = ""
        if sys.platform == "darwin":
            try:
                name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=2).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                name = ""
        if not name:
            import socket

            name = socket.gethostname().split(".")[0]
        _computer = name[:60] or "this computer"
    return _computer


def snapshot() -> dict[str, Any]:
    with _lock:
        return {"on": _state["on"], "kind": _state["kind"], "hosts": list(_state["hosts"]), "url": _state["url"]}


def is_on() -> bool:
    return bool(_state["on"])


def accepts(hostname: str) -> bool:
    """True when remote access is on and this is one of this computer's tailnet names."""
    with _lock:
        return bool(_state["on"]) and clean_host(hostname) in _state["hosts"]


def origins() -> set[str]:
    with _lock:
        if not _state["on"]:
            return set()
        return {f"{scheme}://{host}" for host in _state["hosts"] for scheme in ("https", "http")}


APP_SCHEME = "projectathena"


def connect_link(url: str, code: str) -> str:
    """What the phone app scans: the computer's address and a sign-in code."""
    return f"{APP_SCHEME}://connect?{urlencode({'url': url, 'code': code})}"


def qr_svg(text: str) -> str:
    """A QR code of the address, as SVG markup in the page's own colors (black on transparent)."""
    import segno

    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=6, border=2, dark="#111", light=None, xmldecl=False)
    return out.getvalue().decode("utf-8")
