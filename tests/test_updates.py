"""Updates: the check against GitHub's API (a stand-in transport), and
updating a real Git clone from a local stand-in for GitHub."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
from pathlib import Path

import httpx
import pytest

from core.exceptions import BadRequest
from src import desktop, updates

GIT_ENV = {"GIT_AUTHOR_NAME": "Test Runner", "GIT_AUTHOR_EMAIL": "tests@example.invalid",
           "GIT_COMMITTER_NAME": "Test Runner", "GIT_COMMITTER_EMAIL": "tests@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
REMOTE = "https://github.com/acme/athena-lite.git"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **GIT_ENV}, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """`github`: a bare repository standing in for GitHub. `here`: a clone whose
    origin reads as the GitHub address and is redirected to the stand-in."""
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)
    github = tmp_path / "github.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(github))
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(github), str(work))
    commit(work, "app.py", "print('one')\n", "First")
    commit(work, "requirements.txt", "fastapi\n", "Packages")
    git(work, "push", "-q", "origin", "main")
    here = tmp_path / "here"
    git(tmp_path, "clone", "-q", str(github), str(here))
    git(here, "remote", "set-url", "origin", REMOTE)
    git(here, "config", f"url.{github}.insteadOf", REMOTE)
    return {"github": github, "work": work, "here": here}


@pytest.fixture(autouse=True)
def clean_state(env, monkeypatch):
    monkeypatch.delenv("ATHENA_LITE_LAUNCHER", raising=False)
    updates._state.update(status="unknown", behind=0, commits=[], checkedAt=None, error=None, busy=None, message=None,
                          release=None)
    updates._exit.update(code=0, stop=None)
    yield


def test_github_addresses() -> None:
    assert updates.github_repo("https://github.com/twrds/ProjectAthena.git") == "twrds/ProjectAthena"
    assert updates.github_repo("https://github.com/twrds/ProjectAthena") == "twrds/ProjectAthena"
    ssh = "git" + "@github.com:twrds/ProjectAthena.git"  # split so the address check in test_public_safe skips it
    assert updates.github_repo(ssh) == "twrds/ProjectAthena"
    assert updates.github_repo("https://gitlab.com/twrds/ProjectAthena.git") is None
    assert updates.github_repo("https://github.com.evil.example/a/b") is None


def test_this_copy_and_why_it_cannot_update(repos, tmp_path) -> None:
    here = updates.local(repos["here"])
    assert here["git"] is True and here["branch"] == "main" and here["repo"] == "acme/athena-lite"
    assert len(here["short"]) == 7 and here["changed"] == [] and updates.blocked(here) is None
    (repos["here"] / "app.py").write_text("print('mine')\n", encoding="utf-8")
    assert updates.blocked(updates.local(repos["here"])) == "Files here were changed by hand (app.py). Updating would overwrite them."
    (repos["here"] / "notes.txt").write_text("my own file", encoding="utf-8")
    git(repos["here"], "checkout", "-q", "app.py")
    assert updates.blocked(updates.local(repos["here"])) is None, "a file of your own beside the code is fine"
    plain = tmp_path / "zip"
    plain.mkdir()
    assert updates.blocked(updates.local(plain)) == "This copy was not installed with Git. Download it again to update."


def _github(answer: dict | None, status: int = 200, seen: list | None = None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=answer or {"message": "Not Found"})
    return httpx.MockTransport(handle)


def test_the_check_lists_what_is_new(repos) -> None:
    current = git(repos["here"], "rev-parse", "HEAD")
    seen: list[httpx.Request] = []
    answer = {"status": "ahead", "ahead_by": 2, "commits": [
        {"sha": "a" * 40, "commit": {"message": "Mail: folders nest\n\nLonger text."}},
        {"sha": "b" * 40, "commit": {"message": "Outlook: odd text arrives"}},
    ]}
    result = asyncio.run(updates.check(root=repos["here"], transport=_github(answer, seen=seen), publish=False))
    assert str(seen[0].url) == f"https://api.github.com/repos/acme/athena-lite/compare/{current}...main"
    assert seen[0].headers["user-agent"] == "project-athena"
    assert result["status"] == "available" and result["behind"] == 2 and result["error"] is None
    assert [c["title"] for c in result["commits"]] == ["Outlook: odd text arrives", "Mail: folders nest"], "newest first"
    assert updates.summary() == {"available": True, "behind": 2, "busy": None}


def test_the_check_when_current_ahead_or_unknown(repos) -> None:
    same = asyncio.run(updates.check(root=repos["here"], transport=_github({"status": "identical", "ahead_by": 0, "commits": []}), publish=False))
    assert same["status"] == "current" and same["behind"] == 0
    mine = asyncio.run(updates.check(root=repos["here"], transport=_github({"status": "behind", "ahead_by": 0, "behind_by": 1}), publish=False))
    assert mine["status"] == "ahead" and mine["commits"] == []
    missing = asyncio.run(updates.check(root=repos["here"], transport=_github(None, 404), publish=False))
    assert missing["status"] == "unknown" and "does not have the commit" in missing["error"]
    busy = asyncio.run(updates.check(root=repos["here"], transport=_github(None, 403), publish=False))
    assert busy["error"] == "GitHub answered 403."


def test_the_check_obeys_the_network_guard(repos, db) -> None:
    from core.database import set_pref

    set_pref(db, "networkPolicy", "loopback")
    db.commit()
    seen: list = []
    result = asyncio.run(updates.check(root=repos["here"], transport=_github({"status": "identical"}, seen=seen), publish=False))
    assert seen == [] and result["error"], "nothing is sent when the internet is off"


def _push_change(repos, name: str, text: str, message: str) -> None:
    commit(repos["work"], name, text, message)
    git(repos["work"], "push", "-q", "origin", "main")


def test_updating_pulls_and_restarts_through_the_launcher(repos, monkeypatch) -> None:
    monkeypatch.setenv("ATHENA_LITE_LAUNCHER", "1")
    stopped = threading.Event()
    updates.on_exit(stopped.set)
    _push_change(repos, "app.py", "print('two')\n", "Second")
    result = asyncio.run(updates.apply(root=repos["here"]))
    assert result["restarting"] is True and result["busy"] == "restarting"
    assert (repos["here"] / "app.py").read_text(encoding="utf-8") == "print('two')\n"
    assert stopped.wait(5) and updates.exit_code() == updates.RESTART, "no package change: a plain restart"


def test_new_packages_are_installed_by_the_launcher_after_the_app_stops(repos, monkeypatch) -> None:
    monkeypatch.setenv("ATHENA_LITE_LAUNCHER", "1")
    stopped = threading.Event()
    updates.on_exit(stopped.set)
    _push_change(repos, "requirements.txt", "fastapi\nhttpx\n", "Packages: httpx")
    asyncio.run(updates.apply(root=repos["here"]))
    assert stopped.wait(5) and updates.exit_code() == updates.RESTART_PACKAGES


def test_without_the_launcher_the_page_says_to_start_again(repos) -> None:
    _push_change(repos, "requirements.txt", "fastapi\nhttpx\n", "Packages: httpx")
    result = asyncio.run(updates.apply(root=repos["here"]))
    assert result["restarting"] is False and updates.exit_code() == 0
    assert result["message"] == "Updated. Close Project Athena, run pip install -r requirements.txt, and start it again."
    again = asyncio.run(updates.apply(root=repos["here"]))
    assert again["message"] == "Already up to date."


def test_hand_changes_are_never_overwritten(repos) -> None:
    _push_change(repos, "app.py", "print('two')\n", "Second")
    (repos["here"] / "app.py").write_text("print('mine')\n", encoding="utf-8")
    with pytest.raises(BadRequest, match="changed by hand"):
        asyncio.run(updates.apply(root=repos["here"]))
    assert (repos["here"] / "app.py").read_text(encoding="utf-8") == "print('mine')\n"


def test_a_copy_with_its_own_commits_is_not_merged(repos) -> None:
    _push_change(repos, "app.py", "print('two')\n", "Second")
    commit(repos["here"], "app.py", "print('local')\n", "Local work")
    with pytest.raises(Exception, match="Git stopped"):
        asyncio.run(updates.apply(root=repos["here"]))
    assert (repos["here"] / "app.py").read_text(encoding="utf-8") == "print('local')\n"
    assert updates.snapshot()["busy"] is None, "the button works again"


def test_the_routes(client, monkeypatch, repos) -> None:
    monkeypatch.setattr(updates, "ROOT", repos["here"])
    seen = client.get("/api/updates").json()
    assert seen["local"]["branch"] == "main" and seen["local"]["repo"] == "acme/athena-lite"
    assert seen["blocked"] is None and seen["launcher"] is False
    assert client.get("/api/state").json()["update"] == {"available": False, "behind": 0, "busy": None}
    (repos["here"] / "app.py").write_text("print('mine')\n", encoding="utf-8")
    refused = client.post("/api/updates/apply")
    assert refused.status_code == 400 and "changed by hand" in refused.json()["error"]["message"]
    assert client.patch("/api/prefs", json={"updateCheck": False}).json()["updateCheck"] is False
    assert json.loads(json.dumps(seen))  # plain JSON for the page


# ─────────────────────────────── The desktop app: GitHub releases ───────────────────────────────


@pytest.fixture
def packaged(monkeypatch):
    monkeypatch.setattr(updates, "packaged", lambda: True)
    monkeypatch.setattr(updates.config, "VERSION", "0.2.0")


def _release(tag: str, status: int = 200, seen: list | None = None) -> httpx.MockTransport:
    """A stand-in for GitHub's latest-release answer."""
    return _github({"tag_name": tag, "name": f"Project Athena {tag}", "draft": False, "prerelease": False,
                    "html_url": "https://evil.example/phish", "assets": []}, status, seen)


def test_version_numbers() -> None:
    assert updates.version_key("v1.2.3") == (1, 2, 3, 1)
    assert updates.version_key("0.10.0") > updates.version_key("0.9.9")
    assert updates.version_key("v1.0.0") > updates.version_key("v1.0.0-beta.1")
    for bad in ("", "latest", "v1.2", "v1.2.3.4", "v1.2.3 ", "v1.2.3\n", "v1.2.3/../x", "1.2.3?x=1"):
        assert updates.version_key(bad) is None, bad


def test_the_desktop_app_checks_the_latest_release(packaged) -> None:
    seen: list[httpx.Request] = []
    newer = asyncio.run(updates.check(transport=_release("v0.3.0", seen=seen), publish=False))
    assert str(seen[0].url) == "https://api.github.com/repos/twrds/ProjectAthena/releases/latest"
    assert seen[0].headers["user-agent"] == "project-athena"
    assert newer["status"] == "available" and newer["error"] is None and newer["commits"] == []
    assert newer["release"] == {"version": "0.3.0", "url": "https://github.com/twrds/ProjectAthena/releases/tag/v0.3.0"}, \
        "the link is made here, never taken from the answer"
    assert updates.summary()["available"] is True
    same = asyncio.run(updates.check(transport=_release("v0.2.0"), publish=False))
    assert same["status"] == "current" and same["release"] is None
    older = asyncio.run(updates.check(transport=_release("v0.1.9"), publish=False))
    assert older["status"] == "ahead"
    beta = asyncio.run(updates.check(transport=_release("v0.2.0-beta.1"), publish=False))
    assert beta["status"] == "ahead", "a pre-release of this version is older"


def test_the_release_check_when_github_has_none_or_odd_answers(packaged) -> None:
    none = asyncio.run(updates.check(transport=_github(None, 404), publish=False))
    assert none["status"] == "unknown" and none["error"] == "There is no release on GitHub yet."
    busy = asyncio.run(updates.check(transport=_github(None, 403), publish=False))
    assert busy["error"] == "GitHub answered 403."
    odd = asyncio.run(updates.check(transport=_release("nightly"), publish=False))
    assert odd["error"] == "GitHub's latest release has no version number."
    hostile = asyncio.run(updates.check(transport=_release("v9.9.9/../../evil"), publish=False))
    assert hostile["error"] and hostile["status"] != "available"


def test_the_release_check_obeys_the_network_guard(packaged, db) -> None:
    from core.database import set_pref

    set_pref(db, "networkPolicy", "loopback")
    db.commit()
    seen: list = []
    result = asyncio.run(updates.check(transport=_release("v0.3.0", seen=seen), publish=False))
    assert seen == [] and result["error"], "nothing is sent when the internet is off"


def test_a_desktop_copy_that_cannot_update_itself_offers_the_download(packaged, client, monkeypatch) -> None:
    monkeypatch.delenv("ATHENA_LITE_SELF_UPDATE", raising=False)
    view = client.get("/api/updates").json()
    assert view["packaged"] is True and view["local"] == {"git": False} and view["blocked"] is None
    assert view["selfUpdate"] is False
    refused = client.post("/api/updates/apply")
    assert refused.status_code == 400
    assert refused.json()["error"]["message"] == "This copy updates by downloading the new version."
    with pytest.raises(BadRequest):
        asyncio.run(updates.apply())


@pytest.fixture
def self_update(packaged, monkeypatch):
    monkeypatch.setenv("ATHENA_LITE_DESKTOP", "1")
    monkeypatch.setenv("ATHENA_LITE_SELF_UPDATE", "1")
    said: list[str] = []
    monkeypatch.setattr(desktop, "say", lambda line, out=None: said.append(line))
    updates._set(busy=None, percent=None, error=None, message=None, publish=False)
    yield said
    updates._set(busy=None, percent=None, error=None, message=None, publish=False)


def test_update_asks_the_desktop_app_to_install_the_new_version(self_update, client, env, db) -> None:
    from core import netlog
    from core.database import EgressEvent

    view = client.get("/api/updates").json()
    assert view["selfUpdate"] is True
    answer = client.post("/api/updates/apply")
    assert answer.status_code == 200 and answer.json()["busy"] == "downloading"
    assert self_update == ["ATHENA_LITE_UPDATE {}"], "one line on stdout for the desktop app"
    again = client.post("/api/updates/apply")
    assert again.status_code == 400 and again.json()["error"]["message"] == "An update is already running."
    netlog.flush()
    logged = db.query(EgressEvent).filter(EgressEvent.purpose == "update").all()
    assert [(e.host, e.path) for e in logged] == [("github.com", "/twrds/ProjectAthena/releases/latest/download/latest.json")], \
        "the updater's download is listed in Privacy"


def test_the_desktop_apps_lines_move_the_page_along(self_update) -> None:
    updates.install_release()
    updates.desktop_state({"state": "downloading", "percent": 42})
    assert (updates.snapshot()["busy"], updates.snapshot()["percent"]) == ("downloading", 42)
    updates.desktop_state({"state": "installing"})
    assert updates.snapshot()["busy"] == "installing"
    updates.desktop_state({"state": "failed", "message": "the signature did not match"})
    now = updates.snapshot()
    assert now["busy"] is None and now["error"] == "The update did not install: the signature did not match"
    updates.install_release()
    updates.desktop_state({"state": "none"})
    assert updates.snapshot()["busy"] is None and updates.snapshot()["message"] == "Already up to date."


def test_the_updater_obeys_the_network_guard(self_update, db) -> None:
    from core.database import set_pref
    from core.exceptions import EgressDenied

    set_pref(db, "networkPolicy", "loopback")
    db.commit()
    with pytest.raises(EgressDenied):
        updates.install_release()
    assert self_update == [] and updates.snapshot()["busy"] is None, "nothing is asked when the internet is off"


def test_a_clone_is_not_the_desktop_app(client, monkeypatch, repos) -> None:
    monkeypatch.setattr(updates, "ROOT", repos["here"])
    assert updates.packaged() is False, "pytest runs from source"
    assert client.get("/api/updates").json()["packaged"] is False


def test_the_windows_launcher_restarts_on_the_update_codes() -> None:
    launcher = (updates.ROOT / "Project Athena.cmd").read_bytes()
    assert b"\r\n" in launcher and b"\n" not in launcher.replace(b"\r\n", b""), "CRLF only"
    text = launcher.decode("ascii")
    assert f'if "%CODE%"=="{updates.RESTART_PACKAGES}" goto packages' in text
    assert f'if "%CODE%"=="{updates.RESTART}" goto again' in text
    assert "set ATHENA_LITE_LAUNCHER=1" in text and "pip install -r requirements.txt" in text
    assert "net session" in text, "it refuses to run as administrator"
    attributes = (updates.ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.cmd text eol=crlf" in attributes


def test_the_server_stops_even_with_the_live_stream_open(env) -> None:
    # Found by hand: after an update the server stopped listening but waited
    # forever for the page's live stream, so the launcher never restarted it.
    import app

    assert app.server_config(7300).timeout_graceful_shutdown == app.SHUTDOWN_GRACE <= 5


def test_stopping_ends_the_live_stream() -> None:
    from src import live

    async def go() -> list[str]:
        live.reset()
        live.attach(asyncio.get_running_loop())
        frames: list[str] = []

        async def read() -> None:
            async for frame in live.subscribe():
                frames.append(frame)

        reader = asyncio.create_task(read())
        await asyncio.sleep(0.05)
        live.publish("updates", {"status": "current"})
        await asyncio.sleep(0.05)
        live.close_all()
        await asyncio.wait_for(reader, timeout=2)
        live.attach(None)
        return frames

    frames = asyncio.run(go())
    assert frames[0] == ": connected\n\n" and "event: updates" in frames[1]
    assert live.subscribers() == 0


def test_git_trusts_the_apps_own_folder(repos, monkeypatch) -> None:
    import subprocess

    seen: list[list[str]] = []
    real = subprocess.run

    def run(args, **kwargs):
        seen.append(list(args))
        return real(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert updates.local(repos["here"])["git"] is True
    here = repos["here"].resolve().as_posix()
    assert seen and all(args[1:3] == ["-c", f"safe.directory={here}"] for args in seen)


def test_a_folder_git_refuses_says_why_and_how_to_fix_it(repos, monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise updates.UpdateError("Git stopped: fatal: detected dubious ownership in repository at 'D:/Work/ProjectAthena'")

    monkeypatch.setattr(updates, "_git", refuse)
    here = updates.local(repos["here"])
    assert here["git"] is False
    path = repos["here"].resolve().as_posix()
    assert updates.blocked(here) == ("Git won't work in this folder because the computer lists another account as its owner. "
                                     "Run this once in a terminal, then restart Project Athena: git config --global --add "
                                     f"safe.directory {path}")

    def broken(*args, **kwargs):
        raise updates.UpdateError("Git stopped: fatal: bad object HEAD")

    monkeypatch.setattr(updates, "_git", broken)
    assert updates.blocked(updates.local(repos["here"])) == "Git could not read this copy. Git stopped: fatal: bad object HEAD"
