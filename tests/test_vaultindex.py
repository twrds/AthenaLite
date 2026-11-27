"""The vault index: incremental scans, search, backlinks, the link graph."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from core.exceptions import NotFound
from src import vault, vaultindex
from src.vaultindex import VaultIndex


def put(root: Path, rel: str, text: str = "") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def bump(path: Path, seconds: float = 10) -> None:
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + seconds))


@pytest.fixture(params=["fts", "like"])
def mode(request, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "like":
        monkeypatch.setattr(vaultindex, "_fts5_available", lambda: False)
    return request.param


@pytest.fixture
def vlt(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    put(root, ".obsidian/workspace.json", "{}")
    put(root, "Home.md", "---\ntags: [start]\n---\n# Home\nLinks to [[Projects/Plan|the plan]] and [[Herons]] and [[Missing note]].\n")
    put(root, "Projects/Plan.md", "---\ntitle: Launch plan\naliases: [Roadmap]\n---\nWe ship in spring. See [[Herons#Count]].\n")
    put(root, "Nature/Herons.md", "Grey herons nest in tall trees. Back to [[Home]].\n```\n[[Plan]]\n```\n")
    put(root, "Nature/Birds.md", "Plenty of birds. The plan for birds is in [[Roadmap]].\n")
    put(root, "code/tool.py", "def plan_route():\n    return 'heronry'\n")
    put(root, ".trash/Old.md", "planning in the trash")
    put(root, "node_modules/pkg/index.js", "plan")
    return root


@pytest.fixture
def index(vlt: Path, tmp_path: Path, mode: str):
    idx = VaultIndex(vlt, tmp_path / "data" / "vault-index.db")
    assert idx.fts == (mode == "fts")
    yield idx
    idx.close()


def test_fts5_probe_matches_this_sqlite() -> None:
    assert isinstance(vaultindex._fts5_available(), bool)


def test_scan_add_update_remove(index: VaultIndex, vlt: Path) -> None:
    first = index.scan()
    assert first == {"added": 5, "updated": 0, "removed": 0, "files": 5}
    assert index.scan() == {"added": 0, "updated": 0, "removed": 0, "files": 5}
    note = vlt / "Nature/Birds.md"
    note.write_text("Plenty of birds and one osprey.\n", encoding="utf-8")
    bump(note)
    put(vlt, "New.md", "fresh kingfisher note")
    (vlt / "code/tool.py").unlink()
    assert index.scan() == {"added": 1, "updated": 1, "removed": 1, "files": 5}
    assert [r["path"] for r in index.search("osprey")] == ["Nature/Birds.md"]
    assert index.search("heronry") == []
    stats = index.stats()
    assert stats["files"] == 5 and stats["notes"] == 5 and isinstance(stats["lastScan"], float)


def test_hidden_and_tool_folders_are_skipped(index: VaultIndex) -> None:
    index.scan()
    paths = {r["path"] for r in index.search("plan", limit=50)}
    assert ".trash/Old.md" not in paths and not any("node_modules" in p for p in paths)
    assert not any(p.startswith(".obsidian") for p in paths)


def test_search_ranks_title_and_name_first_and_prefix_matches(index: VaultIndex) -> None:
    index.scan()
    results = index.search("plan")
    paths = [r["path"] for r in results]
    assert paths[0] == "Projects/Plan.md"  # its name and title
    assert set(paths) >= {"Projects/Plan.md", "Nature/Birds.md", "code/tool.py"}
    # Prefix: "hero" finds herons and heronry; the note named Herons ranks first.
    hero = [r["path"] for r in index.search("hero")]
    assert hero[0] == "Nature/Herons.md" and "code/tool.py" in hero
    # Every word must match; an alias counts as a title, so it ranks above a body hit.
    assert [r["path"] for r in index.search("roadm")] == ["Projects/Plan.md", "Nature/Birds.md"]
    assert [r["path"] for r in index.search("grey trees")] == ["Nature/Herons.md"]
    assert index.search("grey osprey") == [] and index.search("  ") == [] and index.search('"*') == []
    assert len(index.search("plan", limit=1)) == 1


def test_snippets_are_plain_text_around_the_hit(index: VaultIndex, vlt: Path) -> None:
    put(vlt, "Long.md", "intro " * 60 + "the [[Nature/Herons|heron]] colony grew " + "outro " * 60)
    index.scan()
    hit = index.search("colony")[0]
    assert hit["path"] == "Long.md" and hit["title"] == "Long"
    snippet = hit["snippet"]
    assert "[[" not in snippet and "]]" not in snippet and "heron colony grew" in snippet
    assert snippet.startswith("...") and snippet.endswith("...") and len(snippet) < 260
    start, end = hit["hits"][0]
    assert snippet[start:end] == "colony"


def test_backlinks_outlinks_and_aliases(index: VaultIndex) -> None:
    index.scan()
    assert index.backlinks("Projects/Plan.md") == [
        {"path": "Nature/Birds.md", "title": "Birds"},  # through its alias
        {"path": "Home.md", "title": "Home"},
    ]
    assert index.backlinks("Nature/Herons.md") == [
        {"path": "Home.md", "title": "Home"},
        {"path": "Projects/Plan.md", "title": "Launch plan"},
    ]
    assert index.outlinks("Home.md") == [
        {"target": "Projects/Plan", "path": "Projects/Plan.md"},
        {"target": "Herons", "path": "Nature/Herons.md"},
        {"target": "Missing note", "path": None},
    ]
    # The [[Plan]] inside a code block is not a link.
    assert index.outlinks("Nature/Herons.md") == [{"target": "Home", "path": "Home.md"}]


def test_new_file_resolves_old_links(index: VaultIndex, vlt: Path) -> None:
    index.scan()
    put(vlt, "Missing note.md", "now it exists")
    index.touch("Missing note.md")
    assert index.backlinks("Missing note.md") == [{"path": "Home.md", "title": "Home"}]
    (vlt / "Missing note.md").unlink()
    index.touch("Missing note.md")
    assert index.backlinks("Missing note.md") == []
    assert index.outlinks("Home.md")[2]["path"] is None


def test_touch_reindexes_after_a_write(index: VaultIndex, vlt: Path) -> None:
    index.scan()
    vault.write(vlt, "Nature/Birds.md", "A note about [[Home]] and cormorants.")
    index.touch("Nature/Birds.md")
    assert [r["path"] for r in index.search("cormorant")] == ["Nature/Birds.md"]
    assert {"path": "Nature/Birds.md", "title": "Birds"} in index.backlinks("Home.md")
    assert index.backlinks("Projects/Plan.md") == [{"path": "Home.md", "title": "Home"}]
    index.touch(".obsidian/workspace.json")
    assert index.stats()["files"] == 5


def test_graph_around_a_center(index: VaultIndex, vlt: Path) -> None:
    put(vlt, "Far.md", "[[Birds]]")
    index.scan()
    one = index.graph(center="Home.md", depth=1)
    ids = {n["id"] for n in one["nodes"]}
    assert ids == {"Home.md", "Projects/Plan.md", "Nature/Herons.md"}
    assert {"source": "Home.md", "target": "Nature/Herons.md"} in one["edges"]
    assert {"source": "Projects/Plan.md", "target": "Nature/Herons.md"} in one["edges"]
    assert all(e["source"] in ids and e["target"] in ids for e in one["edges"])
    assert next(n for n in one["nodes"] if n["id"] == "Projects/Plan.md") == {
        "id": "Projects/Plan.md", "title": "Launch plan", "kind": "markdown",
    }
    two = {n["id"] for n in index.graph(center="Home.md", depth=2)["nodes"]}
    assert two == ids | {"Nature/Birds.md"}
    three = {n["id"] for n in index.graph(center="Home.md", depth=3)["nodes"]}
    assert "Far.md" in three
    assert len(index.graph(center="Home.md", depth=3, limit=2)["nodes"]) == 2
    whole = index.graph()
    # Without a center, the best-linked files come first.
    assert len(whole["nodes"]) == 6 and whole["nodes"][0]["id"] == "Projects/Plan.md"
    with pytest.raises(NotFound):
        index.graph(center="nope.md")


def test_docx_found_by_its_text(index: VaultIndex, vlt: Path) -> None:
    import docx

    document = docx.Document()
    document.add_paragraph("Budget for the wetland survey")
    document.save(str(vlt / "Projects/Budget.docx"))
    (vlt / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    index.scan()
    assert [r["path"] for r in index.search("wetland")] == ["Projects/Budget.docx"]
    assert "wetland survey" in index.search("wetland")[0]["snippet"]


def test_big_files_are_listed_without_text(index: VaultIndex, vlt: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vaultindex, "MAX_FILE_BYTES", 10)
    put(vlt, "big.txt", "albatross " * 10)
    index.scan()
    assert index.search("albatross") == []
    assert index.graph(limit=500)["nodes"]


def test_non_utf8_text_is_indexed(index: VaultIndex, vlt: Path) -> None:
    (vlt / "old.txt").write_bytes(("Le café est très bon près du lac. " * 10).encode("cp1252"))
    index.scan()
    assert [r["path"] for r in index.search("café")] == ["old.txt"]


def test_switching_search_mode_rebuilds(vlt: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "idx.db"
    first = VaultIndex(vlt, db)
    first.scan()
    monkeypatch.setattr(vaultindex, "_fts5_available", lambda: False)
    second = VaultIndex(vlt, db)
    assert second.fts is False and second.stats()["files"] == 0
    assert second.scan()["added"] == 5
    assert [r["path"] for r in second.search("grey")] == ["Nature/Herons.md"]


def test_scan_in_a_thread_while_reading(index: VaultIndex, vlt: Path) -> None:
    for n in range(250):
        put(vlt, f"Bulk/Note {n}.md", f"bulk note {n} links [[Home]]")
    errors: list[BaseException] = []

    def run() -> None:
        try:
            index.scan()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    worker = threading.Thread(target=run)
    worker.start()
    while worker.is_alive():
        index.search("bulk")
        index.backlinks("Home.md")
        index.stats()
    worker.join()
    assert errors == []
    assert len(index.backlinks("Home.md")) == 251
    assert index.stats()["files"] == 255
