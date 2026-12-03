"""Smoke test for a frozen backend: does the program the installer ships work?

    python desktop/smoke_backend.py desktop/dist/project-athena-backend/project-athena-backend

Standard library only, so any Python runs it (the release workflow runs it on
each system right after the build). It uses a scratch data and home folder
and never touches the real ones. It checks, in order:

1. Script mode, as the Python sandbox runs it (`-I script.py`): the standard
   library and the office packages import and work, and the exit code and
   output come back.
2. Graphify, as the knowledge graph runs it (`-m graphify update <vault>`):
   a small vault gives a graph.json with nodes.
3. Desktop mode: started with ATHENA_LITE_DESKTOP=1 and its stdin a pipe, it
   prints the ready line, serves the page and answers /api/health, a second
   start on the same data folder points at the first, and when its stdin
   closes it stops by itself.

Exits 0 when everything passed, else 1 with what failed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import urllib.request
from pathlib import Path

READY = "ATHENA_LITE_READY"
BACKGROUND = "ATHENA_LITE_BACKGROUND"
RUNNING = "ATHENA_LITE_RUNNING"
START_LIMIT = 90
STOP_LIMIT = 20

SCRIPT = textwrap.dedent("""
    import csv, io, json, sqlite3, statistics, sys, zipfile
    import docx, openpyxl, pptx, pypdf
    from PIL import Image
    deck = pptx.Presentation()
    deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = "smoke"
    deck.save(io.BytesIO())
    book = openpyxl.Workbook()
    book.active["A1"] = statistics.mean([1, 2, 3])
    book.save(io.BytesIO())
    docx.Document().save(io.BytesIO())
    Image.new("RGB", (4, 4)).save(io.BytesIO(), "PNG")
    sqlite3.connect(":memory:").execute("select 1")
    print("script mode:", sys.argv[1:], "é")
    raise SystemExit(7)
""")


def fail(message: str, detail: str = "") -> None:
    print(f"SMOKE FAILURE: {message}")
    if detail:
        print(detail[-4000:])
    sys.exit(1)


def child_env(scratch: Path, **extra: str) -> dict[str, str]:
    """An environment with nothing of the real home or data folder in it."""
    home = scratch / "home"
    home.mkdir(parents=True, exist_ok=True)
    # ATHENA_LITE_PORT is kept: a run next to a Project Athena in use can pick another port.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("ATHENA_LITE_") or key == "ATHENA_LITE_PORT"}
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData"),
        "XDG_DATA_HOME": str(home / ".local" / "share"), "XDG_CONFIG_HOME": str(home / ".config"),
        "ATHENA_LITE_DATA_DIR": str(scratch / "data"),
        "ATHENA_LITE_OBSIDIAN_CONFIG": str(scratch / "obsidian.json"),
        "ATHENA_LITE_UPDATE_CHECK": "0",
        "ATHENA_LITE_SCHEDULER": "0",
        "ATHENA_LITE_MAIL_WORKER": "0",
        "ATHENA_LITE_CALENDAR_WORKER": "0",
    })
    env.update(extra)
    return env


def script_mode(binary: Path, scratch: Path) -> None:
    work = scratch / "script"
    work.mkdir()
    (work / "main.py").write_text(SCRIPT, encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(work), "USERPROFILE": str(work), "LANG": "en_US.UTF-8",
           "PYTHONIOENCODING": "utf-8"}
    for key in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    done = subprocess.run([str(binary), "-I", str(work / "main.py"), "ok"], cwd=work, env=env, capture_output=True,
                          timeout=120, check=False)
    out = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode != 7:
        fail(f"script mode exited {done.returncode}, not 7", done.stderr.decode("utf-8", "replace"))
    if out != "script mode: ['ok'] é":
        fail(f"script mode printed {out!r}", done.stderr.decode("utf-8", "replace"))
    print("script mode: OK")


def graphify(binary: Path, scratch: Path) -> None:
    vault = scratch / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "Plans.md").write_text("# Plans\n\nSee [[Budget]] and [[People]].\n", encoding="utf-8")
    (vault / "Budget.md").write_text("---\ntags: [money]\n---\n# Budget\n\nFor [[Plans]].\n", encoding="utf-8")
    (vault / "People.md").write_text("# People\n\n## Team\n\nWorks on [[Plans]].\n", encoding="utf-8")
    out = scratch / "graph"
    (out / "home").mkdir(parents=True)
    (out / "tmp").mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(out / "home"), "USERPROFILE": str(out / "home"),
           "TMPDIR": str(out / "tmp"), "TEMP": str(out / "tmp"), "TMP": str(out / "tmp"),
           "GRAPHIFY_OUT": str(out / "graphify-out"), "GRAPHIFY_BACKEND": "none", "GRAPHIFY_QUERY_LOG_DISABLE": "1"}
    for key in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    done = subprocess.run([str(binary), "-m", "graphify", "update", str(vault)], cwd=out, env=env,
                          capture_output=True, timeout=300, check=False)
    detail = (done.stdout + done.stderr).decode("utf-8", "replace")
    if done.returncode != 0:
        fail(f"graphify exited {done.returncode}", detail)
    graph = out / "graphify-out" / "graph.json"
    try:
        nodes = json.loads(graph.read_text(encoding="utf-8")).get("nodes") or []
    except (OSError, ValueError):
        fail("graphify wrote no graph.json", detail)
    if len(nodes) < 3:
        fail(f"graphify found {len(nodes)} nodes, expected at least 3", detail)
    print(f"graphify: OK ({len(nodes)} nodes)")


class Backend:
    """The backend in desktop mode, its stdin held open."""

    def __init__(self, binary: Path, env: dict[str, str], log: Path) -> None:
        self.lines: list[str] = []
        self.err = open(log, "wb")  # noqa: SIM115 - closed in stop()
        self.process = subprocess.Popen([str(binary)], env={**env, "ATHENA_LITE_DESKTOP": "1"}, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.err)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for raw in self.process.stdout:
            self.lines.append(raw.decode("utf-8", "replace").rstrip("\r\n"))

    def wait_line(self, word: str, limit: float = START_LIMIT) -> dict:
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            for line in self.lines:
                if line.startswith(word + " "):
                    return json.loads(line.split(" ", 1)[1])
            if self.process.poll() is not None and not any(line.startswith(word) for line in self.lines):
                time.sleep(0.2)
                if not any(line.startswith(word) for line in self.lines):
                    return {}
            time.sleep(0.1)
        return {}

    def close_stdin(self) -> None:
        assert self.process.stdin is not None
        self.process.stdin.close()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.err.close()


def get(port: int, path: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=15) as answer:  # noqa: S310 - loopback only
        return answer.status, answer.read()


def desktop_mode(binary: Path, scratch: Path) -> None:
    env = child_env(scratch)
    log = scratch / "backend-stderr.log"
    first = Backend(binary, env, log)
    try:
        ready = first.wait_line(READY)
        if not ready.get("port"):
            fail("no ready line", log.read_text(encoding="utf-8", errors="replace") + "\n" + "\n".join(first.lines))
        port = int(ready["port"])
        # stdout carries whether to keep running in the background (src/background.py), then the ready line.
        if [line.split(" ", 1)[0] for line in first.lines] != [BACKGROUND, READY]:
            fail(f"stdout has more than the background and ready lines: {first.lines!r}")
        print(f"ready on port {port}")
        status, body = get(port, "/api/health")
        if status != 200 or json.loads(body).get("ok") is not True:
            fail(f"/api/health answered {status}: {body[:200]!r}")
        status, body = get(port, "/")
        if status != 200 or b"<!doctype html>" not in body.lower()[:200]:
            fail(f"the page answered {status}")
        status, body = get(port, "/static/js/main.js")
        if status != 200:
            fail(f"/static/js/main.js answered {status}")
        status, body = get(port, "/api/state")
        if status != 200 or "version" not in json.loads(body):
            fail(f"/api/state answered {status}")
        print("health, page and state: OK")

        second = Backend(binary, env, scratch / "second-stderr.log")
        try:
            other = second.wait_line(RUNNING)
            if other.get("port") != port:
                fail(f"a second start said {other!r}, expected port {port}", "\n".join(second.lines))
            if second.process.wait(timeout=30) != 0:
                fail(f"a second start exited {second.process.returncode}")
        finally:
            second.stop()
        print("a second start points at the first: OK")

        first.close_stdin()
        try:
            code = first.process.wait(timeout=STOP_LIMIT)
        except subprocess.TimeoutExpired:
            fail(f"still running {STOP_LIMIT} seconds after its stdin closed", log.read_text(errors="replace"))
        if code != 0:
            fail(f"exited {code} after its stdin closed", log.read_text(errors="replace"))
        if (scratch / "data" / "running.json").exists():
            fail("running.json was left behind")
        if not (scratch / "data" / "logs" / "backend.log").is_file():
            fail("no log in the data folder")
        print("stops when its stdin closes: OK")
    finally:
        first.stop()


def main(argv: list[str]) -> int:
    # A Windows console has a code page: a failure message with any character still prints.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    if len(argv) != 1:
        print(__doc__)
        return 2
    binary = Path(argv[0]).resolve()
    if not binary.is_file():
        fail(f"no backend at {binary}")
    with tempfile.TemporaryDirectory(prefix="project-athena-smoke-") as folder:
        scratch = Path(folder)
        script_mode(binary, scratch)
        graphify(binary, scratch)
        desktop_mode(binary, scratch)
    print("frozen backend smoke: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
