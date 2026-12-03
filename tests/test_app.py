"""The server: security headers, host and origin checks, static files,
preferences, state and the live stream."""

from __future__ import annotations

import asyncio

from core import config, netlog
from core.middleware import CSP


def test_health_and_headers(client) -> None:
    response = client.get("/api/health")
    assert response.json() == {"ok": True, "version": config.VERSION}
    headers = response.headers
    assert headers["content-security-policy"] == CSP
    assert "connect-src 'self'" in CSP and "script-src 'self'" in CSP and "unsafe-eval" not in CSP
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"


def test_index_and_static_are_not_cached(client) -> None:
    index = client.get("/")
    assert index.status_code == 200 and "Project Athena" in index.text
    assert index.headers["cache-control"] == "no-cache"
    script = client.get("/static/js/main.js")
    assert script.status_code == 200 and script.headers["cache-control"] == "no-cache"
    assert client.get("/favicon.ico").status_code == 200


def test_foreign_host_is_refused(client) -> None:
    response = client.get("/api/state", headers={"Host": "evil.example"})
    assert response.status_code == 403 and response.json()["error"]["kind"] == "forbidden-host"
    response = client.get("/api/state", headers={"Host": "127.0.0.1.evil.example:7300"})
    assert response.status_code == 403
    for host in ("127.0.0.1:7300", "localhost:7300", "[::1]:7300", "localhost"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_writes_from_other_pages_are_refused(client) -> None:
    body = {"theme": "dark"}
    assert client.patch("/api/prefs", json=body, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.patch("/api/prefs", json=body, headers={"Origin": "http://127.0.0.1:9999"}).status_code == 403
    assert client.patch("/api/prefs", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.patch("/api/prefs", json=body, headers={"Origin": "http://127.0.0.1:7300"}).status_code == 200
    assert client.patch("/api/prefs", json=body, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert client.patch("/api/prefs", json=body).status_code == 200
    # Reads from another page are not refused here; the browser's same-origin
    # rule keeps their answers from that page.
    assert client.get("/api/prefs", headers={"Origin": "http://evil.example"}).status_code == 200


def test_state_before_setup(client) -> None:
    state = client.get("/api/state").json()
    assert state["setupDone"] is False
    assert state["vault"] is None and state["model"] is None
    assert state["prefs"] == {"theme": "system", "networkPolicy": "open", "allowedHosts": [], "egressLog": "public",
                              "chatWeb": True, "permissionMode": "auto", "searchEngine": "duckduckgo", "searxngUrl": "",
                              "mailRender": "always", "mailKeepAttachments": "new", "mailAutoFetch": True, "mailPollSeconds": 300,
                              "mailIdle": True, "mailSendMode": "undo", "mailSendDelay": 300, "mailMarkRead": True, "mailSyncLimit": 50,
                              "mailSaveAttachments": "off", "mailSaveSenders": [], "mailSaveFolder": "Attachments",
                              "calendarRefreshMinutes": 15, "calendarWeekdays": False, "updateCheck": True,
                              "memoryUse": True, "memoryLearn": True, "memoryEvery": 6, "pythonDocker": True}
    assert state["update"] == {"available": False, "behind": 0, "busy": None}
    assert state["egress"]["today"] == 0


def test_prefs_are_checked(client) -> None:
    assert client.patch("/api/prefs", json={"theme": "purple"}).status_code == 400
    assert client.patch("/api/prefs", json={"vaultPath": "/"}).status_code == 400
    assert client.patch("/api/prefs", json={"setupDoneAt": 1}).status_code == 400
    assert client.patch("/api/prefs", json={"networkPolicy": "everything"}).status_code == 400
    assert client.patch("/api/prefs", json={"allowedHosts": ["not a host!"]}).status_code == 400
    assert client.patch("/api/prefs", json={"allowedHosts": "example.com"}).status_code == 400
    prefs = client.patch("/api/prefs", json={
        "theme": "dark", "networkPolicy": "allowed",
        "allowedHosts": ["https://API.Example.com/v1", "api.example.com", "mail.example.org:993"],
    }).json()
    assert prefs["theme"] == "dark" and prefs["networkPolicy"] == "allowed"
    assert prefs["allowedHosts"] == ["api.example.com", "mail.example.org"]
    assert client.get("/api/state").json()["prefs"]["allowedHosts"] == ["api.example.com", "mail.example.org"]


def test_log_setting_applies_at_once(client) -> None:
    client.patch("/api/prefs", json={"egressLog": "off"})
    assert netlog.keep() == "off"
    client.patch("/api/prefs", json={"egressLog": "all"})
    assert netlog.keep() == "all"


def test_errors_have_one_shape(client) -> None:
    response = client.post("/api/setup/vault", content="not json", headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json() == {"error": {"kind": "bad-request", "message": "The request was not understood."}}


def test_saving_a_preference_is_published(client) -> None:
    from src import live

    client.patch("/api/prefs", json={"theme": "light"})
    assert any("event: prefs" in frame for _, frame in live._ring)


def test_live_stream_replays_and_delivers() -> None:
    from src import live

    live.reset()

    async def go() -> list[str]:
        live.attach(asyncio.get_running_loop())
        live.publish("prefs", {"count": 1})
        stream = live.subscribe(last_id=0)
        frames = [await stream.__anext__(), await stream.__anext__()]
        live.publish("egress", {"host": "api.example.com"})
        frames.append(await asyncio.wait_for(stream.__anext__(), 2))
        await stream.aclose()
        return frames

    frames = asyncio.run(go())
    live.attach(None)
    assert frames[0] == ": connected\n\n"
    assert "event: prefs" in frames[1] and "id: 1" in frames[1]
    assert "event: egress" in frames[2] and "api.example.com" in frames[2]
    assert live.subscribers() == 0


def test_live_route_is_a_stream(client) -> None:
    # The route itself never ends, so only its wiring is checked here.
    from routes.live_routes import router

    assert any(route.path == "/live" for route in router.routes)


def test_web_search_settings(client) -> None:
    assert client.patch("/api/prefs", json={"searchEngine": "google"}).status_code == 400
    assert client.patch("/api/prefs", json={"searxngUrl": "not a url"}).status_code == 400
    prefs = client.patch("/api/prefs", json={"searchEngine": "searxng", "searxngUrl": "http://127.0.0.1:8888/"}).json()
    assert prefs["searchEngine"] == "searxng" and prefs["searxngUrl"] == "http://127.0.0.1:8888"
    assert client.get("/api/prefs/search-key").json() == {"saved": False}
    assert client.post("/api/prefs/search-key", json={"key": "short"}).status_code == 400
    assert client.post("/api/prefs/search-key", json={"key": "test-key-brave-1234"}).json() == {"saved": True}
    assert client.get("/api/prefs/search-key").json() == {"saved": True}
    assert "test-key-brave" not in client.get("/api/state").text


def test_mail_preferences_are_checked(client) -> None:
    assert client.patch("/api/prefs", json={"mailRender": "sometimes"}).status_code == 400
    assert client.patch("/api/prefs", json={"mailSendDelay": 9999}).status_code == 400
    assert client.patch("/api/prefs", json={"mailSendDelay": True}).status_code == 400
    prefs = client.patch("/api/prefs", json={"mailRender": "blocked", "mailSendMode": "immediate", "mailSendDelay": 0}).json()
    assert (prefs["mailRender"], prefs["mailSendMode"], prefs["mailSendDelay"]) == ("blocked", "immediate", 0)
