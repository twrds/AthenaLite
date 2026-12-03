"""Docker: finding it, Python in it, and containers for builds and tests.

Finding it (`find`): the `docker` command on PATH, else where Docker Desktop,
Homebrew or a Linux package put it. An app started from the macOS Finder or
Dock gets a short PATH without those folders, so PATH alone is not enough.
Docker's own calls run with those folders at the front of PATH (`env`), so
its helpers (`docker-credential-desktop`) are found too.

Python (`run_best`): every run's Python goes to a container when Docker is
ready and the `pythonDocker` pref is on (the default), else to the contained
process of src/sandbox.py. The container has no network, a read-only system,
a memory, process and time limit, and only the run's working folder mounted.
Its image, `project-athena-python:1`, is built once (`fetch`) from
`python:3.12-slim` with the packages the contained Python has, so code runs
the same in both. Building it is recorded in the egress log so it shows in
Settings, Privacy.

Builds and tests (`run_commands`, the `docker_run` tool in
src/dockertools.py): commands in any image, on one folder used in place.

Docker is the person's own: Project Athena does not install it. Never a shell on
this computer: commands only ever run inside a container.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import config
from src import sandbox

BASE_IMAGE = "python:3.12-slim"
IMAGE = "project-athena-python:1"
#: The image from before the rename, removed once the new one is built.
OLD_IMAGES = ("athena-lite-python:1",)
PACKAGES = ["openpyxl>=3.1", "python-docx>=1.1", "python-pptx>=1.0", "pypdf>=5.0", "beautifulsoup4>=4.12"]
DOCKERFILE = (f"FROM {BASE_IMAGE}\n"
              "RUN pip install --no-cache-dir --disable-pip-version-check " + " ".join(f"'{p}'" for p in PACKAGES) + "\n")
#: Where building the image fetches from, for the egress log.
REGISTRY = "registry-1.docker.io"
PYPI = ("pypi.org", "files.pythonhosted.org")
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
#: Tests point this at folders to look in instead of the usual places.
places_override: list[Path] | None = None

_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "value": None}
_fetch: dict[str, Any] = {"running": False, "error": ""}


# Finding it.


def places() -> list[Path]:
    """Where Docker is usually installed, on this system."""
    if places_override is not None:
        return list(places_override)
    home = Path.home()
    if sys.platform == "darwin":
        return [home / ".docker" / "bin", Path("/usr/local/bin"), Path("/opt/homebrew/bin"),
                Path("/Applications/Docker.app/Contents/Resources/bin"), home / ".colima" / "bin", home / ".rd" / "bin"]
    if os.name == "nt":
        program = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
        return [program / "Docker" / "Docker" / "resources" / "bin", program / "RancherDesktop" / "resources" / "resources" / "win32" / "bin"]
    return [Path("/usr/bin"), Path("/usr/local/bin"), home / ".docker" / "bin", Path("/snap/bin")]


def find() -> Path | None:
    """The docker command: on PATH, else in one of the usual places."""
    found = shutil.which("docker")
    if found:
        return Path(found)
    name = "docker.exe" if os.name == "nt" else "docker"
    for folder in places():
        candidate = folder / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def command() -> list[str] | None:
    if override:
        return list(override)
    if config.env("DOCKER") == "0":
        # Tests: this computer's own Docker is never used.
        return None
    found = find()
    return [str(found)] if found else None


def env() -> dict[str, str]:
    """This process's environment with Docker's folders at the front of PATH."""
    out = dict(os.environ)
    found = find() if not override and config.env("DOCKER") != "0" else None
    folders = ([str(found.parent)] if found else []) + [str(p) for p in places() if p.is_dir()]
    current = out.get("PATH", "")
    known = current.split(os.pathsep) if current else []
    extra = [f for f in dict.fromkeys(folders) if f not in known]
    out["PATH"] = os.pathsep.join([*extra, current] if current else extra)
    return out


def _call(args: list[str], timeout: float, *, stdin: str | None = None) -> subprocess.CompletedProcess | None:
    base = command()
    if base is None:
        return None
    try:
        return subprocess.run([*base, *args], capture_output=True, text=True, timeout=timeout,
                              input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                              encoding="utf-8", errors="replace", check=False, env=env())
    except (OSError, subprocess.SubprocessError):
        return None


def _check() -> dict[str, Any]:
    installed = command() is not None
    answered = _call(["version", "--format", "{{.Server.Version}}"], CHECK_SECONDS) if installed else None
    docker = answered is not None and answered.returncode == 0
    version = (answered.stdout or "").strip().splitlines()[0][:40] if docker and (answered.stdout or "").strip() else ""
    image = False
    if docker:
        found = _call(["image", "inspect", "--format", "{{.Id}}", IMAGE], CHECK_SECONDS)
        image = found is not None and found.returncode == 0
    return {"installed": installed, "docker": docker, "version": version, "image": image}


def forget() -> None:
    """Ask again on the next look (after a build, or in tests)."""
    with _lock:
        _cache.update(at=0.0, value=None)
        _images.clear()


def preferred() -> bool:
    """The `pythonDocker` pref (Settings, General): on unless turned off."""
    try:
        from core.database import SessionLocal, get_pref

        with SessionLocal() as db:
            return get_pref(db, "pythonDocker", True) is not False
    except Exception:  # noqa: BLE001  no database (a test, or before setup): the default
        return True


def status(*, refresh: bool = False) -> dict[str, Any]:
    """{installed, docker, version, image, imageName, mode: "docker" | "contained", wanted, fetching, fetchError}."""
    with _lock:
        fresh = _cache["value"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS
        value = _cache["value"] if fresh and not refresh else None
    if value is None:
        value = _check()
        with _lock:
            _cache.update(at=time.monotonic(), value=value)
    wanted = preferred()
    return {**value, "imageName": IMAGE, "wanted": wanted,
            "mode": "docker" if value["docker"] and value["image"] and wanted else "contained",
            "fetching": bool(_fetch["running"]), "fetchError": _fetch["error"]}


def running() -> bool:
    """Docker answers (for docker_run, which needs no Python image)."""
    return bool(status()["docker"])


def seen_running() -> bool:
    """Docker answered at the last check, without waiting for a new one: a check
    that is due runs in the background, so building a chat's tools never waits."""
    with _lock:
        value = _cache["value"]
        due = value is None or time.monotonic() - _cache["at"] >= CACHE_SECONDS
    if due:
        threading.Thread(target=status, kwargs={"refresh": True}, name="docker-check", daemon=True).start()
    return bool(value and value["docker"])


def ready() -> bool:
    """Python goes to Docker: it answers, the image is here and the pref is on."""
    return status()["mode"] == "docker"


# The Python image.


def build_now() -> dict[str, Any]:
    """`docker build` of IMAGE, in the calling thread. Returns the new status."""
    from core import netlog

    if command() is None:
        raise RuntimeError("Docker is not on this computer.")
    with netlog.purpose("docker"):
        netlog.note_service(REGISTRY, 443, "docker build", tls=True)
        for host in PYPI:
            netlog.note_service(host, 443, "pip install", tls=True)
    done = _call(["build", "--pull", "-t", IMAGE, "-"], PULL_SECONDS, stdin=DOCKERFILE)
    forget()
    if done is None:
        raise RuntimeError("Docker did not answer.")
    if done.returncode != 0:
        last = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or ["Docker could not build it."]
        raise RuntimeError(last[0][:300])
    for old in OLD_IMAGES:
        _call(["image", "rm", old], 60)
    return status(refresh=True)


def fetch() -> dict[str, Any]:
    """Start building the image in the background; the page asks `status` again."""
    current = status(refresh=True)
    if not current["installed"]:
        raise RuntimeError("Docker is not on this computer.")
    if not current["docker"]:
        raise RuntimeError("Docker is not running. Open Docker Desktop, then try again.")
    with _lock:
        if _fetch["running"]:
            return status()
        _fetch.update(running=True, error="")

    def work() -> None:
        try:
            build_now()
        except RuntimeError as exc:
            _fetch["error"] = str(exc)
        finally:
            _fetch["running"] = False

    threading.Thread(target=work, name="docker-build", daemon=True).start()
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
    name = f"project-athena-{uuid.uuid4().hex[:12]}"
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(*base, *_arguments(work.resolve(), name), stdin=asyncio.subprocess.DEVNULL,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env())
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


async def run_best(code: str, *, work_root: Path, inputs: list[Path] | None = None, timeout: float = sandbox.TIMEOUT_SECONDS,
                   prepare: Callable[[Path], None] | None = None) -> dict[str, Any]:
    """Docker when it is ready and wanted, else the contained process. A
    container Docker could not start falls back to the contained process for
    this run."""
    if await asyncio.to_thread(ready):
        result = await run_python(code, work_root=work_root, inputs=inputs, timeout=timeout, prepare=prepare)
        if not result["dockerFailed"]:
            return result
        sandbox.cleanup(result["work"])
        forget()
    result = await sandbox.run_python(code, work_root=work_root, inputs=inputs, timeout=timeout, prepare=prepare)
    result["box"] = "contained"
    return result


#: Older name, for callers that still use it.
run_unattended = run_best


# Builds and tests: commands in any image, on one folder.

RUN_MEMORY = "4g"
RUN_CPUS = "4"
RUN_PIDS = "1024"
RUN_OUTPUT_LIMIT = 20_000
_IMAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,254}$")
_images: dict[str, float] = {}


def clean_image(raw: Any) -> str:
    """An image name such as node:22 or ghcr.io/owner/name:tag, or ValueError."""
    text = str(raw or "").strip().lower()
    if not _IMAGE_NAME.match(text) or ".." in text or text.startswith(("-", "/")):
        raise ValueError("Name an image, such as node:22 or python:3.12.")
    return text


def has_image(image: str) -> bool:
    """The image is on this computer (asked at most once a minute per image)."""
    with _lock:
        at = _images.get(image)
        if at is not None and time.monotonic() - at < CACHE_SECONDS:
            return True
    found = _call(["image", "inspect", "--format", "{{.Id}}", image], CHECK_SECONDS)
    here = found is not None and found.returncode == 0
    if here:
        with _lock:
            _images[image] = time.monotonic()
    return here


def cache_dir(image: str) -> Path:
    from core import config

    safe = re.sub(r"[^a-z0-9._-]+", "_", image)
    return config.settings.data_dir / "docker-cache" / safe


def _tail(text: str) -> tuple[str, bool]:
    if len(text) <= RUN_OUTPUT_LIMIT:
        return text, False
    return text[-RUN_OUTPUT_LIMIT:], True


def _run_arguments(image: str, commands: str, folder: Path, cache: Path, name: str, *, network: bool) -> list[str]:
    args = ["run", "--rm", "--name", name, "--pull", "never", "--network", "bridge" if network else "none",
            "--memory", RUN_MEMORY, "--memory-swap", RUN_MEMORY, "--cpus", RUN_CPUS, "--pids-limit", RUN_PIDS,
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:exec",
            "-v", f"{folder}:/work", "-v", f"{cache}:/cache", "-w", "/work",
            "-e", "HOME=/cache/home", "-e", "XDG_CACHE_HOME=/cache", "-e", "npm_config_cache=/cache/npm",
            "-e", "PIP_CACHE_DIR=/cache/pip", "-e", "CARGO_HOME=/cache/cargo", "-e", "GOPATH=/cache/go",
            "-e", "GOCACHE=/cache/go-build", "-e", "CI=1"]
    if hasattr(os, "getuid"):
        args += ["--user", f"{os.getuid()}:{os.getgid()}"]
    return [*args, "--entrypoint", "sh", image, "-c", commands]


async def pull(image: str, timeout: float = PULL_SECONDS) -> None:
    """Fetch an image that is not here. Recorded in the egress log."""
    from core import netlog

    host = image.split("/", 1)[0] if "/" in image and ("." in image.split("/", 1)[0] or ":" in image.split("/", 1)[0]) else REGISTRY
    with netlog.purpose("docker"):
        netlog.note_service(host, 443, "docker pull", tls=True)
    done = await asyncio.to_thread(_call, ["pull", image], timeout)
    if done is None:
        raise RuntimeError("Docker did not answer.")
    if done.returncode != 0:
        last = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or [f"Docker could not fetch {image}."]
        raise RuntimeError(last[0][:300])
    with _lock:
        _images[image] = time.monotonic()


async def run_commands(image: str, commands: str, folder: Path, *, network: bool = False, timeout: float = 600.0) -> dict[str, Any]:
    """Run `sh -c commands` in a container of `image`, with `folder` at /work.
    Returns {exit, timedOut, seconds, output, cut, image, network}. A stop of
    the caller kills the container."""
    from core import netlog

    base = command()
    if base is None:
        raise RuntimeError("Docker is not on this computer.")
    if not await asyncio.to_thread(has_image, image):
        await pull(image)
    cache = cache_dir(image)
    (cache / "home").mkdir(parents=True, exist_ok=True)
    if network:
        with netlog.purpose("docker"):
            netlog.note_container(image)
    name = f"project-athena-{uuid.uuid4().hex[:12]}"
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        *base, *_run_arguments(image, commands, folder.resolve(), cache.resolve(), name, network=network),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env())
    timed_out = False
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        timed_out = True
        await asyncio.to_thread(_kill, name)
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        stdout, _ = await process.communicate()
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(_kill, name))
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    output, cut = _tail((stdout or b"").decode("utf-8", "replace"))
    return {"exit": None if timed_out else process.returncode, "timedOut": timed_out, "seconds": round(time.monotonic() - started, 2),
            "output": output, "cut": cut, "image": image, "network": network}
