"""Desktop mode, and one Project Athena per data folder.

The desktop app (desktop/src-tauri) starts the packaged backend with
`ATHENA_LITE_DESKTOP=1`, its stdin a pipe it holds open and its stdout a pipe
it reads. In that mode the backend:

- listens on the usual port when it is free, else on any free one (the usual
  port keeps the page's own settings, which the webview keeps per address, and
  the Claude Desktop extension's address the same from one start to the next);
- prints one line when it answers, `ATHENA_LITE_READY {"port": N, "pid": P}`,
  just after `ATHENA_LITE_BACKGROUND {"keep": ...}` (src/background.py, also
  printed when that setting changes), and nothing else on stdout but update
  requests;
- never opens a browser;
- writes its log to `<data>/logs/backend.log`;
- stops when its stdin closes, which happens when the desktop app quits and
  also when it dies in any way, so it is never left running alone. Closing the
  window quits it, unless keep running in the background is on: then the window
  only hides and an icon in the menu bar stays, with Open and Quit;
- installs updates through the desktop app when it can update itself
  (`ATHENA_LITE_SELF_UPDATE=1`: macOS, Windows, and Linux as an AppImage):
  it prints `ATHENA_LITE_UPDATE {}`, the desktop app downloads, checks the
  signature and installs the new version, and writes back how it is going as
  `ATHENA_LITE_UPDATE_STATE {"state": ...}` lines on stdin.

Any start, from source or packaged, holds a lock in the data folder while it
runs, so two copies never share one database (schedules would run twice). A
second start finds the first one's port in `running.json`: the desktop app
gets `ATHENA_LITE_RUNNING {"port": N}` and opens its window there; from
source, the browser opens there.
"""

from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import os
import socket
import stat
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from core import config

log = logging.getLogger("athena.desktop")

READY = "ATHENA_LITE_READY"
RUNNING = "ATHENA_LITE_RUNNING"
UPDATE = "ATHENA_LITE_UPDATE"
UPDATE_STATE = "ATHENA_LITE_UPDATE_STATE"
LOCK_FILE = "athena-lite.lock"
RUNNING_FILE = "running.json"
LOG_LIMIT = 1_000_000
LOG_KEPT = 3


def enabled() -> bool:
    return os.environ.get("ATHENA_LITE_DESKTOP", "") == "1"


def self_update() -> bool:
    """The desktop app can install a new version itself (it says so when it starts the backend)."""
    return enabled() and os.environ.get("ATHENA_LITE_SELF_UPDATE", "") == "1"


def packaged() -> bool:
    """True in the frozen backend the desktop app ships (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


# ─────────────────────────────── The port ───────────────────────────────


def listen(preferred: int) -> socket.socket:
    """A socket bound on 127.0.0.1: `preferred` when it is free, else a free port."""
    for port in (preferred, 0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            # Lets a restart take the port while old connections close. On
            # Windows the same option would let two programs share a port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((config.HOST, port))
        except OSError:
            sock.close()
            continue
        return sock
    raise OSError("No free port on 127.0.0.1.")


def ready_line(port: int) -> str:
    return f"{READY} {json.dumps({'port': port, 'pid': os.getpid()})}"


def running_line(port: int) -> str:
    return f"{RUNNING} {json.dumps({'port': port})}"


def say(line: str, out: IO[str] | None = None) -> None:
    """One line for the desktop app, flushed at once."""
    stream = out or sys.stdout
    stream.write(line + "\n")
    stream.flush()


# ─────────────────────────────── Stopping ───────────────────────────────


#: Who hears the desktop app's update lines (src/updates.py `desktop_state`).
_on_update: list[Callable[[dict[str, Any]], None]] = []


def on_update_state(handler: Callable[[dict[str, Any]], None]) -> None:
    _on_update.append(handler)


def heard(line: str) -> None:
    """One line from the desktop app on stdin."""
    event, _, rest = line.strip().partition(" ")
    if event != UPDATE_STATE:
        return
    try:
        data = json.loads(rest or "{}")
    except ValueError:
        return
    if isinstance(data, dict):
        for handler in list(_on_update):
            try:
                handler(data)
            except Exception:  # noqa: BLE001  a bad line never stops the reader
                log.exception("update line not handled")


def watch_stdin(stop: Callable[[], None], fd: int | None = None) -> bool:
    """Read the desktop app's lines, and call `stop` once stdin closes. Only
    when stdin is a pipe: a terminal or /dev/null never closes in that sense.
    True when it is watching."""
    try:
        fd = sys.stdin.fileno() if fd is None else fd
        mode = os.fstat(fd).st_mode
    except (AttributeError, ValueError, OSError):
        return False
    if not stat.S_ISFIFO(mode):
        return False

    def wait() -> None:
        pending = b""
        with contextlib.suppress(OSError):
            while chunk := os.read(fd, 4096):
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    heard(line.decode("utf-8", "replace"))
                pending = pending[-65536:]
        log.info("stdin closed: stopping")
        stop()

    threading.Thread(target=wait, name="stdin-watch", daemon=True).start()
    return True


# ─────────────────────────────── One per data folder ───────────────────────────────


class Lock:
    """Held while this process runs; the system lets go of it when the process
    ends, however it ends, so a crash never leaves a stale lock."""

    def __init__(self, folder: Path, handle: Any) -> None:
        self.folder = folder
        self._handle = handle

    def announce(self, port: int) -> None:
        """Tell a second start where this one answers."""
        target = self.folder / RUNNING_FILE
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
        os.replace(temp, target)

    def release(self) -> None:
        with contextlib.suppress(OSError):
            (self.folder / RUNNING_FILE).unlink()
        with contextlib.suppress(OSError):
            self._handle.close()


def claim(folder: Path) -> Lock | None:
    """The data folder's lock, or None when another Project Athena holds it."""
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder / LOCK_FILE, "a+b")  # noqa: SIM115 - held until the process ends
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return Lock(folder, handle)


def running_port(folder: Path) -> int | None:
    """The port of the Project Athena that holds this data folder, if it said."""
    try:
        port = int(json.loads((folder / RUNNING_FILE).read_text(encoding="utf-8"))["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return port if 0 < port < 65536 else None


# ─────────────────────────────── The log ───────────────────────────────


def log_to_file(folder: Path) -> Path:
    """Desktop mode logs to `<data>/logs/backend.log` (three older files kept)."""
    logs = folder / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "backend.log"
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=LOG_LIMIT, backupCount=LOG_KEPT, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    return path
