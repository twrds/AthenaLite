"""The phone app's updates (docs/PLAN-mobile.md, stage 7).

Every release carries the Android app, `Project-Athena_<version>_android.apk`, signed with the
project's own key, and its SHA-256 in `SHA256SUMS.txt`. The daily update check (src/updates.py)
notes what the latest release holds, so the computer can tell a signed-in phone that a newer app
is out (`offer()`, in `/api/session`).

When the phone asks for it, the computer downloads the APK from the release once, through the
network guard, checks it against SHA256SUMS.txt and keeps one copy in the data folder
(`phone-app/`). The phone then reads it from the computer (`/api/devices/app.apk`), so the phone
itself never contacts GitHub. Android checks the app's signature before it installs an update.

The addresses are made here from the release's tag, never taken from GitHub's answer.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import httpx

from core import config, netlog
from core.exceptions import AthenaError, NotFound

#: The checksum list every release carries (.github/workflows/release.yml).
SUMS = "SHA256SUMS.txt"
MAX_SUMS = 200_000
MAX_APK = 300_000_000
FOLDER = "phone-app"
HEX = re.compile(r"^[0-9a-f]{64}$")

_info: dict[str, Any] = {"version": None, "tag": None, "android": False}
_locks: dict[int, asyncio.Lock] = {}


class AppDownloadError(AthenaError):
    status_code = 502
    kind = "phone-app"


def android_name(version: str) -> str:
    return f"Project-Athena_{version}_android.apk"


def reset() -> None:
    _info.update(version=None, tag=None, android=False)


def note(release: Any) -> None:
    """Keep what GitHub's latest release holds for phones: its version and whether it has the APK."""
    from src import updates

    if not isinstance(release, dict):
        return
    tag = str(release.get("tag_name") or "")
    if updates.version_key(tag) is None:
        return
    version = tag.lstrip("v")
    names = {str(a.get("name") or "") for a in release.get("assets") or [] if isinstance(a, dict)}
    _info.update(version=version, tag=tag, android=android_name(version) in names)


def offer() -> dict[str, Any] | None:
    """The newest phone app, for `/api/session`: its version and whether Android can update from it."""
    if not _info["version"]:
        return None
    return {"version": _info["version"], "android": bool(_info["android"])}


async def refresh(*, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any] | None:
    """Ask GitHub for the latest release (a copy run from Git has no other reason to). Never raises."""
    from src import updates

    try:
        fetched = await _get(f"{updates.API}/repos/{updates.RELEASES}/releases/latest", transport,
                             updates.MAX_ANSWER, accept_json=True)
        if fetched.status == 200 and not fetched.cut:
            note(json.loads(fetched.body))
    except (AthenaError, ValueError):
        pass
    return offer()


def _folder() -> Path:
    return config.settings.data_dir / FOLDER


def _url(tag: str, name: str) -> str:
    from src import updates

    return f"https://github.com/{updates.RELEASES}/releases/download/{tag}/{name}"


async def _get(url: str, transport: httpx.AsyncBaseTransport | None, max_bytes: int, *, accept_json: bool = False) -> Any:
    from src import updates
    from src.reader import request

    headers = {"User-Agent": "project-athena"}
    if accept_json:
        headers["Accept"] = "application/vnd.github+json"
    with netlog.purpose("update"):
        async with httpx.AsyncClient(transport=transport, trust_env=False, timeout=httpx.Timeout(30, read=120)) as client:
            return await request(client, "GET", url, updates._guard(), headers=headers, label="GitHub",
                                 max_bytes=max_bytes)


def expected_sum(sums: str, name: str) -> str | None:
    """The SHA-256 SHA256SUMS.txt gives for one file (`<hex>  <name>` or `<hex> *<name>`)."""
    for line in sums.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].lstrip("*").strip() == name and HEX.match(parts[0].lower()):
            return parts[0].lower()
    return None


def cached() -> dict[str, Any] | None:
    """The copy kept here for the current release, when it is whole: path, size and SHA-256."""
    version = _info["version"]
    if not version or not _info["android"]:
        return None
    path = _folder() / android_name(version)
    try:
        sha = (path.with_suffix(".sha256")).read_text("utf-8").strip()
        size = path.stat().st_size
    except OSError:
        return None
    if not HEX.match(sha):
        return None
    return {"path": path, "name": path.name, "size": size, "sha256": sha, "version": version}


async def apk(*, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """The Android app of the latest release, downloaded and checked once. Raises when it can't be had."""
    version, tag = _info["version"], _info["tag"]
    if not version or not tag or not _info["android"]:
        raise NotFound("There is no Android app to update to yet. The computer looks once a day.")
    loop = id(asyncio.get_running_loop())
    lock = _locks.setdefault(loop, asyncio.Lock())
    async with lock:
        kept = cached()
        if kept:
            return kept
        name = android_name(version)
        sums = await _get(_url(tag, SUMS), transport, MAX_SUMS)
        if sums.status != 200 or sums.cut:
            raise AppDownloadError(f"GitHub did not send the release's checksums ({sums.status}).")
        want = expected_sum(sums.body.decode("utf-8", "replace"), name)
        if not want:
            raise AppDownloadError("The release's checksums do not list the Android app.")
        got = await _get(_url(tag, name), transport, MAX_APK)
        if got.status != 200:
            raise AppDownloadError(f"GitHub did not send the Android app ({got.status}).")
        if got.cut:
            raise AppDownloadError("The Android app was larger than expected.")
        sha = hashlib.sha256(got.body).hexdigest()
        if sha != want:
            raise AppDownloadError("The downloaded Android app does not match the release's checksum.")
        await asyncio.to_thread(_keep, name, got.body, sha)
        kept = cached()
        if not kept:
            raise AppDownloadError("The Android app could not be kept on this computer.")
        return kept


def _keep(name: str, body: bytes, sha: str) -> None:
    """Write the new copy whole, then remove older ones."""
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    part = folder / f"{name}.part"
    part.write_bytes(body)
    part.replace(path)
    path.with_suffix(".sha256").write_text(sha + "\n", "utf-8")
    for old in folder.iterdir():
        if old.name not in (path.name, path.with_suffix(".sha256").name):
            old.unlink(missing_ok=True)
