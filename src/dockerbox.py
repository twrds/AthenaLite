"""Python for runs nobody watches: in Docker when it is ready, else contained.

A scheduled run (src/scheduler.py) has nobody at the keyboard, so its Python
runs in a Docker container when this computer has one ready: the `docker`
command answers and the Python image (IMAGE) is already here. The container
has no network, a read-only system, a memory, process and time limit, and
only the run's working folder mounted. Otherwise the code runs in the
contained process of src/sandbox.py, as Python does in chat. Never a shell.

Docker is the person's own: Athena Lite does not install it. Fetching the
image is one button in Settings, General (`fetch`); the pull is recorded in
the egress log (`netlog.note_service`) so it shows in Settings, Privacy.

`run_unattended` has the same contract as `sandbox.run_python`, so the
callers (a workflow's Python step, an agent's run_python tool) only choose.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src import sandbox

IMAGE = "python:3.12-slim"
#: Where `docker pull` fetches the image from, for the egress log.
REGISTRY = "registry-1.docker.io"
MEMORY = "1g"
CPUS = "2"
PIDS = "256"
#: Seconds the `docker` checks may take before Docker counts as not ready.
CHECK_SECONDS = 8.0
PULL_SECONDS = 1800.0
#: Seconds a check is trusted before it is asked again.
CACHE_SECONDS = 60.0

#: Tests point this at a stand-in (`[python, tests/fake_docker.py]`).
override: list[str] | None = None

_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "value": None}
_fetch: dict[str, Any] = {"running": False, "error": ""}


def command() -> list[str] | None:
    if override:
        return list(override)
    found = shutil.which("docker")
    return [found] if found else None


def _call(args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    base = command()
    if base is None:
        return None
    try:
        return subprocess.run([*base, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace", check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _check() -> dict[str, bool]:
    answered = _call(["version", "--format", "{{.Server.Version}}"], CHECK_SECONDS)
    docker = answered is not None and answered.returncode == 0
    image = False
    if docker:
        found = _call(["image", "inspect", "--format", "{{.Id}}", IMAGE], CHECK_SECONDS)
        image = found is not None and found.returncode == 0
    return {"docker": docker, "image": image}


def forget() -> None:
    """Ask again on the next look (after a pull, or in tests)."""
    with _lock:
        _cache.update(at=0.0, value=None)


def status(*, refresh: bool = False) -> dict[str, Any]:
    """{docker, image, imageName, mode: "docker" | "contained", fetching, fetchError}."""
    with _lock:
        fresh = _cache["value"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS
        value = _cache["value"] if fresh and not refresh else None
    if value is None:
        value = _check()
        with _lock:
            _cache.update(at=time.monotonic(), value=value)
    return {**value, "imageName": IMAGE, "mode": "docker" if value["docker"] and value["image"] else "contained",
            "fetching": bool(_fetch["running"]), "fetchError": _fetch["error"]}


def ready() -> bool:
    return status()["mode"] == "docker"


# Fetching the image.


def pull_now() -> dict[str, Any]:
    """`docker pull IMAGE`, in the calling thread. Returns the new status."""
    from core import netlog

    if command() is None:
        raise RuntimeError("Docker is not on this computer.")
    with netlog.purpose("docker"):
        netlog.note_service(REGISTRY, 443, "docker pull", tls=True)
    done = _call(["pull", IMAGE], PULL_SECONDS)
    forget()
    if done is None:
        raise RuntimeError("Docker did not answer.")
    if done.returncode != 0:
        last = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or ["Docker could not fetch it."]
        raise RuntimeError(last[0][:300])
    return status(refresh=True)


def fetch() -> dict[str, Any]:
    """Start fetching the image in the background; the page asks `status` again."""
    current = status()
    if not current["docker"]:
        raise RuntimeError("Docker is not running on this computer.")
    with _lock:
        if _fetch["running"]:
            return status()
        _fetch.update(running=True, error="")

    def work() -> None:
        try:
            pull_now()
        except RuntimeError as exc:
            _fetch["error"] = str(exc)
        finally:
            _fetch["running"] = False

    threading.Thread(target=work, name="docker-pull", daemon=True).start()
    return status()


# Running.


def _arguments(work: Path, name: str) -> list[str]:
    args = ["run", "--rm", "--name", name, "--pull", "never", "--network", "none", "--memory", MEMORY, "--memory-swap", MEMORY,
            "--cpus", CPUS, "--pids-limit", PIDS, "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "-v", f"{work}:/work", "-w", "/work",
            "-e", "HOME=/work/.tmp", "-e", "TMPDIR=/work/.tmp", "-e", "PYTHONIOENCODING=utf-8", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "MPLBACKEND=Agg"]
    if hasattr(os, "getuid"):
        args += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return [*args, IMAGE, "python", "-I", "main.py"]


async def run_python(code: str, *, work_root: Path, inputs: list[Path] | None = None, timeout: float = sandbox.TIMEOUT_SECONDS,
                     prepare: Callable[[Path], None] | None = None) -> dict[str, Any]:
    """As `sandbox.run_python`, in a container. Docker failing to start the
    container (exit 125) is said in `dockerFailed`."""
    base = command()
    if base is None:
        raise RuntimeError("Docker is not on this computer.")
    work = work_root / uuid.uuid4().hex[:12]
    (work / ".tmp").mkdir(parents=True)
    names: list[str] = []
    for source in inputs or []:
        shutil.copy2(source, work / source.name)
        names.append(source.name)
    if prepare is not None:
        prepare(work)
    (work / "main.py").write_text(code, encoding="utf-8")
    before = sandbox._snapshot(work)  # noqa: SLF001  the same rule for what counts as made
    name = f"athena-lite-{uuid.uuid4().hex[:12]}"
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(*base, *_arguments(work.resolve(), name), stdin=asyncio.subprocess.DEVNULL,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    timed_out = False
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        timed_out = True
        await asyncio.to_thread(_kill, name)
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(_kill, name))
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    out, out_cut = sandbox._cut(stdout.decode("utf-8", "replace"))  # noqa: SLF001
    err, err_cut = sandbox._cut(stderr.decode("utf-8", "replace"))  # noqa: SLF001
    after = sandbox._snapshot(work)  # noqa: SLF001
    made = [work / n for n, mtime in after.items() if n != "main.py" and (n not in before or mtime != before[n])]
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
        "box": "docker",
        # 125: Docker could not start the container. The other: the folder is
        # outside what Docker's VM shares (Colima shares only the home folder),
        # so the container sees an empty /work.
        "dockerFailed": not timed_out and (process.returncode == 125 or _not_shared(process.returncode, err)),
    }


def _not_shared(code: int | None, stderr: str) -> bool:
    return code == 2 and "can't open file '/work/main.py'" in stderr


def _kill(name: str) -> None:
    _call(["kill", name], CHECK_SECONDS)


async def run_unattended(code: str, *, work_root: Path, inputs: list[Path] | None = None, timeout: float = sandbox.TIMEOUT_SECONDS,
                         prepare: Callable[[Path], None] | None = None) -> dict[str, Any]:
    """Docker when it is ready, else the contained process. A container Docker
    could not start falls back to the contained process for this run."""
    if await asyncio.to_thread(ready):
        result = await run_python(code, work_root=work_root, inputs=inputs, timeout=timeout, prepare=prepare)
        if not result["dockerFailed"]:
            return result
        sandbox.cleanup(result["work"])
        forget()
    result = await sandbox.run_python(code, work_root=work_root, inputs=inputs, timeout=timeout, prepare=prepare)
    result["box"] = "contained"
    return result
