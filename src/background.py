"""Keep running in the background, and open at login (desktop app only).

Without this, the backend stops when the window closes (src/desktop.py), so a
phone would find nothing once the window on the Mac mini was closed.

- **Keep running in the background** (`keepRunning`): closing the window leaves
  an icon in the menu bar (the tray on Windows and Linux) with Open and Quit.
  The backend tells the desktop app at start and on every change with one line
  on stdout, `ATHENA_LITE_BACKGROUND {"keep": true}`. Turning on remote access
  turns it on too.
- **Open at login** (`openAtLogin`): the desktop app starts after a restart,
  with no window, only the icon. The desktop app passes the path to start in
  `ATHENA_LITE_SHELL` (the AppImage itself on Linux), and this writes the
  system's own login entry for it:
  - macOS: `~/Library/LaunchAgents/app.athenalite.desktop.plist`;
  - Windows: the `Project Athena` value under
    `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`;
  - Linux: `~/.config/autostart/project-athena.desktop`.

Started from source (`python app.py`), Project Athena already runs until it is
stopped, so neither setting is offered.
"""

from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path
from typing import Any

from core import config

LINE = "ATHENA_LITE_BACKGROUND"
LABEL = "app.athenalite.desktop"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: The argument that starts the desktop app with no window.
HIDDEN_ARG = "--background"

#: Tests point this at a dict standing in for the Windows Run key.
registry_override: dict[str, str] | None = None


def shell_path() -> str:
    """The desktop app to start at login, as the desktop app said; empty from source."""
    return os.environ.get("ATHENA_LITE_SHELL", "").strip()


def available() -> bool:
    from src import desktop

    return desktop.enabled() and bool(shell_path())


def line(keep: bool) -> str:
    import json

    return f"{LINE} {json.dumps({'keep': bool(keep)})}"


def tell(keep: bool) -> None:
    """Tell the desktop app whether closing the window keeps Project Athena running."""
    from src import desktop

    if desktop.enabled():
        desktop.say(line(keep))


# Open at login.


def _home() -> Path:
    return Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or Path.home())


def plist_path() -> Path:
    return _home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def autostart_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(_home() / ".config")
    return Path(base) / "autostart" / "project-athena.desktop"


def plist(exe: str) -> bytes:
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": [exe, HIDDEN_ARG], "RunAtLoad": True,
                           "ProcessType": "Interactive"})


def desktop_entry(exe: str) -> str:
    quoted = '"' + exe.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return ("[Desktop Entry]\nType=Application\n"
            f"Name={config.APP_NAME}\nExec={quoted} {HIDDEN_ARG}\n"
            "X-GNOME-Autostart-enabled=true\nNoDisplay=false\n")


def run_value(exe: str) -> str:
    return f'"{exe}" {HIDDEN_ARG}'


def _registry_set(value: str | None) -> None:
    if registry_override is not None:
        if value is None:
            registry_override.pop(config.APP_NAME, None)
        else:
            registry_override[config.APP_NAME] = value
        return
    import winreg  # type: ignore[import-not-found]

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if value is None:
            try:
                winreg.DeleteValue(key, config.APP_NAME)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, config.APP_NAME, 0, winreg.REG_SZ, value)


def _registry_get() -> str:
    if registry_override is not None:
        return registry_override.get(config.APP_NAME, "")
    import winreg  # type: ignore[import-not-found]

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, config.APP_NAME)[0])
    except OSError:
        return ""


def set_login(on: bool, exe: str | None = None, *, system: str | None = None) -> None:
    """Write or remove the login entry for `exe`."""
    system = system or sys.platform
    exe = exe if exe is not None else shell_path()
    if on and not exe:
        raise RuntimeError("Open at login works in the desktop app.")
    if system == "darwin":
        path = plist_path()
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plist(exe))
        else:
            path.unlink(missing_ok=True)
    elif system == "win32":
        _registry_set(run_value(exe) if on else None)
    else:
        path = autostart_path()
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(desktop_entry(exe), encoding="utf-8")
        else:
            path.unlink(missing_ok=True)


def login_on(*, system: str | None = None) -> bool:
    system = system or sys.platform
    if system == "darwin":
        return plist_path().is_file()
    if system == "win32":
        return bool(_registry_get())
    return autostart_path().is_file()


def status(db: Any) -> dict[str, Any]:
    from core.database import get_pref

    return {"available": available(), "keepRunning": bool(get_pref(db, "keepRunning", False)),
            "openAtLogin": available() and login_on()}
