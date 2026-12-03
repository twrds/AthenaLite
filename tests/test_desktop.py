"""Desktop mode (src/desktop.py and app.py): the port, the ready line, one copy
per data folder, stopping when stdin closes, and the packaged program standing
in for `python` (desktop/backend.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from src import desktop

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("desktop_backend", ROOT / "desktop" / "backend.py")
assert _spec is not None and _spec.loader is not None
frozen_entry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(frozen_entry)


def listening_port() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock


# ─────────────────────────────── Pieces ───────────────────────────────


def test_the_usual_port_when_free_else_any_free_one() -> None:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
    probe.close()
    sock = desktop.listen(free)
    try:
        assert sock.getsockname() == ("127.0.0.1", free)
    finally:
        sock.close()
    taken = listening_port()
    try:
        other = desktop.listen(taken.getsockname()[1])
        try:
            port = other.getsockname()[1]
            assert other.getsockname()[0] == "127.0.0.1" and port not in (0, taken.getsockname()[1])
        finally:
            other.close()
    finally:
        taken.close()


def test_the_lines_the_desktop_app_reads() -> None:
    assert desktop.ready_line(7300) == f'ATHENA_LITE_READY {{"port": 7300, "pid": {os.getpid()}}}'
    assert desktop.running_line(7301) == 'ATHENA_LITE_RUNNING {"port": 7301}'


def test_one_athena_lite_per_data_folder(tmp_path) -> None:
    first = desktop.claim(tmp_path / "data")
    assert first is not None
    assert desktop.claim(tmp_path / "data") is None, "a second start finds the folder taken"
    assert desktop.claim(tmp_path / "other") is not None, "another data folder is free"
    assert desktop.running_port(tmp_path / "data") is None
    first.announce(7305)
    assert desktop.running_port(tmp_path / "data") == 7305
    first.release()
    assert desktop.running_port(tmp_path / "data") is None
    again = desktop.claim(tmp_path / "data")
    assert again is not None, "free again once released"
    again.release()


def test_running_json_that_makes_no_sense_is_ignored(tmp_path) -> None:
    for text in ("", "{", '{"port": "x"}', '{"port": 0}', '{"port": 70000}', "[]"):
        (tmp_path / "running.json").write_text(text, encoding="utf-8")
        assert desktop.running_port(tmp_path) is None


def test_stopping_when_stdin_closes() -> None:
    read, write = os.pipe()
    stopped = threading.Event()
    assert desktop.watch_stdin(stopped.set, fd=read) is True
    assert not stopped.wait(0.3)
    os.close(write)
    assert stopped.wait(5), "a closed pipe stops the app"
    os.close(read)


def test_a_terminal_or_a_file_is_not_watched(tmp_path) -> None:
    with open(tmp_path / "f", "wb") as handle:
        assert desktop.watch_stdin(lambda: None, fd=handle.fileno()) is False
    assert desktop.watch_stdin(lambda: None, fd=987654) is False


def test_the_log_goes_to_the_data_folder(tmp_path) -> None:
    import logging

    root = logging.getLogger()
    before = list(root.handlers)
    try:
        path = desktop.log_to_file(tmp_path)
        logging.getLogger("athena.test").warning("written to the file")
        for handler in root.handlers:
            handler.flush()
        assert path == tmp_path / "logs" / "backend.log"
        assert "written to the file" in path.read_text(encoding="utf-8")
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)
                handler.close()


# ─────────────────────────────── The packaged program as Python ───────────────────────────────


def test_python_command_lines() -> None:
    assert frozen_entry.python_args(["-I", "/w/main.py"]) == ("script", "/w/main.py", [])
    assert frozen_entry.python_args(["-I", "-u", "/w/main.py", "a", "-b"]) == ("script", "/w/main.py", ["a", "-b"])
    assert frozen_entry.python_args(["-m", "graphify", "update", "/v"]) == ("module", "graphify", ["update", "/v"])
    assert frozen_entry.python_args(["-I", "-c", "print(1)", "x"]) == ("code", "print(1)", ["x"])
    assert frozen_entry.python_args([]) is None, "no options: the app"
    assert frozen_entry.python_args(["--no-open"]) is None
    assert frozen_entry.python_args(["--port", "7301"]) is None
    assert frozen_entry.python_args(["main.py"]) is None, "a bare file name is not taken as a script"
    assert frozen_entry.python_args(["-m"]) is None


def test_python_runs_scripts_code_and_modules(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    script = tmp_path / "main.py"
    script.write_text("import sys\nprint('args', sys.argv[1:])\nraise SystemExit(7)\n", encoding="utf-8")
    assert frozen_entry.run_python("script", str(script), ["a"]) == 7
    assert capsys.readouterr().out == "args ['a']\n"
    assert frozen_entry.run_python("code", "print('hi')", []) == 0
    assert capsys.readouterr().out == "hi\n"
    assert frozen_entry.run_python("code", "raise SystemExit('bad')", []) == 1
    assert frozen_entry.run_python("code", "1 / 0", []) == 1
    assert "ZeroDivisionError" in capsys.readouterr().err
    assert frozen_entry.run_python("module", "json.tool", ["--help"]) == 0
    assert "usage:" in capsys.readouterr().out


# ─────────────────────────────── The real thing, from source ───────────────────────────────


class Started:
    def __init__(self, env: dict[str, str]) -> None:
        self.lines: list[str] = []
        self.process = subprocess.Popen([sys.executable, str(ROOT / "app.py")], cwd=str(ROOT), env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for raw in self.process.stdout:
            self.lines.append(raw.decode("utf-8", "replace").rstrip("\r\n"))

    def line(self, word: str, limit: float = 60) -> dict:
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            for line in self.lines:
                if line.startswith(word + " "):
                    return json.loads(line.split(" ", 1)[1])
            if self.process.poll() is not None:
                time.sleep(0.3)
                if not any(line.startswith(word) for line in self.lines):
                    break
            time.sleep(0.05)
        raise AssertionError(f"no {word} line: {self.lines!r}")

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()


@pytest.fixture
def desktop_env(tmp_path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("ATHENA_LITE_")}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "ATHENA_LITE_DATA_DIR": str(tmp_path / "data"),
        "ATHENA_LITE_OBSIDIAN_CONFIG": str(tmp_path / "obsidian.json"), "ATHENA_LITE_DESKTOP": "1",
        "ATHENA_LITE_UPDATE_CHECK": "0", "ATHENA_LITE_SCHEDULER": "0", "ATHENA_LITE_MAIL_WORKER": "0",
        "ATHENA_LITE_CALENDAR_WORKER": "0",
    })
    return env


def test_desktop_mode_from_start_to_stop(desktop_env, tmp_path) -> None:
    taken = listening_port()
    desktop_env["ATHENA_LITE_PORT"] = str(taken.getsockname()[1])
    first = Started(desktop_env)
    second = None
    try:
        ready = first.line(desktop.READY)
        port = ready["port"]
        assert port != taken.getsockname()[1], "the usual port was taken, so another one"
        assert ready["pid"] == first.process.pid
        assert first.lines == ['ATHENA_LITE_BACKGROUND {"keep": false}', f'ATHENA_LITE_READY {{"port": {port}, "pid": {first.process.pid}}}'], \
            "stdout carries whether to keep running in the background, then the ready line, and nothing else"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=10) as answer:
            assert json.loads(answer.read())["ok"] is True
        assert desktop.running_port(tmp_path / "data") == port

        second = Started(desktop_env)
        assert second.line(desktop.RUNNING) == {"port": port}, "a second start points at the first"
        assert second.process.wait(timeout=30) == 0

        assert first.process.stdin is not None
        first.process.stdin.close()
        assert first.process.wait(timeout=20) == 0, "it stops when its stdin closes"
        assert not (tmp_path / "data" / "running.json").exists()
        log = (tmp_path / "data" / "logs" / "backend.log").read_text(encoding="utf-8")
        assert f"on http://127.0.0.1:{port}" in log and "stdin closed" in log
    finally:
        taken.close()
        first.kill()
        if second is not None:
            second.kill()


def test_a_source_start_opens_the_one_already_running(desktop_env, tmp_path) -> None:
    lock = desktop.claim(tmp_path / "data")
    assert lock is not None
    lock.announce(7399)
    env = {**desktop_env}
    env.pop("ATHENA_LITE_DESKTOP")
    try:
        done = subprocess.run([sys.executable, str(ROOT / "app.py"), "--no-open"], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=60, check=False)
        assert done.returncode == 0
        assert "Project Athena is already running on http://127.0.0.1:7399" in done.stdout
    finally:
        lock.release()


def test_update_lines_from_the_desktop_app_are_heard_on_stdin() -> None:
    heard: list[dict] = []
    desktop._on_update.clear()
    desktop.on_update_state(heard.append)
    read, write = os.pipe()
    stopped = threading.Event()
    assert desktop.watch_stdin(stopped.set, fd=read)
    os.write(write, b'ATHENA_LITE_UPDATE_STATE {"state": "downloading", "percent": 10}\nnoise\nATHENA_LITE_UPDATE_STATE {"sta')
    os.write(write, b'te": "installing"}\nATHENA_LITE_UPDATE_STATE not json\n')
    os.close(write)
    assert stopped.wait(5), "it still stops when stdin closes"
    os.close(read)
    assert heard == [{"state": "downloading", "percent": 10}, {"state": "installing"}], "a line split across reads is joined"
    desktop._on_update.clear()


def test_self_update_needs_the_desktop_app_to_say_so(monkeypatch) -> None:
    monkeypatch.setenv("ATHENA_LITE_SELF_UPDATE", "1")
    monkeypatch.delenv("ATHENA_LITE_DESKTOP", raising=False)
    assert desktop.self_update() is False, "only in desktop mode"
    monkeypatch.setenv("ATHENA_LITE_DESKTOP", "1")
    assert desktop.self_update() is True
    monkeypatch.setenv("ATHENA_LITE_SELF_UPDATE", "0")
    assert desktop.self_update() is False
