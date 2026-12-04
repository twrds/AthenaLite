"""Remote access (docs/PLAN-project-athena.md, part 2): finding Tailscale,
`tailscale serve`, the address check, device sign-in and what only the host may change."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

FAKE = Path(__file__).resolve().parent / "fake_tailscale.py"
TAILNET = "mini.tail1234.ts.net"


@pytest.fixture
def fake(env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from src import devices, remote

    state = tmp_path / "tailscale"
    state.mkdir()
    monkeypatch.setenv("FAKE_TAILSCALE_DIR", str(state))
    monkeypatch.setattr(remote, "override", [sys.executable, str(FAKE)])
    remote.load(None)
    devices.reset()
    yield state
    remote.load(None)
    devices.reset()


def calls(state: Path) -> list[list[str]]:
    path = state / "calls.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def tailnet(extra: dict[str, str] | None = None, key: str = "") -> dict[str, str]:
    """Headers as `tailscale serve` passes a request on."""
    headers = {"Host": TAILNET, "X-Forwarded-For": "100.64.0.7", "X-Forwarded-Proto": "https",
               "Tailscale-User-Login": "sam@example.com"}
    if key:
        headers["Cookie"] = f"pa_device={key}"
    return {**headers, **(extra or {})}


def turn_on(client, kind: str = "tailscale") -> dict:
    response = client.post("/api/remote/on", json={"kind": kind})
    assert response.status_code == 200, response.text
    return response.json()


def sign_in(client, name: str = "Sam's phone") -> str:
    code = client.post("/api/devices/code").json()["code"]
    client.cookies.clear()
    response = client.post("/api/devices/signin", json={"code": code, "name": name}, headers=tailnet())
    assert response.status_code == 200, response.text
    key = response.cookies.get("pa_device")
    client.cookies.clear()
    assert key
    return key


# Finding Tailscale and its state.


def test_found_outside_path(env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import remote

    place = tmp_path / "Tailscale.app" / "Contents" / "MacOS"
    place.mkdir(parents=True)
    name = "tailscale.exe" if os.name == "nt" else "Tailscale"
    binary = place / name
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(remote, "places_override", [tmp_path / "missing", place])
    found = remote.find()
    assert found is not None and found.samefile(binary)


def test_not_installed(env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src import remote

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(remote, "places_override", [])
    monkeypatch.setattr(remote, "override", None)
    assert remote.status()["installed"] is False


def test_status_reads_the_tailnet_name(fake: Path) -> None:
    from src import remote

    found = remote.status(7300)
    assert found["installed"] and found["running"]
    assert found["dnsName"] == TAILNET and found["hostName"] == "mini"
    assert found["serving"] == {"https": False, "http": False}
    (fake / "logged-out").touch()
    assert remote.status(7300)["running"] is False


def test_addresses_and_names() -> None:
    from src import remote

    assert remote.address("tailscale", "mini.tail1234.ts.net.") == "https://mini.tail1234.ts.net"
    assert remote.address("headscale", "Mini.Home.Arpa") == "http://mini.home.arpa"
    assert remote.hosts_for("mini.tail1234.ts.net.") == ("mini.tail1234.ts.net", "mini")
    assert remote.qr_svg("https://mini.tail1234.ts.net").startswith("<svg")


# Turning it on and off.


def test_tailscale_serves_https_to_this_port_only(client, fake: Path) -> None:
    data = turn_on(client)
    assert data["on"] and data["address"] == f"https://{TAILNET}"
    assert data["qr"].startswith("<svg")
    assert data["tailscale"]["serving"]["https"] is True
    assert ["serve", "--bg", "http://127.0.0.1:7300"] in calls(fake)
    # A phone finds nothing once the window closes, unless Project Athena keeps running.
    assert client.get("/api/background").json()["keepRunning"] is True
    data = client.post("/api/remote/off").json()
    assert data["on"] is False and data["tailscale"]["serving"]["https"] is False
    assert ["serve", "--https=443", "off"] in calls(fake)


def test_headscale_serves_plain_http(client, fake: Path) -> None:
    data = turn_on(client, "headscale")
    assert data["address"] == f"http://{TAILNET}"
    assert ["serve", "--bg", "--http=80", "http://127.0.0.1:7300"] in calls(fake)
    client.post("/api/remote/off")
    assert ["serve", "--http=80", "off"] in calls(fake)


def test_https_certificates_off_gives_the_link(client, fake: Path) -> None:
    (fake / "https-off").touch()
    response = client.post("/api/remote/on", json={"kind": "tailscale"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["link"] == "https://login.tailscale.com/f/serve?node=abc123"
    assert "HTTPS certificates" in error["message"]
    assert client.get("/api/remote").json()["on"] is False


def test_signed_out_tailscale_is_said(client, fake: Path) -> None:
    (fake / "logged-out").touch()
    response = client.post("/api/remote/on", json={"kind": "tailscale"})
    assert response.status_code == 400 and "sign in" in response.json()["error"]["message"]


def test_kind_cannot_change_while_on(client, fake: Path) -> None:
    turn_on(client)
    assert client.patch("/api/remote", json={"kind": "headscale"}).status_code == 400
    client.post("/api/remote/off")
    assert client.patch("/api/remote", json={"kind": "headscale"}).json()["kind"] == "headscale"
    assert client.patch("/api/remote", json={"kind": "zerotier"}).status_code == 400


# The address check.


def test_tailnet_name_refused_while_off(client, fake: Path) -> None:
    response = client.get("/api/session", headers=tailnet())
    assert response.status_code == 403 and response.json()["error"]["kind"] == "forbidden-host"


def test_other_names_still_refused_while_on(client, fake: Path) -> None:
    turn_on(client)
    assert client.get("/api/session", headers=tailnet({"Host": "evil.example"})).status_code == 403
    assert client.get("/api/session", headers=tailnet({"Host": "mini"})).status_code == 200


def test_a_device_sees_only_the_page_and_signing_in(client, fake: Path) -> None:
    turn_on(client)
    client.cookies.clear()
    session = client.get("/api/session", headers=tailnet()).json()
    assert session["remote"] is True and session["signedIn"] is False
    assert client.get("/", headers=tailnet()).status_code == 200
    assert client.get("/static/js/main.js", headers=tailnet()).status_code == 200
    for path in ("/api/state", "/api/chat/sessions", "/api/vault/tree", "/api/live"):
        response = client.get(path, headers=tailnet())
        assert response.status_code == 401 and response.json()["error"]["kind"] == "signin", path


def test_passed_on_counts_as_remote_even_as_localhost(client, fake: Path) -> None:
    """`tailscale serve` marks what it passes on: such a request never counts as this computer."""
    turn_on(client)
    response = client.get("/api/state", headers={"Host": "127.0.0.1:7300", "X-Forwarded-For": "100.64.0.7"})
    assert response.status_code == 403


def test_this_computer_needs_no_code(client, fake: Path) -> None:
    turn_on(client)
    assert client.get("/api/state").status_code == 200
    session = client.get("/api/session").json()
    assert session["remote"] is False and session["signedIn"] is True
    assert client.post("/api/devices/signin", json={"code": "123456"}).status_code == 400


# Signing in.


def test_sign_in_with_the_code(client, fake: Path) -> None:
    turn_on(client)
    code = client.post("/api/devices/code").json()
    assert len(code["code"]) == 6 and code["seconds"] == 120
    client.cookies.clear()
    response = client.post("/api/devices/signin", json={"code": code["code"], "name": "Sam's phone"}, headers=tailnet())
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    key = response.cookies.get("pa_device")
    client.cookies.clear()
    assert client.get("/api/state", headers=tailnet(key=key)).status_code == 200
    session = client.get("/api/session", headers=tailnet(key=key)).json()
    assert session["signedIn"] and session["device"]["name"] == "Sam's phone"
    # The code works once.
    again = client.post("/api/devices/signin", json={"code": code["code"]}, headers=tailnet())
    assert again.status_code == 400 and again.json()["error"]["kind"] == "no-code"
    listed = client.get("/api/devices").json()["devices"]
    assert [d["name"] for d in listed] == ["Sam's phone"] and listed[0]["login"] == "sam@example.com"


def test_only_the_hash_of_the_key_is_kept(client, fake: Path, db) -> None:
    from core.database import Device

    turn_on(client)
    key = sign_in(client)
    row = db.query(Device).one()
    assert key not in row.key_hash and len(row.key_hash) == 64


def test_plain_http_cookie_is_not_secure(client, fake: Path) -> None:
    turn_on(client, "headscale")
    code = client.post("/api/devices/code").json()["code"]
    response = client.post("/api/devices/signin", json={"code": code}, headers=tailnet({"X-Forwarded-Proto": "http"}))
    assert "secure" not in response.headers["set-cookie"].lower()


def test_name_guessed_from_the_browser(client, fake: Path) -> None:
    turn_on(client)
    code = client.post("/api/devices/code").json()["code"]
    agent = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"
    response = client.post("/api/devices/signin", json={"code": code, "name": " "}, headers=tailnet({"User-Agent": agent}))
    assert response.json()["device"]["name"] == "iPhone"


def test_code_runs_out_after_two_minutes(fake: Path, db) -> None:
    from src import devices

    devices.new_code(now=1000.0)
    with pytest.raises(devices.SignInError) as caught:
        devices.sign_in(db, devices._code["code"], "late", now=1000.0 + devices.CODE_SECONDS + 1)
    assert caught.value.kind == "no-code"


def test_five_wrong_tries_end_the_code(fake: Path, db) -> None:
    from src import devices

    right = devices.new_code(now=1000.0)["code"]
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(devices.CODE_TRIES - 1):
        with pytest.raises(devices.SignInError) as caught:
            devices.sign_in(db, wrong, "x", now=1001.0)
        assert caught.value.kind == "bad-code"
    with pytest.raises(devices.SignInError) as caught:
        devices.sign_in(db, wrong, "x", now=1001.0)
    assert caught.value.kind == "no-code"
    with pytest.raises(devices.SignInError):
        devices.sign_in(db, right, "x", now=1002.0)


def test_twenty_wrong_tries_stop_signing_in(fake: Path, db) -> None:
    from src import devices

    for _ in range(devices.WINDOW_TRIES):
        right = devices.new_code(now=1000.0)["code"]
        wrong = "000000" if right != "000000" else "111111"
        with pytest.raises(devices.SignInError):
            devices.sign_in(db, wrong, "x", now=1001.0)
    right = devices.new_code(now=1002.0)["code"]
    with pytest.raises(devices.SignInError) as caught:
        devices.sign_in(db, right, "x", now=1003.0)
    assert caught.value.kind == "too-many"
    # Ten minutes later it works again.
    right = devices.new_code(now=1003.0 + devices.WINDOW_SECONDS)["code"]
    device, _key = devices.sign_in(db, right, "x", now=1004.0 + devices.WINDOW_SECONDS)
    assert device.id


def test_remove_ends_the_key_at_once(client, fake: Path) -> None:
    turn_on(client)
    key = sign_in(client)
    device_id = client.get("/api/devices").json()["devices"][0]["id"]
    assert client.delete(f"/api/devices/{device_id}").status_code == 200
    response = client.get("/api/state", headers=tailnet(key=key))
    assert response.status_code == 401


def test_a_device_signs_itself_out(client, fake: Path) -> None:
    turn_on(client)
    key = sign_in(client)
    assert client.post("/api/devices/signout", headers=tailnet(key=key)).status_code == 200
    assert client.get("/api/state", headers=tailnet(key=key)).status_code == 401
    assert client.get("/api/devices").json()["devices"] == []


def test_last_seen_is_written_at_most_once_a_minute(fake: Path) -> None:
    from src import devices

    assert devices.touch("abc", now=1000.0) is True
    assert devices.touch("abc", now=1030.0) is False
    assert devices.touch("abc", now=1061.0) is True


def test_a_new_device_is_in_the_network_log(client, fake: Path) -> None:
    from core import netlog

    turn_on(client)
    client.patch("/api/prefs", json={"egressLog": "public"})
    sign_in(client, "Sam's tablet")
    netlog.flush()
    rows = client.get("/api/egress/log").json()
    entries = rows.get("entries", rows) if isinstance(rows, dict) else rows
    assert any(e.get("host") == "device Sam's tablet" and e.get("method") == "SIGN IN" for e in entries)


# What only the host may change.


@pytest.mark.parametrize(("method", "path", "body"), [
    ("post", "/api/devices/code", None),
    ("delete", "/api/devices/abc", None),
    ("post", "/api/remote/off", None),
    ("patch", "/api/remote", {"kind": "headscale"}),
    ("post", "/api/endpoints", {"provider": "openai-compatible", "baseUrl": "http://127.0.0.1:1"}),
    ("post", "/api/setup/vault", {"path": "/tmp"}),
    ("patch", "/api/claude", {"enabled": True}),
    ("post", "/api/updates/apply", None),
    ("post", "/api/chat/files/open", {"path": "x"}),
    ("post", "/api/chat/files/reveal", {"path": "x"}),
    ("post", "/api/connections", {}),
    ("post", "/api/schedules/python/fetch", None),
    ("patch", "/api/background", {"keepRunning": False}),
    ("patch", "/api/prefs", {"networkPolicy": "loopback"}),
    ("patch", "/api/prefs", {"pythonDocker": False}),
])
def test_host_only_changes_are_refused_from_a_device(client, fake: Path, method: str, path: str, body) -> None:
    turn_on(client)
    key = sign_in(client)
    kwargs = {"headers": tailnet({"Origin": f"https://{TAILNET}"}, key=key)}
    if body is not None:
        kwargs["json"] = body
    response = getattr(client, method)(path, **kwargs)
    assert response.status_code == 403, (path, response.text)
    assert response.json()["error"]["kind"] == "host-only"


def test_a_device_may_read_settings_and_change_its_own(client, fake: Path) -> None:
    turn_on(client)
    key = sign_in(client)
    headers = tailnet({"Origin": f"https://{TAILNET}"}, key=key)
    assert client.get("/api/remote", headers=headers).json()["on"] is True
    assert "tailscale" not in client.get("/api/remote", headers=headers).json()
    assert client.get("/api/devices", headers=headers).json()["code"] is None
    assert client.patch("/api/prefs", json={"theme": "dark"}, headers=headers).status_code == 200


def test_claude_desktop_is_never_reached_from_a_device(client, fake: Path) -> None:
    turn_on(client)
    key = sign_in(client)
    for path in ("/mcp", "/api/claude/extension"):
        response = client.get(path, headers=tailnet(key=key))
        assert response.status_code == 403 and response.json()["error"]["kind"] == "host-only", path


def test_writes_from_another_page_are_still_refused(client, fake: Path) -> None:
    turn_on(client)
    key = sign_in(client)
    good = client.patch("/api/prefs", json={"theme": "dark"}, headers=tailnet({"Origin": f"https://{TAILNET}"}, key=key))
    assert good.status_code == 200
    bad = client.patch("/api/prefs", json={"theme": "dark"}, headers=tailnet({"Origin": "https://evil.example"}, key=key))
    assert bad.status_code == 403 and bad.json()["error"]["kind"] == "forbidden"


def test_a_device_downloads_a_file_an_answer_made(client, fake: Path, env) -> None:
    vault = env["home"] / "Vault"
    vault.mkdir()
    (vault / "report.txt").write_text("hello", encoding="utf-8")
    client.post("/api/setup/vault", json={"path": str(vault)})
    turn_on(client)
    key = sign_in(client)
    response = client.get("/api/chat/files/download", params={"path": "report.txt"}, headers=tailnet(key=key))
    assert response.status_code == 200 and response.content == b"hello"
    assert "attachment" in response.headers["content-disposition"]
    outside = client.get("/api/chat/files/download", params={"path": str(env["home"] / "secret.txt")}, headers=tailnet(key=key))
    assert outside.status_code == 400


def test_remote_state_survives_a_restart(client, fake: Path) -> None:
    from src import remote

    turn_on(client)
    remote.load(None)
    assert not remote.accepts(TAILNET)
    import app

    app._startup()
    assert remote.accepts(TAILNET) and remote.accepts("mini")


def test_the_middleware_gate_by_itself() -> None:
    from core import middleware

    assert middleware.remote_gate("GET", "/", {})[0] == "ok"
    assert middleware.remote_gate("GET", "/static/css/athena.css", {})[0] == "ok"
    assert middleware.remote_gate("POST", "/api/devices/signin", {})[0] == "ok"
    assert middleware.remote_gate("GET", "/api/state", {})[0] == "signin"
    assert middleware.remote_gate("POST", "/", {})[0] == "signin"
    assert middleware.remote_gate("GET", "/staticx", {})[0] == "signin"
    assert middleware.remote_gate("POST", "/mcp", {})[0] == "host-only"
    assert time.time() > 0


# The phone app (docs/PLAN-mobile.md, stage 4).


def app_sign_in(client, name: str = "Sam's iPhone") -> str:
    code = client.post("/api/devices/code").json()["code"]
    client.cookies.clear()
    response = client.post("/api/devices/signin", json={"code": code, "name": name, "client": "app"}, headers=tailnet())
    assert response.status_code == 200, response.text
    assert "set-cookie" not in response.headers, "the app keeps its key itself"
    return response.json()["key"]


def bearer(key: str) -> dict[str, str]:
    return tailnet({"Authorization": f"Bearer {key}"})


def test_the_app_gets_its_key_in_the_answer_and_sends_it_as_bearer(client, fake: Path) -> None:
    turn_on(client)
    key = app_sign_in(client)
    assert len(key) > 30
    assert client.get("/api/state", headers=bearer(key)).status_code == 200
    session = client.get("/api/session", headers=bearer(key)).json()
    assert session["signedIn"] and session["device"]["name"] == "Sam's iPhone"
    assert client.get("/api/state", headers=bearer("not-the-key")).status_code == 401
    assert client.get("/api/state", headers=tailnet({"Authorization": f"Basic {key}"})).status_code == 401


def test_signing_out_or_removing_ends_the_app_key(client, fake: Path) -> None:
    turn_on(client)
    key = app_sign_in(client)
    assert client.post("/api/devices/signout", headers=bearer(key)).status_code == 200
    assert client.get("/api/state", headers=bearer(key)).status_code == 401
    key = app_sign_in(client)
    device_id = client.get("/api/devices").json()["devices"][0]["id"]
    assert client.delete(f"/api/devices/{device_id}").status_code == 200
    assert client.get("/api/state", headers=bearer(key)).status_code == 401


def test_the_app_key_changes_nothing_only_the_host_may(client, fake: Path) -> None:
    turn_on(client)
    key = app_sign_in(client)
    assert client.post("/api/remote/off", headers=bearer(key)).status_code == 403
    assert client.post("/api/devices/code", headers=bearer(key)).status_code == 403


def test_the_version_is_open_to_the_app_before_signing_in(client, fake: Path) -> None:
    from core import config

    turn_on(client)
    answer = client.get("/api/version", headers=tailnet())
    assert answer.status_code == 200
    assert answer.json() == {"version": config.VERSION, "minApp": config.MIN_APP}


def test_add_a_device_gives_the_link_the_app_scans(client, fake: Path) -> None:
    from urllib.parse import parse_qs, urlparse

    code = client.post("/api/devices/code").json()
    assert "link" not in code and "qr" not in code, "remote access is off: nothing to scan"
    turn_on(client)
    code = client.post("/api/devices/code").json()
    link = urlparse(code["link"])
    assert (link.scheme, link.netloc) == ("projectathena", "connect")
    assert parse_qs(link.query) == {"url": [f"https://{TAILNET}"], "code": [code["code"]]}
    assert code["qr"].startswith("<svg")


def test_the_gate_reads_a_bearer_key_before_the_cookie() -> None:
    from core import middleware

    assert middleware.device_key({"authorization": "Bearer abc", "cookie": "pa_device=xyz"}) == "abc"
    assert middleware.device_key({"authorization": "bearer  abc "}) == "abc"
    assert middleware.device_key({"cookie": "a=1; pa_device=xyz"}) == "xyz"
    assert middleware.device_key({"authorization": "Bearer "}) == ""
