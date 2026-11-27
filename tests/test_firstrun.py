"""First run: finding and choosing the Vault, finding and saving a model."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from core import config
from core.exceptions import BadRequest
from src import firstrun


def _vault(path: Path) -> Path:
    (path / ".obsidian").mkdir(parents=True)
    return path


def test_discover_lists_obsidian_vaults_first(env) -> None:
    home = env["home"]
    known_old = _vault(home / "Sync" / "Old notes")
    known_new = _vault(home / "Sync" / "Work")
    found = _vault(home / "Documents" / "Recipes")
    (home / "Documents" / "Plain folder").mkdir(parents=True)
    _vault(home / "Documents" / ".hidden")
    env["obsidian"].write_text(json.dumps({"vaults": {
        "a": {"path": str(known_old), "ts": 100},
        "b": {"path": str(known_new), "ts": 200},
        "c": {"path": str(home / "gone"), "ts": 300},
        "d": "not a dict",
    }}))
    vaults = firstrun.discover_vaults()
    assert [v["name"] for v in vaults] == ["Work", "Old notes", "Recipes"]
    assert [v["source"] for v in vaults] == ["obsidian", "obsidian", "found"]
    assert vaults[2]["display"] == str(Path("~") / "Documents" / "Recipes")
    assert str(found) == vaults[2]["path"]


def test_discover_survives_a_broken_config(env) -> None:
    env["obsidian"].write_text("{not json")
    _vault(env["home"] / "Obsidian" / "Main")
    assert [v["name"] for v in firstrun.discover_vaults()] == ["Main"]


def test_choose_an_existing_vault(db, env) -> None:
    folder = _vault(env["home"] / "Documents" / "Notes")
    vault = firstrun.choose_vault(db, str(folder))
    assert vault["path"] == str(folder.resolve())
    assert vault["obsidian"] is True and vault["exists"] is True
    assert vault["display"].startswith("~")


def test_choose_with_a_tilde_and_a_plain_folder(db, env) -> None:
    (env["home"] / "Documents" / "Plain").mkdir(parents=True)
    vault = firstrun.choose_vault(db, "~/Documents/Plain")
    assert vault["name"] == "Plain" and vault["obsidian"] is False


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "Choose a folder"),
        ("relative/path", "full folder path"),
        ("~", "cannot be a Vault"),
        (Path.cwd().anchor, "cannot be a Vault"),
        ("~/Documents/missing", "does not exist"),
    ],
)
def test_refused_folders(db, env, raw: str, message: str) -> None:
    with pytest.raises(BadRequest, match=message):
        firstrun.choose_vault(db, raw)


def test_system_folders_are_refused(db, env) -> None:
    import sys

    target = "C:\\Windows\\System32" if sys.platform == "win32" else "/usr/bin"
    with pytest.raises(BadRequest):
        firstrun.choose_vault(db, target)


def test_make_a_new_vault(db, env) -> None:
    (env["home"] / "Documents").mkdir()
    (env["home"] / "Documents" / "Athena Vault").mkdir()
    vault = firstrun.choose_vault(db, None, create=True)
    assert vault["name"] == "Athena Vault 2"
    assert (Path(vault["path"]) / ".obsidian").is_dir()
    named = firstrun.choose_vault(db, str(env["home"] / "Elsewhere" / "Mine"), create=True)
    assert named["obsidian"] is True


def test_display_path(env) -> None:
    assert firstrun.display_path(env["home"]) == "~"
    assert firstrun.display_path(env["home"] / "a" / "b") == str(Path("~") / "a" / "b")
    assert firstrun.display_path("/opt/elsewhere") == str(Path("/opt/elsewhere"))


def _transport(handler):
    return httpx.MockTransport(handler)


def test_detect_models() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 11434 and request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "llama3:8b", "size": 4_700_000_000, "modified_at": "2026-10-01T00:00:00Z"},
                {"name": "qwen3:14b", "size": 9_300_000_000, "modified_at": "2026-11-01T00:00:00Z"},
            ]})
        if request.url.port == 1234 and request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "local-model"}, {"nope": 1}]})
        return httpx.Response(404)

    servers = asyncio.run(firstrun.detect_models(_transport(handler)))
    ollama, lmstudio = servers
    assert ollama["running"] and [m["name"] for m in ollama["models"]] == ["qwen3:14b", "llama3:8b"]
    assert lmstudio["running"] and [m["name"] for m in lmstudio["models"]] == ["local-model"]


def test_detect_models_when_nothing_runs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    servers = asyncio.run(firstrun.detect_models(_transport(handler)))
    assert [s["running"] for s in servers] == [False, False]
    assert all(s["models"] == [] for s in servers)


def test_save_a_local_model(db) -> None:
    info = firstrun.save_model(db, {"kind": "local", "provider": "ollama", "model": "qwen3:14b"})
    assert info == {"kind": "local", "provider": "ollama", "label": "Ollama", "baseUrl": "http://127.0.0.1:11434", "model": "qwen3:14b",
                    "endpointId": None, "display": "qwen3:14b", "host": "127.0.0.1"}


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "local", "provider": "ollama", "model": ""},
        {"kind": "local", "provider": "nope", "model": "x"},
        {"kind": "local", "provider": "ollama", "baseUrl": "https://ollama.example.com", "model": "x"},
        {"kind": "cloud", "provider": "anthropic", "apiKey": "short"},
        {"kind": "cloud", "provider": "nope", "apiKey": "long-enough-key"},
        {"kind": "cloud", "provider": "openai-compatible", "apiKey": "long-enough-key"},
        {"kind": "cloud", "provider": "openai-compatible", "apiKey": "long-enough-key", "baseUrl": "ftp://x"},
        {"kind": "other"},
    ],
)
def test_refused_models(db, payload: dict) -> None:
    with pytest.raises(BadRequest):
        firstrun.save_model(db, payload)


def test_cloud_key_is_sealed_and_never_returned(client, monkeypatch) -> None:
    from src import endpoints

    async def resolve(provider, raw_base, key, transport=None):
        return "https://api.anthropic.com", ["claude-sonnet-5-5"]

    monkeypatch.setattr(endpoints, "resolve", resolve)
    response = client.post("/api/endpoints", json={"provider": "anthropic", "apiKey": "test-key-0000-abcd"})
    assert response.status_code == 200
    endpoint = response.json()["endpoint"]
    assert endpoint["keySaved"] is True and endpoint["keyHint"] == "abcd" and endpoint["label"] == "Anthropic"
    model = client.post("/api/setup/model", json={"endpointId": endpoint["id"], "model": "claude-sonnet-5-5"}).json()["model"]
    assert model["kind"] == "cloud"
    for text in (response.text, client.get("/api/state").text, client.get("/api/endpoints").text):
        assert "test-key-0000" not in text
    raw = sqlite3.connect(config.settings.db_path).execute("select api_key from endpoints").fetchone()[0]
    assert raw.startswith("enc:")


def test_first_run_through_the_api(client, env) -> None:
    folder = _vault(env["home"] / "Documents" / "Notes")
    assert client.post("/api/setup/done").status_code == 400
    listing = client.get("/api/setup/vaults").json()
    assert [v["name"] for v in listing["vaults"]] == ["Notes"]
    assert listing["suggested"].endswith("Athena Vault")
    chosen = client.post("/api/setup/vault", json={"path": str(folder)})
    assert chosen.status_code == 200 and chosen.json()["vault"]["name"] == "Notes"
    bad = client.post("/api/setup/vault", json={"path": "/"})
    assert bad.status_code == 400 and bad.json()["error"]["kind"] == "bad-request"
    assert client.post("/api/setup/done").json() == {"ok": True}
    state = client.get("/api/state").json()
    assert state["setupDone"] is True and state["vault"]["name"] == "Notes"


def test_models_route_shape(client, monkeypatch) -> None:
    async def fake(transport=None):
        return [{"provider": "ollama", "label": "Ollama", "baseUrl": "http://127.0.0.1:11434", "running": False, "models": []}]

    monkeypatch.setattr(firstrun, "detect_models", fake)
    data = client.get("/api/setup/models").json()
    assert data["local"][0]["provider"] == "ollama"
    assert [c["provider"] for c in data["cloud"]] == ["anthropic", "openai", "gemini", "openai-compatible"]
