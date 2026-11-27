"""Model servers: adding by address (with and without /v1), cloud keys,
short model names, the model list and removing."""

from __future__ import annotations

import asyncio
import sqlite3

import httpx
import pytest

from core import config
from core.database import Endpoint
from core.exceptions import BadRequest
from src import chat, endpoints, firstrun
from tests.fakemodel import FakeModel


def _server(models: list[str], *, only_v1: bool = True, key: str | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if key and request.headers.get("authorization") != f"Bearer {key}":
            return httpx.Response(401, json={"error": "bad key"})
        path = request.url.path
        if path == "/v1/models" or (not only_v1 and path == "/models"):
            return httpx.Response(200, json={"data": [{"id": m} for m in models]})
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


def add(db, payload, transport):
    return asyncio.run(endpoints.add(db, payload, transport=transport))


def test_short_names() -> None:
    assert endpoints.short_name("/Users/someone/models/qwen3-8b-4bit") == "qwen3-8b-4bit"
    assert endpoints.short_name("C:\\models\\mistral") == "mistral"
    assert endpoints.short_name("qwen3:14b") == "qwen3:14b"
    assert endpoints.short_name("meta-llama/Llama-3-8B") == "meta-llama/Llama-3-8B"


def test_a_server_without_v1_gets_it(db) -> None:
    row, models = add(db, {"baseUrl": "box.local:8080"}, _server(["/srv/models/qwen3-8b"]))
    assert row.base_url == "http://box.local:8080/v1"
    assert models == ["/srv/models/qwen3-8b"]
    assert row.label == "box.local" and row.api_key is None
    info = endpoints.info(row)
    assert info["kind"] == "server" and info["keySaved"] is False


def test_a_server_with_v1_or_without_needing_it(db) -> None:
    row, _ = add(db, {"baseUrl": "http://192.168.1.20:8080/v1/"}, _server(["m"]))
    assert row.base_url == "http://192.168.1.20:8080/v1"
    row2, _ = add(db, {"baseUrl": "http://10.0.0.5:1234", "label": "Studio"}, _server(["m"], only_v1=False))
    assert row2.base_url == "http://10.0.0.5:1234" and row2.label == "Studio"


def test_adding_the_same_server_twice_updates_it(db) -> None:
    add(db, {"baseUrl": "box.local:8080"}, _server(["m"]))
    add(db, {"baseUrl": "http://box.local:8080/v1", "apiKey": "test-key-0000-wxyz", "label": "Box"}, _server(["m"], key="test-key-0000-wxyz"))
    rows = db.query(Endpoint).all()
    assert len(rows) == 1 and rows[0].label == "Box" and rows[0].api_key == "test-key-0000-wxyz"
    raw = sqlite3.connect(config.settings.db_path).execute("select api_key from endpoints").fetchone()[0]
    assert raw.startswith("enc:")


def test_nothing_answering_is_said_plainly(db) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(BadRequest, match="No model server answered"):
        add(db, {"baseUrl": "box.local:9999"}, httpx.MockTransport(down))
    with pytest.raises(BadRequest):
        add(db, {"baseUrl": ""}, httpx.MockTransport(down))
    with pytest.raises(BadRequest):
        add(db, {"baseUrl": "ftp://box"}, httpx.MockTransport(down))


def test_a_server_that_lists_no_models_is_still_added(db) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []}) if request.url.path == "/v1/models" else httpx.Response(404)

    row, models = add(db, {"baseUrl": "box.local:8080"}, httpx.MockTransport(handler))
    assert models == [] and row.base_url == "http://box.local:8080/v1"


def test_cloud_providers_need_a_working_key(db) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("x-api-key") == "test-key-good-1234":
            return httpx.Response(200, json={"data": [{"id": "claude-x"}]})
        return httpx.Response(401)

    with pytest.raises(BadRequest, match="Paste the API key"):
        add(db, {"provider": "anthropic", "apiKey": "x"}, httpx.MockTransport(handler))
    with pytest.raises(BadRequest, match="did not accept the key"):
        add(db, {"provider": "anthropic", "apiKey": "test-key-bad-0000"}, httpx.MockTransport(handler))
    row, models = add(db, {"provider": "anthropic", "apiKey": "test-key-good-1234"}, httpx.MockTransport(handler))
    assert row.base_url == "https://api.anthropic.com" and models == ["claude-x"]
    assert endpoints.info(row)["kind"] == "cloud" and endpoints.info(row)["keyHint"] == "1234"
    with pytest.raises(BadRequest, match="Unknown kind"):
        add(db, {"provider": "nope"}, httpx.MockTransport(handler))


def test_default_model_on_a_server_and_the_chat_uses_it(db, env) -> None:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    from core.database import set_pref

    set_pref(db, "vaultPath", str(folder))
    db.commit()
    row, _ = add(db, {"baseUrl": "box.local:8080", "apiKey": "test-key-box-5678"}, _server(["/srv/qwen3-8b"], key="test-key-box-5678"))
    info = firstrun.save_model(db, {"endpointId": row.id, "model": "/srv/qwen3-8b"})
    assert info["display"] == "qwen3-8b" and info["kind"] == "server" and info["host"] == "box.local"
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hello from the box.")]])

    async def go():
        return [e async for e in chat.run_turn(session.id, "Hi", transport=fake.transport)]

    events = asyncio.run(go())
    assert events[-1]["type"] == "done"
    assert fake.requests[0]["url"] == "http://box.local:8080/v1/chat/completions"
    assert fake.requests[0]["headers"]["authorization"] == "Bearer test-key-box-5678"
    assert fake.requests[0]["body"]["model"] == "/srv/qwen3-8b"


def test_removing_the_default_server_clears_the_default(db) -> None:
    from core.database import get_pref

    row, _ = add(db, {"baseUrl": "box.local:8080"}, _server(["m"]))
    firstrun.save_model(db, {"endpointId": row.id, "model": "m"})
    endpoints.remove(db, row.id)
    assert get_pref(db, "model") is None
    with pytest.raises(Exception, match="removed"):
        endpoints.get(db, row.id)


def test_save_model_needs_a_model(db) -> None:
    with pytest.raises(BadRequest):
        firstrun.save_model(db, {"kind": "local", "provider": "ollama", "model": ""})
    with pytest.raises(BadRequest):
        firstrun.save_model(db, {"kind": "cloud", "provider": "anthropic", "model": "x"})


def test_routes(client, monkeypatch) -> None:
    async def fake_add(db, payload, transport=None):
        row = Endpoint(id="e1", provider="openai-compatible", base_url="http://box.local:8080/v1", label="box.local")
        db.add(row)
        db.commit()
        return row, ["/srv/qwen3-8b"]

    async def fake_models(row, transport=None):
        return ["/srv/qwen3-8b"]

    async def no_local(transport=None):
        return []

    monkeypatch.setattr(endpoints, "add", fake_add)
    monkeypatch.setattr(endpoints, "models_of", fake_models)
    monkeypatch.setattr(firstrun, "detect_models", no_local)
    added = client.post("/api/endpoints", json={"baseUrl": "box.local:8080"}).json()
    assert added["endpoint"]["id"] == "e1" and added["models"] == [{"model": "/srv/qwen3-8b", "display": "qwen3-8b"}]
    assert [e["label"] for e in client.get("/api/endpoints").json()["endpoints"]] == ["box.local"]
    groups = client.get("/api/chat/models?refresh=1").json()["groups"]
    assert groups[0]["label"] == "box.local" and groups[0]["models"][0]["display"] == "qwen3-8b"
    assert groups[0]["models"][0]["endpointId"] == "e1"
    assert client.post("/api/setup/model", json={"endpointId": "e1", "model": "/srv/qwen3-8b"}).json()["model"]["display"] == "qwen3-8b"
    assert client.delete("/api/endpoints/e1").json() == {"ok": True}
    assert client.get("/api/endpoints").json()["endpoints"] == []
    assert client.get("/api/state").json()["model"] is None
