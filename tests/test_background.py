"""Keep running in the background and open at login (src/background.py)."""

from __future__ import annotations

import io
import json
import plistlib
from pathlib import Path

import pytest


def test_the_line_for_the_desktop_app() -> None:
    from src import background

    assert background.line(True) == 'ATHENA_LITE_BACKGROUND {"keep": true}'
    assert background.line(False) == 'ATHENA_LITE_BACKGROUND {"keep": false}'


def test_told_only_in_desktop_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from src import background, desktop

    out = io.StringIO()
    monkeypatch.setattr(desktop, "say", lambda line, stream=None: out.write(line + "\n"))
    monkeypatch.delenv("ATHENA_LITE_DESKTOP", raising=False)
    background.tell(True)
    assert out.getvalue() == ""
    monkeypatch.setenv("ATHENA_LITE_DESKTOP", "1")
    background.tell(True)
    assert json.loads(out.getvalue().split(" ", 1)[1]) == {"keep": True}


def test_macos_launch_agent(env, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import background

    exe = "/Applications/Project Athena.app/Contents/MacOS/project-athena"
    background.set_login(True, exe, system="darwin")
    path = env["home"] / "Library" / "LaunchAgents" / "app.athenalite.desktop.plist"
    data = plistlib.loads(path.read_bytes())
    assert data["ProgramArguments"] == [exe, "--background"] and data["RunAtLoad"] is True
    assert background.login_on(system="darwin")
    background.set_login(False, exe, system="darwin")
    assert not path.exists() and not background.login_on(system="darwin")


def test_windows_run_value(env, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import background

    fake: dict[str, str] = {}
    monkeypatch.setattr(background, "registry_override", fake)
    exe = r"C:\Users\you\AppData\Local\Project Athena\project-athena.exe"
    background.set_login(True, exe, system="win32")
    assert fake == {"Project Athena": f'"{exe}" --background'}
    assert background.login_on(system="win32")
    background.set_login(False, exe, system="win32")
    assert fake == {}


def test_linux_autostart_entry(env, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import background

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    exe = "/home/you/Apps/Project Athena.AppImage"
    background.set_login(True, exe, system="linux")
    path = env["home"] / ".config" / "autostart" / "project-athena.desktop"
    text = path.read_text(encoding="utf-8")
    assert 'Exec="/home/you/Apps/Project Athena.AppImage" --background' in text
    assert "Name=Project Athena" in text
    background.set_login(False, exe, system="linux")
    assert not path.exists()


def test_not_offered_from_source(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ATHENA_LITE_DESKTOP", raising=False)
    monkeypatch.delenv("ATHENA_LITE_SHELL", raising=False)
    data = client.get("/api/background").json()
    assert data == {"available": False, "keepRunning": False, "openAtLogin": False}
    assert client.patch("/api/background", json={"openAtLogin": True}).status_code == 400
    assert client.patch("/api/background", json={"keepRunning": True}).json()["keepRunning"] is True
    assert client.patch("/api/background", json={"keepRunning": "yes"}).status_code == 400


def test_open_at_login_in_the_desktop_app(client, env, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import background, desktop

    said: list[str] = []
    monkeypatch.setattr(desktop, "say", lambda line, stream=None: said.append(line))
    monkeypatch.setenv("ATHENA_LITE_DESKTOP", "1")
    monkeypatch.setenv("ATHENA_LITE_SHELL", "/Applications/Project Athena.app/Contents/MacOS/project-athena")
    monkeypatch.setattr(background.sys, "platform", "darwin")
    data = client.patch("/api/background", json={"keepRunning": True, "openAtLogin": True}).json()
    assert data == {"available": True, "keepRunning": True, "openAtLogin": True}
    assert said == ['ATHENA_LITE_BACKGROUND {"keep": true}']
    assert (Path(env["home"]) / "Library" / "LaunchAgents" / "app.athenalite.desktop.plist").exists()
    assert client.patch("/api/background", json={"openAtLogin": False}).json()["openAtLogin"] is False
