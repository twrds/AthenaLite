"""The Vault API: browsing, reading, saving, links, search, raw files and the
graph setting, on a real folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.database import set_pref
from src import vaultservice


@pytest.fixture
def vault(client, env, db) -> Path:
    folder = env["home"] / "Work notes"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Projects").mkdir()
    (folder / "Projects" / "Supplier review.md").write_text(
        "---\ntags: [suppliers]\n---\n# Supplier review\n\nReview of [[Nordvik Bakery]] before Friday.\n", encoding="utf-8")
    (folder / "Projects" / "Nordvik Bakery.md").write_text("# Nordvik Bakery\n\nSupplier of rye loaves.\n", encoding="utf-8")
    (folder / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (folder / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n0000")
    set_pref(db, "vaultPath", str(folder))
    db.commit()
    idx = vaultservice.index()
    assert idx is not None
    idx.scan()
    return folder


def test_tree_and_read(client, vault) -> None:
    root = client.get("/api/vault/tree").json()
    assert root["name"] == "Work notes"
    assert [e["name"] for e in root["entries"]][:1] == ["Projects"]
    assert all(not e["name"].startswith(".") for e in root["entries"])
    sub = client.get("/api/vault/tree", params={"path": "Projects"}).json()["entries"]
    assert {e["name"] for e in sub} == {"Supplier review.md", "Nordvik Bakery.md"}
    note = client.get("/api/vault/file", params={"path": "Projects/Supplier review.md"}).json()
    assert note["kind"] == "markdown" and note["frontmatter"]["tags"] == ["suppliers"]
    assert "[[Nordvik Bakery]]" in note["body"]
    assert note["obsidianUri"].startswith("obsidian://open?path=")


def test_paths_cannot_escape(client, vault) -> None:
    for path in ("../secret.txt", "/etc/hosts", "Projects/../../x"):
        assert client.get("/api/vault/file", params={"path": path}).status_code == 400
    assert client.put("/api/vault/file", json={"path": ".obsidian/app.json", "text": "{}"}).status_code == 400


def test_save_with_conflict_check(client, vault) -> None:
    note = client.get("/api/vault/file", params={"path": "Projects/Nordvik Bakery.md"}).json()
    saved = client.put("/api/vault/file", json={"path": note["path"], "text": "# Nordvik Bakery\n\nRye and buns.\n", "expectedMtime": note["mtime"]})
    assert saved.status_code == 200
    stale = client.put("/api/vault/file", json={"path": note["path"], "text": "old", "expectedMtime": note["mtime"] - 100})
    assert stale.status_code == 409 and stale.json()["error"]["kind"] == "conflict"
    assert (vault / "Projects" / "Nordvik Bakery.md").read_text() == "# Nordvik Bakery\n\nRye and buns.\n"
    found = client.get("/api/vault/search", params={"q": "buns"}).json()["results"]
    assert [r["path"] for r in found] == ["Projects/Nordvik Bakery.md"], "a saved note is searchable at once"


def test_links_resolve_and_graph(client, vault) -> None:
    assert client.get("/api/vault/resolve", params={"target": "Nordvik Bakery"}).json()["path"] == "Projects/Nordvik Bakery.md"
    assert client.get("/api/vault/resolve", params={"target": "Nobody"}).json()["path"] is None
    links = client.get("/api/vault/links", params={"path": "Projects/Nordvik Bakery.md"}).json()
    assert [b["path"] for b in links["backlinks"]] == ["Projects/Supplier review.md"]
    graph = client.get("/api/vault/graph", params={"path": "Projects/Supplier review.md"}).json()
    ids = {n["id"] for n in graph["links"]["nodes"]}
    assert {"Projects/Supplier review.md", "Projects/Nordvik Bakery.md"} <= ids


def test_create_rename_trash(client, vault) -> None:
    made = client.post("/api/vault/note", json={"folder": "Projects", "title": "Call notes"}).json()["path"]
    assert made == "Projects/Call notes.md" and (vault / made).is_file()
    renamed = client.post("/api/vault/rename", json={"path": "Projects/Nordvik Bakery.md", "name": "Nordvik Bakeri.md"}).json()
    assert renamed["path"] == "Projects/Nordvik Bakeri.md"
    assert "[[Nordvik Bakeri]]" in (vault / "Projects" / "Supplier review.md").read_text()
    assert client.post("/api/vault/trash", json={"path": made}).status_code == 200
    assert not (vault / made).exists() and (vault / ".trash").is_dir()
    assert client.post("/api/vault/folder", json={"parent": "", "name": ""}).status_code == 400


def test_raw_files_never_run_as_pages(client, vault) -> None:
    image = client.get("/api/vault/raw", params={"path": "pic.png"})
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    page = client.get("/api/vault/raw", params={"path": "page.html"})
    assert page.headers["content-type"] == "application/octet-stream"
    assert page.headers["content-disposition"].startswith("attachment")
    assert "script-src 'self'" in page.headers["content-security-policy"]


def test_status_and_graph_setting(client, vault) -> None:
    status = client.get("/api/vault/status").json()
    assert status["index"]["files"] >= 2 and status["graphModel"] == "links"
    assert client.patch("/api/vault/graph", json={"model": "sometimes"}).status_code == 400
    assert client.patch("/api/vault/graph", json={"model": "off"}).json() == {"graphModel": "off"}
    assert client.get("/api/vault/status").json()["graph"]["state"] in ("off", "unavailable")


def test_no_vault_yet(client) -> None:
    response = client.get("/api/vault/tree")
    assert response.status_code == 400 and "Choose a Vault" in response.json()["error"]["message"]


def test_graph_uses_a_model_only_when_asked(db) -> None:
    set_pref(db, "model", {"kind": "server", "provider": "openai-compatible", "model": "qwen", "endpointId": "e2"})
    db.commit()
    assert vaultservice.graph_setting(db) == "links" and vaultservice.graph_choice(db) is None
    set_pref(db, "graphModel", "ai")
    db.commit()
    assert vaultservice.graph_choice(db)["model"] == "qwen"
    set_pref(db, "graphModel", "on")
    db.commit()
    assert vaultservice.graph_setting(db) == "ai", "the earlier name still works"
    set_pref(db, "graphModel", "auto")
    db.commit()
    assert vaultservice.graph_setting(db) == "links"
    set_pref(db, "graphModel", "off")
    db.commit()
    assert vaultservice.graph_choice(db) is None


def test_the_two_graph_modes_keep_separate_folders(env) -> None:
    from src import graph

    vault = env["home"] / "V"
    vault.mkdir()
    links = graph.out_dir(env["data"], vault, "links")
    ai = graph.out_dir(env["data"], vault, "ai")
    assert links != ai and ai.name == f"{links.name}-ai"


def test_chat_vault_search_tool(client, vault) -> None:
    import asyncio

    from src import chattools

    ctx = chattools.ToolContext(vault=vault)
    result = asyncio.run(chattools.run("vault_search", {"query": "rye"}, ctx))
    assert "Projects/Nordvik Bakery.md" in result.content and result.ok
    links = asyncio.run(chattools.run("note_links", {"path": "Projects/Nordvik Bakery.md"}, ctx))
    assert "Projects/Supplier review.md" in links.content
