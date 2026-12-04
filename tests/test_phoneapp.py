"""The phone app's updates (docs/PLAN-mobile.md, stage 7): the computer notes the latest release's
Android app, tells signed-in phones about it, downloads it once through the network guard, checks
it against the release's checksums and serves it to signed-in phones only."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import httpx
import pytest

from src import phoneapp, updates
from tests.test_remote import app_sign_in, bearer, fake, tailnet, turn_on  # noqa: F401

APK = b"PK\x03\x04 a signed Android app" * 100
NAME = "Project-Athena_0.9.2_android.apk"


def release(tag: str = "v0.9.2", names: tuple[str, ...] = (NAME, "SHA256SUMS.txt")) -> dict:
    return {"tag_name": tag, "html_url": "https://evil.example/", "assets": [
        {"name": n, "browser_download_url": f"https://evil.example/{n}"} for n in names]}


def github(*, sums: str | None = None, apk: bytes = APK, seen: list | None = None, latest: dict | None = None) -> httpx.MockTransport:
    sums = f"{hashlib.sha256(apk).hexdigest()}  {NAME}\nabc  other.dmg\n" if sums is None else sums

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        url = str(request.url)
        if url.endswith("/releases/latest"):
            return httpx.Response(200, json=latest or release())
        if url == "https://github.com/twrds/ProjectAthena/releases/download/v0.9.2/SHA256SUMS.txt":
            return httpx.Response(200, text=sums)
        if url == f"https://github.com/twrds/ProjectAthena/releases/download/v0.9.2/{NAME}":
            return httpx.Response(302, headers={"Location": "https://release-assets.githubusercontent.com/x/apk"})
        if url == "https://release-assets.githubusercontent.com/x/apk":
            return httpx.Response(200, content=apk, headers={"content-type": "application/octet-stream"})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def test_the_release_check_notes_the_android_app(env) -> None:
    assert phoneapp.offer() is None
    phoneapp.note(release())
    assert phoneapp.offer() == {"version": "0.9.2", "android": True}
    phoneapp.note(release("v0.9.3", names=("Project-Athena_0.9.3_aarch64.dmg",)))
    assert phoneapp.offer() == {"version": "0.9.3", "android": False}, "a release without the APK offers no Android update"
    phoneapp.note(release("v9.9.9/../evil"))
    assert phoneapp.offer()["version"] == "0.9.3", "a tag that is not a version is ignored"
    phoneapp.note("nonsense")
    assert phoneapp.offer()["version"] == "0.9.3"


def test_the_desktop_apps_daily_check_feeds_it(env, monkeypatch) -> None:
    monkeypatch.setattr(updates, "packaged", lambda: True)
    asyncio.run(updates.check(transport=github(), publish=False))
    assert phoneapp.offer() == {"version": "0.9.2", "android": True}


def test_a_git_copy_asks_for_the_release_only_when_a_phone_is_signed_in(env, monkeypatch) -> None:
    from src import devices

    monkeypatch.setattr(updates, "packaged", lambda: False)
    monkeypatch.setattr(updates, "local", lambda root=None: {"git": False})
    seen: list = []
    monkeypatch.setattr(devices, "anyone", lambda: False)
    asyncio.run(updates.check(transport=github(seen=seen), publish=False))
    assert seen == [] and phoneapp.offer() is None
    monkeypatch.setattr(devices, "anyone", lambda: True)
    asyncio.run(updates.check(transport=github(seen=seen), publish=False))
    assert [str(r.url) for r in seen] == ["https://api.github.com/repos/twrds/ProjectAthena/releases/latest"]
    assert phoneapp.offer() == {"version": "0.9.2", "android": True}


def test_checksum_lines() -> None:
    sha = "a" * 64
    assert phoneapp.expected_sum(f"{sha}  {NAME}\n", NAME) == sha
    assert phoneapp.expected_sum(f"{sha.upper()} *{NAME}\n", NAME) == sha
    assert phoneapp.expected_sum(f"{sha}  other-{NAME}\n", NAME) is None
    assert phoneapp.expected_sum(f"xyz  {NAME}\n", NAME) is None


def test_the_apk_is_downloaded_once_checked_and_kept(env) -> None:
    phoneapp.note(release())
    seen: list = []
    kept = asyncio.run(phoneapp.apk(transport=github(seen=seen)))
    assert kept["path"].read_bytes() == APK and kept["sha256"] == hashlib.sha256(APK).hexdigest()
    assert kept["path"].parent == env["data"] / "phone-app"
    assert all("evil" not in str(r.url) for r in seen), "addresses are made from the tag, not the answer"
    again = asyncio.run(phoneapp.apk(transport=github(seen=seen)))
    assert again["path"] == kept["path"] and len(seen) == 3, "the kept copy is used the second time"


def test_a_new_release_replaces_the_old_copy(env) -> None:
    phoneapp.note(release())
    asyncio.run(phoneapp.apk(transport=github()))
    folder = env["data"] / "phone-app"
    (folder / "Project-Athena_0.9.1_android.apk").write_bytes(b"old")
    phoneapp._keep(NAME, APK, hashlib.sha256(APK).hexdigest())
    assert sorted(p.name for p in folder.iterdir()) == [NAME, "Project-Athena_0.9.2_android.sha256"]


def test_a_wrong_or_missing_checksum_keeps_nothing(env) -> None:
    phoneapp.note(release())
    with pytest.raises(phoneapp.AppDownloadError, match="does not match"):
        asyncio.run(phoneapp.apk(transport=github(sums=f"{'0' * 64}  {NAME}\n")))
    with pytest.raises(phoneapp.AppDownloadError, match="do not list"):
        asyncio.run(phoneapp.apk(transport=github(sums="")))
    assert phoneapp.cached() is None
    assert not (env["data"] / "phone-app" / NAME).exists()


def test_no_apk_in_the_release_is_said(env) -> None:
    from core.exceptions import NotFound

    with pytest.raises(NotFound):
        asyncio.run(phoneapp.apk(transport=github()))
    phoneapp.note(release(names=("SHA256SUMS.txt",)))
    with pytest.raises(NotFound):
        asyncio.run(phoneapp.apk(transport=github()))


def test_the_download_obeys_the_network_guard(env, db) -> None:
    from core.database import set_pref

    set_pref(db, "networkPolicy", "loopback")
    db.commit()
    phoneapp.note(release())
    seen: list = []
    from core.exceptions import AthenaError

    with pytest.raises(AthenaError):
        asyncio.run(phoneapp.apk(transport=github(seen=seen)))
    assert seen == [], "nothing is sent when the internet is off"


def test_a_signed_in_phone_hears_of_the_app_and_downloads_it(client, fake: Path, monkeypatch) -> None:  # noqa: F811
    turn_on(client)
    key = app_sign_in(client)
    assert client.get("/api/session", headers=tailnet()).json()["app"] is None, "not before signing in"
    assert client.get("/api/session", headers=bearer(key)).json()["app"] is None, "not before a check"
    phoneapp.note(release())
    assert client.get("/api/session", headers=bearer(key)).json()["app"] == {"version": "0.9.2", "android": True}
    assert client.get("/api/devices/app", headers=bearer(key)).json() == {
        "version": "0.9.2", "android": True, "size": None, "sha256": None}

    real = phoneapp.apk

    async def fake_apk():
        return await real(transport=github())

    monkeypatch.setattr(phoneapp, "apk", fake_apk)
    answer = client.get("/api/devices/app.apk", headers=bearer(key))
    assert answer.status_code == 200 and answer.content == APK
    assert answer.headers["content-type"] == "application/vnd.android.package-archive"
    assert answer.headers["x-athena-sha256"] == hashlib.sha256(APK).hexdigest()
    info = client.get("/api/devices/app", headers=bearer(key)).json()
    assert info["size"] == len(APK) and info["sha256"] == hashlib.sha256(APK).hexdigest()
    assert client.get("/api/devices/app.apk", headers=tailnet()).status_code == 401, "only signed-in phones"
    assert client.get("/api/devices/app.apk", headers=bearer("wrong")).status_code == 401
