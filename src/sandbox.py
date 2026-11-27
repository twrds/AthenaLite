"""Running Python the model wrote, in a contained process.

The code runs in its own working folder, with its own home and temp folder,
an empty environment (no keys, no tokens), a time limit, an output limit, a
file-size limit, and web access turned off for the standard libraries (the
proxy points nowhere). Input files are copied in; files the code makes are
handed back to the caller, which decides where they go.

This is containment, not a virtual machine: the process runs as the same user.
Runs nobody watches (schedules) use Docker instead when it is ready: see
src/dockerbox.py.
"""

from __future__ import annotations

import asyncio
import functools
import os
import shutil
import signal
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

TIMEOUT_SECONDS = 60
OUTPUT_LIMIT = 20_000
FILE_LIMIT_BYTES = 200 * 1024 * 1024
DEAD_PROXY = "http://127.0.0.1:9"


def _limits(seconds: float = TIMEOUT_SECONDS) -> None:  # pragma: no cover - runs in the child process
    try:
        import resource

        cpu = int(seconds) + 5
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT_BYTES, FILE_LIMIT_BYTES))
    except (ImportError, ValueError, OSError):
        pass


def _environment(work: Path) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(work),
        "USERPROFILE": str(work),
        "TMPDIR": str(work / ".tmp"),
        "TEMP": str(work / ".tmp"),
        "TMP": str(work / ".tmp"),
        "LANG": "en_US.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MPLBACKEND": "Agg",
        "HTTP_PROXY": DEAD_PROXY,
        "HTTPS_PROXY": DEAD_PROXY,
        "ALL_PROXY": DEAD_PROXY,
        "http_proxy": DEAD_PROXY,
        "https_proxy": DEAD_PROXY,
        "all_proxy": DEAD_PROXY,
        "NO_PROXY": "",
    }
    if os.name == "nt":
        for key in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR"):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


def _snapshot(folder: Path) -> dict[str, float]:
    seen: dict[str, float] = {}
    for path in folder.rglob("*"):
        if path.is_file() and ".tmp" not in path.relative_to(folder).parts:
            seen[str(path.relative_to(folder))] = path.stat().st_mtime
    return seen


def _cut(text: str) -> tuple[str, bool]:
    if len(text) <= OUTPUT_LIMIT:
        return text, False
    return text[:OUTPUT_LIMIT] + "\n[output cut]", True


async def run_python(code: str, *, work_root: Path, inputs: list[Path] | None = None,
                     timeout: float = TIMEOUT_SECONDS, prepare: Callable[[Path], None] | None = None) -> dict[str, Any]:
    """Run `code`. Returns exit code, output, and the files it made or changed
    (as paths inside the working folder, which the caller must copy out before
    calling `cleanup`). `prepare(work)` may put more files in the working
    folder first (a workflow's Python step copies its run folder in); they
    count as made only when the code changes them."""
    work = work_root / uuid.uuid4().hex[:12]
    (work / ".tmp").mkdir(parents=True)
    names: list[str] = []
    for source in inputs or []:
        target = work / source.name
        shutil.copy2(source, target)
        names.append(source.name)
    if prepare is not None:
        prepare(work)
    script = work / "main.py"
    script.write_text(code, encoding="utf-8")
    before = _snapshot(work)

    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
        kwargs["preexec_fn"] = functools.partial(_limits, timeout)
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(script), cwd=str(work), env=_environment(work),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **kwargs,
    )
    timed_out = False
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        timed_out = True
        _kill(process)
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        _kill(process)
        raise
    out, out_cut = _cut(stdout.decode("utf-8", "replace"))
    err, err_cut = _cut(stderr.decode("utf-8", "replace"))
    after = _snapshot(work)
    made = [work / name for name, mtime in after.items()
            if name != "main.py" and (name not in before or mtime != before[name])]
    return {
        "exit": None if timed_out else process.returncode,
        "timedOut": timed_out,
        "seconds": round(time.monotonic() - started, 2),
        "stdout": out,
        "stderr": err,
        "cut": out_cut or err_cut,
        "files": sorted(made),
        "work": work,
        "inputs": names,
    }


def _kill(process: asyncio.subprocess.Process) -> None:
    try:
        if os.name == "nt":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def cleanup(work: Path) -> None:
    shutil.rmtree(work, ignore_errors=True)
