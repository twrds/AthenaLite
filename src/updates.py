"""Updates: is there newer code on GitHub, and taking it with one click.

Project Athena runs from a Git clone. The check asks GitHub's API how the branch
on GitHub compares with the commit running here: one request, through the
network guard, listed in Settings, Privacy. It runs at start and once a day
while the `updateCheck` preference is on, and when the person asks.

Updating is `git pull --ff-only` with Git sent through the egress proxy, so it
meets the same guard and log. Then the app restarts: it exits with
`RESTART` (or `RESTART_PACKAGES` when requirements.txt changed) and the
launcher, `Project Athena.cmd`, installs the new packages while nothing is
running (Windows locks a package in use) and starts it again. Started any
other way, the page says to start it again.

There is no update when files here were changed by hand, when this copy has
commits GitHub does not, or when it was not installed with Git.

The desktop app (the packaged backend, see src/desktop.py) has no Git clone.
It asks GitHub for the latest release of `RELEASES` instead, with the same
guard, log and daily switch. When a newer version is out, Update asks the
desktop app to install it (`desktop.UPDATE`): its updater downloads the new
version from the release, checks it against the public key built into the
app, installs it and starts again, telling the page how far it got. A copy
that cannot update itself (a .deb or .rpm install on Linux) offers "Download
the new version", which opens the release page.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from core import config, netlog
from core.database import SessionLocal, get_pref
from core.exceptions import AthenaError, BadRequest

log = logging.getLogger("athena.updates")

ROOT = Path(__file__).resolve().parent.parent

#: Exit codes the launcher understands.
RESTART = 75
RESTART_PACKAGES = 76

API = "https://api.github.com"
#: Where the installers are published.
RELEASES = "twrds/ProjectAthena"
#: What the desktop app's updater reads: the list of the latest release's
#: files and signatures, then the file itself (GitHub sends it from its file host).
UPDATER_URLS = (f"https://github.com/{RELEASES}/releases/latest/download/latest.json",
                "https://release-assets.githubusercontent.com/", "https://objects.githubusercontent.com/")
#: A release tag: v1.2.3, maybe with a suffix (v1.2.3-beta.1).
TAG = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})([-+][0-9A-Za-z.-]{1,40})?$")
DAY_SECONDS = 24 * 3600
FIRST_CHECK_SECONDS = 15
GIT_TIMEOUT = 120
SHOWN_COMMITS = 20
#: The comparison lists changed files too, which can be large after many commits.
MAX_ANSWER = 12_000_000

_lock = threading.Lock()
_state: dict[str, Any] = {"status": "unknown", "behind": 0, "commits": [], "checkedAt": None, "error": None,
                          "busy": None, "message": None, "release": None, "percent": None}
_exit: dict[str, Any] = {"code": 0, "stop": None}


class UpdateError(AthenaError):
    status_code = 409
    kind = "update"


# ─────────────────────────────── This copy ───────────────────────────────


def _git(*args: str, env: dict[str, str] | None = None, timeout: int = GIT_TIMEOUT, root: Path | None = None) -> str:
    """Run Git here. A failure is a sentence."""
    git = shutil.which("git")
    if git is None:
        raise UpdateError("Git is not installed on this computer.")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # Git refuses a folder Windows (or the file system) lists as another
    # account's ("dubious ownership"). This is the app's own folder, and its
    # code already runs from here, so these calls trust it (Git 2.39 and later
    # read safe.directory from the command line; `blocked` explains the rest).
    here = Path(root or ROOT).resolve().as_posix()
    try:
        done = subprocess.run([git, "-c", f"safe.directory={here}", *args], cwd=root or ROOT, env={**os.environ, **(env or {})}, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=flags,
                              check=False)
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("Git took too long to answer.") from exc
    if done.returncode != 0:
        detail = " ".join((done.stderr or done.stdout or "").split())[:300]
        raise UpdateError(f"Git stopped: {detail}" if detail else "Git stopped.")
    return done.stdout.strip()


def github_repo(url: str) -> str | None:
    """owner/name from a GitHub remote address, else None."""
    match = re.match(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$",
                     (url or "").strip())
    return f"{match.group(1)}/{match.group(2)}" if match else None


def local(root: Path | None = None) -> dict[str, Any]:
    """What is running here: commit, branch, the GitHub repository, and any
    file changed by hand. `git` is False when this is not a Git clone."""
    root = root or ROOT
    if not (root / ".git").exists() or shutil.which("git") is None:
        return {"git": False}
    try:
        commit = _git("rev-parse", "HEAD", root=root)
        branch = _git("rev-parse", "--abbrev-ref", "HEAD", root=root)
        stamp = _git("log", "-1", "--format=%ct", root=root)
        remote = _git("config", "--get", "remote.origin.url", root=root) if branch != "HEAD" else ""
        changed = _git("status", "--porcelain", "--untracked-files=no", root=root)
    except UpdateError as exc:
        log.info("reading this copy failed: %s", exc.message)
        return {"git": False, "error": exc.message, "path": Path(root).resolve().as_posix()}
    return {
        "git": True, "commit": commit, "short": commit[:7], "branch": "" if branch == "HEAD" else branch,
        "dateMs": int(stamp) * 1000 if stamp.isdigit() else None, "repo": github_repo(remote),
        # " M app.py" or "M  app.py": the status letters, then the path.
        "changed": [line.split(None, 1)[-1] for line in changed.splitlines() if line.strip()],
    }


def blocked(here: dict[str, Any]) -> str | None:
    """Why this copy cannot update itself, or None."""
    if not here.get("git") and here.get("error"):
        if "dubious ownership" in here["error"]:
            return ("Git won't work in this folder because the computer lists another account as its owner. Run this "
                    f"once in a terminal, then restart Project Athena: git config --global --add safe.directory {here['path']}")
        return f"Git could not read this copy. {here['error']}"
    if not here.get("git"):
        return "This copy was not installed with Git. Download it again to update."
    if not here.get("branch"):
        return "This copy is not on a branch, so it does not follow one."
    if not here.get("repo"):
        return "This copy does not come from GitHub."
    if here.get("changed"):
        names = ", ".join(here["changed"][:3]) + (" and more" if len(here["changed"]) > 3 else "")
        return f"Files here were changed by hand ({names}). Updating would overwrite them."
    return None


def under_launcher() -> bool:
    return os.environ.get("ATHENA_LITE_LAUNCHER", "") == "1"


def packaged() -> bool:
    """The desktop app: updates come as a new download, not through Git."""
    from src import desktop

    return desktop.packaged()


def version_key(text: str) -> tuple[int, int, int, int] | None:
    """(major, minor, patch, 1 for a release or 0 for a pre-release), or None."""
    match = TAG.fullmatch(text or "")
    if not match:
        return None
    suffix = match.group(4) or ""
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), 0 if suffix.startswith("-") else 1


# ─────────────────────────────── The check ───────────────────────────────


def _guard() -> Any:
    from src import chat

    db = SessionLocal()
    try:
        return chat.guard_for(db)
    finally:
        db.close()


async def check(*, root: Path | None = None, transport: httpx.AsyncBaseTransport | None = None,
                publish: bool = True) -> dict[str, Any]:
    """Ask GitHub how its branch compares with this copy. Keeps and returns the result."""
    from src.reader import request

    if packaged():
        return await check_release(transport=transport, publish=publish)
    from src import devices, phoneapp

    if devices.anyone():
        # A copy run from Git checks commits, but a signed-in phone still wants to hear about its app.
        await phoneapp.refresh(transport=transport)
    here = await asyncio.to_thread(local, root)
    if not here.get("git") or not here.get("repo") or not here.get("branch"):
        return _set(status="unknown", behind=0, commits=[], error=blocked(here), checkedAt=_now(), publish=publish)
    url = f"{API}/repos/{here['repo']}/compare/{here['commit']}...{here['branch']}"
    try:
        with netlog.purpose("update"):
            async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=20) as client:
                fetched = await request(client, "GET", url, _guard(), headers={
                    "Accept": "application/vnd.github+json", "User-Agent": "project-athena"}, label="GitHub",
                    max_bytes=MAX_ANSWER)
    except AthenaError as exc:
        return _set(error=exc.message, checkedAt=_now(), publish=publish)
    if fetched.status == 404:
        return _set(status="unknown", behind=0, commits=[], checkedAt=_now(), publish=publish,
                    error="GitHub does not have the commit running here, so there is nothing to compare.")
    if fetched.status != 200:
        return _set(error=f"GitHub answered {fetched.status}.", checkedAt=_now(), publish=publish)
    if fetched.cut:
        return _set(error="GitHub's answer was too long to read.", checkedAt=_now(), publish=publish)
    try:
        data = json.loads(fetched.body)
    except ValueError:
        return _set(error="GitHub's answer could not be read.", checkedAt=_now(), publish=publish)
    status = {"ahead": "available", "identical": "current", "behind": "ahead", "diverged": "diverged"}.get(
        str(data.get("status")), "unknown")
    commits = [{
        "sha": str(c.get("sha") or "")[:7],
        "title": str((c.get("commit") or {}).get("message") or "").split("\n", 1)[0][:200],
    } for c in reversed(data.get("commits") or [])][:SHOWN_COMMITS]
    behind = int(data.get("ahead_by") or 0) if status == "available" else 0
    return _set(status=status, behind=behind, commits=commits if status == "available" else [], error=None,
                checkedAt=_now(), publish=publish)


async def check_release(*, transport: httpx.AsyncBaseTransport | None = None, publish: bool = True) -> dict[str, Any]:
    """The desktop app: is GitHub's latest release newer than this version?"""
    from src.reader import request

    url = f"{API}/repos/{RELEASES}/releases/latest"
    try:
        with netlog.purpose("update"):
            async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=20) as client:
                fetched = await request(client, "GET", url, _guard(), headers={
                    "Accept": "application/vnd.github+json", "User-Agent": "project-athena"}, label="GitHub",
                    max_bytes=MAX_ANSWER)
    except AthenaError as exc:
        return _set(error=exc.message, checkedAt=_now(), publish=publish)
    if fetched.status == 404:
        return _set(status="unknown", release=None, checkedAt=_now(), publish=publish,
                    error="There is no release on GitHub yet.")
    if fetched.status != 200:
        return _set(error=f"GitHub answered {fetched.status}.", checkedAt=_now(), publish=publish)
    try:
        data = json.loads(fetched.body)
        tag = str(data.get("tag_name") or "")
    except (ValueError, AttributeError):
        return _set(error="GitHub's answer could not be read.", checkedAt=_now(), publish=publish)
    from src import phoneapp

    phoneapp.note(data)
    latest, here = version_key(tag), version_key(config.VERSION)
    if latest is None or here is None:
        return _set(error="GitHub's latest release has no version number.", checkedAt=_now(), publish=publish)
    status = "available" if latest > here else "current" if latest == here else "ahead"
    release = None
    if status == "available":
        # The link is made here, never taken from the answer.
        release = {"version": tag.lstrip("v"), "url": f"https://github.com/{RELEASES}/releases/tag/{tag}"}
    return _set(status=status, behind=0, commits=[], release=release, error=None, checkedAt=_now(), publish=publish)


def _now() -> int:
    return int(time.time() * 1000)


def _set(*, publish: bool = True, **changes: Any) -> dict[str, Any]:
    with _lock:
        _state.update(changes)
        snapshot = dict(_state)
    if publish:
        from src import live

        live.publish("updates", {"status": snapshot["status"], "busy": snapshot["busy"], "percent": snapshot["percent"]})
    return snapshot


def snapshot() -> dict[str, Any]:
    with _lock:
        return dict(_state)


def view(root: Path | None = None) -> dict[str, Any]:
    """Everything the Settings page shows."""
    if packaged():
        from src import desktop

        return {**snapshot(), "local": {"git": False}, "packaged": True, "blocked": None, "launcher": False,
                "selfUpdate": desktop.self_update()}
    here = local(root)
    return {**snapshot(), "local": {k: here.get(k) for k in ("git", "short", "branch", "dateMs", "repo")},
            "packaged": False, "blocked": blocked(here), "launcher": under_launcher()}


def summary() -> dict[str, Any]:
    """For the boot state and the rail: no Git calls."""
    current = snapshot()
    return {"available": current["status"] == "available", "behind": current["behind"], "busy": current["busy"]}


# ─────────────────────────────── Updating ───────────────────────────────


async def apply(*, root: Path | None = None) -> dict[str, Any]:
    """Pull the new commits and restart. Refuses rather than overwrite anything."""
    from src.egressproxy import EgressProxy

    if packaged():
        return install_release()
    here = await asyncio.to_thread(local, root)
    reason = blocked(here)
    if reason:
        raise BadRequest(reason)
    with _lock:
        if _state["busy"]:
            raise BadRequest("An update is already running.")
        _state["busy"] = "updating"
    _set(message=None)
    proxy = EgressProxy(guard_factory=_guard, purpose="update")
    try:
        await proxy.start()
        before = here["commit"]
        await asyncio.to_thread(_git, "pull", "--ff-only", "origin", here["branch"], env=proxy.env(), root=root)
        after = await asyncio.to_thread(_git, "rev-parse", "HEAD", root=root)
        packages = bool(before != after and await asyncio.to_thread(
            _git, "diff", "--name-only", before, after, "--", "requirements.txt", root=root))
    except Exception:
        _set(busy=None)  # the button works again
        raise
    finally:
        await proxy.stop()
    if before == after:
        return _set(busy=None, status="current", behind=0, commits=[], message="Already up to date.")
    if under_launcher():
        _set(busy="restarting", status="current", behind=0, commits=[])
        request_restart(packages=packages)
        return {**snapshot(), "restarting": True}
    message = "Updated. Close Project Athena and start it again."
    if packages:
        message = "Updated. Close Project Athena, run pip install -r requirements.txt, and start it again."
    return {**_set(busy=None, status="current", behind=0, commits=[], message=message), "restarting": False}


def install_release() -> dict[str, Any]:
    """The desktop app: ask its updater to install the new version."""
    from src import desktop

    if not desktop.self_update():
        raise BadRequest("This copy updates by downloading the new version.")
    from core.egress import assert_allowed

    with _lock:
        if _state["busy"]:
            raise BadRequest("An update is already running.")
        _state["busy"] = "downloading"
    # The desktop app's updater fetches these itself: the guard decides first,
    # and Privacy lists them like every other request.
    try:
        guard = _guard()
        for url in UPDATER_URLS:
            assert_allowed(url, guard)
    except Exception:
        _set(busy=None)
        raise
    with netlog.purpose("update"):
        netlog.note_outside("GET", UPDATER_URLS[0], "the desktop app's updater: the new version and its signature")
    _set(percent=0, message=None, error=None)
    desktop.say(f"{desktop.UPDATE} {{}}")
    return {**snapshot(), "restarting": False}


def desktop_state(data: dict[str, Any]) -> None:
    """How the desktop app's install is going: downloading (with percent),
    installing, restarting, none (nothing newer) or failed."""
    state = str(data.get("state") or "")
    if state == "downloading":
        percent = data.get("percent")
        _set(busy="downloading", percent=int(percent) if isinstance(percent, (int, float)) else None)
    elif state == "installing":
        _set(busy="installing", percent=100)
    elif state == "restarting":
        _set(busy="restarting", percent=None)
    elif state == "none":
        _set(busy=None, percent=None, status="current", release=None, message="Already up to date.")
    elif state == "failed":
        reason = " ".join(str(data.get("message") or "").split())[:300] or "it did not say why"
        _set(busy=None, percent=None, error=f"The update did not install: {reason}")


def on_exit(stop: Callable[[], None]) -> None:
    """app.py hands over how to stop the server."""
    _exit["stop"] = stop


def exit_code() -> int:
    return int(_exit["code"])


def request_restart(*, packages: bool, delay: float = 0.5) -> None:
    """Stop the server soon (the answer goes out first); the launcher starts it again."""
    _exit["code"] = RESTART_PACKAGES if packages else RESTART
    stop = _exit["stop"]
    if stop is None:
        return
    timer = threading.Timer(delay, stop)
    timer.daemon = True
    timer.start()


# ─────────────────────────────── Once a day ───────────────────────────────


def wanted() -> bool:
    if os.environ.get("ATHENA_LITE_UPDATE_CHECK", "1") == "0":
        return False
    db = SessionLocal()
    try:
        return bool(get_pref(db, "updateCheck", True))
    finally:
        db.close()


async def loop(first: float = FIRST_CHECK_SECONDS, every: float = DAY_SECONDS) -> None:
    """At start (after a short wait) and then once a day, while the preference is on."""
    await asyncio.sleep(first)
    while True:
        if wanted():
            with contextlib.suppress(Exception):
                await check()
        await asyncio.sleep(every)


def main(argv: list[str]) -> int:
    """`python -m src.updates`: what this copy is and whether GitHub has newer code."""
    here = local()
    print(json.dumps({**here, "blocked": blocked(here)}, indent=2))
    result = asyncio.run(check(publish=False))
    print(json.dumps({k: result[k] for k in ("status", "behind", "error")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
