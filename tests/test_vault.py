"""The vault: paths, files, front matter, wikilinks, rename, move and trash."""

from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import unquote

import pytest

from core.exceptions import BadRequest, Conflict, NotFound
from src import vault


def put(root: Path, rel: str, text: str = "") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    # The bytes given, on every system (write_text would add \r on Windows).
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.fixture
def vlt(tmp_path: Path) -> Path:
    root = tmp_path / "Notes vault"
    root.mkdir()
    (root / ".obsidian").mkdir()
    put(root, ".obsidian/app.json", "{}")
    return root.resolve()


# ─────────────────────────────── Paths ───────────────────────────────


def test_safe_path_refuses_escapes(vlt: Path, tmp_path: Path) -> None:
    put(tmp_path, "outside.md", "secret")
    for bad in ("../outside.md", "a/../../outside.md", "/etc/hosts", str(tmp_path / "outside.md"), "..", "C:/x.md", "a\x00b"):
        with pytest.raises(BadRequest):
            vault.safe_path(vlt, bad)
    os.symlink(tmp_path / "outside.md", vlt / "link.md")
    os.symlink(tmp_path, vlt / "linkdir")
    with pytest.raises(BadRequest):
        vault.read(vlt, "link.md")
    with pytest.raises(BadRequest):
        vault.write(vlt, "linkdir/new.md", "x")
    names = [e["name"] for e in vault.tree(vlt)]
    assert "link.md" not in names and "linkdir" not in names
    assert vault.safe_path(vlt, "") == vlt
    assert vault.safe_path(vlt, "./a/b.md") == vlt / "a" / "b.md"


def test_writes_into_obsidian_and_trash_are_refused(vlt: Path) -> None:
    for rel in (".obsidian/app.json", ".obsidian/new.md", ".trash/x.md", ".OBSIDIAN/x.md"):
        with pytest.raises(BadRequest, match="obsidian and .trash"):
            vault.write(vlt, rel, "x")
    with pytest.raises(BadRequest):
        vault.create_note(vlt, ".obsidian", "Note")
    with pytest.raises(BadRequest):
        vault.rename(vlt, ".obsidian/app.json", "b.json")
    put(vlt, "a.md")
    with pytest.raises(BadRequest):
        vault.move(vlt, "a.md", ".trash")
    # A symlink inside the vault that leads into .obsidian is refused too.
    os.symlink(vlt / ".obsidian", vlt / "config")
    with pytest.raises(BadRequest):
        vault.write(vlt, "config/x.md", "x")
    assert (vlt / ".obsidian" / "app.json").read_text() == "{}"


# ─────────────────────────────── Tree and read ───────────────────────────────


def test_tree_lists_one_level_dirs_first_hidden_never(vlt: Path) -> None:
    put(vlt, "b.md", "b")
    put(vlt, "A.md", "a")
    put(vlt, ".hidden.md", "h")
    put(vlt, "zeta/inner.md")
    put(vlt, "Alpha/x.md")
    entries = vault.tree(vlt)
    assert [e["name"] for e in entries] == ["Alpha", "zeta", "A.md", "b.md"]
    first = entries[2]
    assert first["kind"] == "file" and first["ext"] == "md" and first["path"] == "A.md" and first["size"] == 1
    assert entries[0]["kind"] == "dir" and isinstance(entries[0]["mtime"], float)
    assert [e["path"] for e in vault.tree(vlt, "zeta")] == ["zeta/inner.md"]
    with pytest.raises(NotFound):
        vault.tree(vlt, "missing")


def test_read_markdown_with_front_matter(vlt: Path) -> None:
    put(vlt, "Plan.md", "---\ntitle: The plan\naliases:\n  - Roadmap\n  - \"Big: plan\"\ntags: [work, q1]\ndone: false\n---\n# Heading\nBody\n")
    got = vault.read(vlt, "Plan.md")
    assert got["kind"] == "markdown" and got["title"] == "The plan"
    assert got["frontmatter"] == {"title": "The plan", "aliases": ["Roadmap", "Big: plan"], "tags": ["work", "q1"], "done": False}
    assert got["body"] == "# Heading\nBody\n"
    assert got["text"].startswith("---\n")
    put(vlt, "plain.md", "no front matter")
    assert vault.read(vlt, "plain.md")["title"] == "plain"
    assert vault.read(vlt, "plain.md")["frontmatter"] == {}


def test_read_kinds_and_non_utf8_text(vlt: Path) -> None:
    (vlt / "latin.txt").write_bytes(("Le café est très bon. " * 20 + "Déjà vu à Noël.").encode("cp1252"))
    got = vault.read(vlt, "latin.txt")
    assert got["kind"] == "text" and "café" in got["text"] and "Noël" in got["text"]
    (vlt / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (vlt / "doc.pdf").write_bytes(b"%PDF-1.4")
    (vlt / "blob.bin").write_bytes(b"\x00\x01")
    assert vault.read(vlt, "pic.png")["kind"] == "image" and "text" not in vault.read(vlt, "pic.png")
    assert vault.read(vlt, "doc.pdf")["kind"] == "pdf"
    assert vault.read(vlt, "blob.bin")["kind"] == "other"
    with pytest.raises(NotFound):
        vault.read(vlt, "nope.md")


def test_read_docx_as_office(vlt: Path) -> None:
    import docx

    document = docx.Document()
    document.add_paragraph("Quarterly heron count")
    document.save(str(vlt / "report.docx"))
    got = vault.read(vlt, "report.docx")
    assert got["kind"] == "office" and "heron" in got["text"]


# ─────────────────────────────── Write ───────────────────────────────


def test_write_is_atomic_and_checks_mtime(vlt: Path) -> None:
    put(vlt, "n.md", "one")
    first = vault.read(vlt, "n.md")
    saved = vault.write(vlt, "n.md", "two", expected_mtime=first["mtime"])
    assert saved["path"] == "n.md" and (vlt / "n.md").read_text() == "two"
    # Someone else saves in between: the stale write is refused and nothing changes.
    time.sleep(0.01)
    (vlt / "n.md").write_text("from obsidian")
    os.utime(vlt / "n.md", (saved["mtime"] + 5, saved["mtime"] + 5))
    with pytest.raises(Conflict) as caught:
        vault.write(vlt, "n.md", "three", expected_mtime=saved["mtime"])
    assert caught.value.kind == "conflict" and caught.value.status_code == 409
    assert (vlt / "n.md").read_text() == "from obsidian"
    (vlt / "n.md").unlink()
    with pytest.raises(Conflict):
        vault.write(vlt, "n.md", "x", expected_mtime=saved["mtime"])
    # No temp files are left behind.
    assert [p.name for p in vlt.iterdir() if p.name.endswith(".tmp")] == []


def test_write_only_text_and_new_files_allowed(vlt: Path) -> None:
    assert vault.write(vlt, "new.md", "hi")["path"] == "new.md"
    assert vault.write(vlt, "code.py", "print(1)\n")["path"] == "code.py"
    for rel in ("a.docx", "b.png", "c.pdf"):
        with pytest.raises(BadRequest, match="Only notes and text"):
            vault.write(vlt, rel, "x")
    with pytest.raises(NotFound):
        vault.write(vlt, "nofolder/x.md", "x")


# ─────────────────────────────── Create ───────────────────────────────


def test_create_note_and_folder_unique_names(vlt: Path) -> None:
    assert vault.create_note(vlt, "", "Meeting: notes / 1") == "Meeting notes 1.md"
    assert vault.create_note(vlt, "", "Meeting: notes / 1") == "Meeting notes 1 1.md"
    assert vault.create_note(vlt, "", "  ") == "Untitled.md"
    assert vault.create_note(vlt, "", "untitled") == "untitled 1.md"
    assert (vlt / "Untitled.md").read_text() == ""
    assert vault.create_folder(vlt, "", "Projects") == "Projects"
    assert vault.create_folder(vlt, "", "Projects") == "Projects 1"
    assert vault.create_note(vlt, "Projects", "Plan") == "Projects/Plan.md"
    with pytest.raises(NotFound):
        vault.create_note(vlt, "nope", "x")


# ─────────────────────────────── Front matter ───────────────────────────────


def test_update_frontmatter_keeps_unknown_keys() -> None:
    text = "---\ntitle: Old\ncustom:\n  nested: 1\n  deeper: [a]\nweird line\ntags:\n  - a\n---\nBody [[x]]\n"
    out = vault.update_frontmatter(text, {"title": "New: one", "status": "done", "tags": ...})
    assert out == '---\ntitle: "New: one"\ncustom:\n  nested: 1\n  deeper: [a]\nweird line\nstatus: done\n---\nBody [[x]]\n'
    assert vault.update_frontmatter("Just body", {"aliases": ["A", "B"]}) == "---\naliases:\n  - A\n  - B\n---\nJust body"
    meta, body = vault.split_frontmatter(vault.dump_frontmatter({"a": "x: y", "b": True, "c": [], "d": None}) + "rest")
    assert meta == {"a": "x: y", "b": True, "c": [], "d": []}
    assert body == "rest"


def test_frontmatter_edge_cases() -> None:
    assert vault.split_frontmatter("---\n---\nbody") == ({}, "body")
    assert vault.split_frontmatter("--- not front\nbody")[0] == {}
    meta, _ = vault.split_frontmatter("---\nup: [[Home]]\nalias: Solo\nlist: ['a, b', c]\n---\n")
    assert meta["up"] == "[[Home]]" and meta["list"] == ["a, b", "c"]
    assert vault.aliases_of(meta) == ["Solo"]


# ─────────────────────────────── Links ───────────────────────────────


def test_links_of_ignores_code_and_reads_embeds() -> None:
    text = (
        "See [[Alpha]] and [[Beta|shown]] and [[Gamma#Part]] and ![[pic.png]].\n"
        "Inline `[[NotThis]]` and ``a ` [[NorThis]]`` here.\n"
        "```\n[[InFence]]\n```\n"
        "~~~~python\n[[InTilde]]\n~~~~\n"
        "| [[Table\\|alias]] | [[#Local heading]] | [[Folder/Deep]] | [[Alpha]] |\n"
    )
    assert vault.links_of(text) == ["Alpha", "Beta", "Gamma", "pic.png", "Table", "Folder/Deep"]
    assert vault.links_of("```\nunclosed [[X]]") == []
    assert vault.links_of("no links") == []


def test_resolve_link_rules(vlt: Path) -> None:
    put(vlt, "Topic.md")
    put(vlt, "deep/er/Topic.md")
    put(vlt, "a/Same.md")
    put(vlt, "b/c/Same.md")
    put(vlt, "Projects/Sub/Plan.md", "---\naliases: [Roadmap, The Plan]\n---\n")
    put(vlt, "img/photo.png")
    put(vlt, "Notes/Here.md")
    put(vlt, "Notes/Near.md")
    r = lambda target, frm=None: vault.resolve_link(vlt, target, frm)  # noqa: E731
    assert r("Topic") == "Topic.md"
    assert r("topic.MD") == "Topic.md"
    assert r("deep/er/Topic") == "deep/er/Topic.md"
    assert r("Same") == "a/Same.md"  # shortest path wins
    assert r("c/Same") == "b/c/Same.md"  # a path that ends a file's path
    assert r("Plan#Goals|the goals") == "Projects/Sub/Plan.md"
    assert r("roadmap") == "Projects/Sub/Plan.md"
    assert r("photo.png") == "img/photo.png"
    assert r("photo") is None  # only notes match without their suffix
    assert r("./Near", "Notes/Here.md") == "Notes/Near.md"
    assert r("../Topic", "Notes/Here.md") == "Topic.md"
    assert r("../../x", "Notes/Here.md") is None
    assert r("Missing") is None and r("") is None
    index = vault.NamesIndex.build(vlt)
    assert vault.resolve_link(vlt, "The Plan", None, index) == "Projects/Sub/Plan.md"


def test_obsidian_uri(vlt: Path) -> None:
    put(vlt, "My Notes/Plan & more.md")
    uri = vault.obsidian_uri(vlt, "My Notes/Plan & more.md")
    assert uri.startswith("obsidian://open?path=%2F") or uri.startswith("obsidian://open?path=")
    assert " " not in uri and "&" not in uri.split("?", 1)[1]
    assert unquote(uri.split("path=", 1)[1]) == str(vlt / "My Notes" / "Plan & more.md")


# ─────────────────────────────── Rename and move ───────────────────────────────


def test_rename_rewrites_links_in_three_styles(vlt: Path) -> None:
    put(vlt, "Projects/Old.md", "---\naliases: [Legacy]\n---\nThe note\n")
    put(vlt, "Hub.md", "Name [[Old]], shown [[Old|the old one]], heading [[Old#Part two]], path [[Projects/Old]], "
        "with ext [[Old.md]], alias [[Legacy]], embed ![[Old]], code `[[Old]]`, other [[Older]].\n")
    put(vlt, "Projects/Side.md", "up: [[Projects/Old#Top|back]]\n```\n[[Old]]\n```\n")
    put(vlt, "Unrelated.md", "Nothing about it [[Hub]]")
    before = (vlt / "Unrelated.md").stat().st_mtime
    result = vault.rename(vlt, "Projects/Old.md", "Fresh")
    assert result["path"] == "Projects/Fresh.md"
    assert result["updated"] == ["Hub.md", "Projects/Side.md"]
    assert (vlt / "Hub.md").read_text() == (
        "Name [[Fresh]], shown [[Fresh|the old one]], heading [[Fresh#Part two]], path [[Projects/Fresh]], "
        "with ext [[Fresh.md]], alias [[Legacy]], embed ![[Fresh]], code `[[Old]]`, other [[Older]].\n"
    )
    assert (vlt / "Projects/Side.md").read_text() == "up: [[Projects/Fresh#Top|back]]\n```\n[[Old]]\n```\n"
    assert (vlt / "Unrelated.md").stat().st_mtime == before
    assert not (vlt / "Projects/Old.md").exists()


def test_rename_uses_a_path_when_the_new_name_is_taken_elsewhere(vlt: Path) -> None:
    put(vlt, "Other/Deeper/Fresh.md")
    put(vlt, "Work/Draft.md")
    put(vlt, "Index.md", "[[Draft]] and [[Fresh]]")
    vault.rename(vlt, "Work/Draft.md", "Fresh")
    # Both are named Fresh now and the shorter path wins: [[Fresh]] means the renamed
    # note, so the link that meant the other one gets its full path.
    assert (vlt / "Index.md").read_text() == "[[Fresh]] and [[Other/Deeper/Fresh]]"


def test_rename_rules(vlt: Path) -> None:
    put(vlt, "a.md")
    put(vlt, "b.md")
    with pytest.raises(BadRequest, match="already"):
        vault.rename(vlt, "a.md", "B")
    with pytest.raises(BadRequest):
        vault.rename(vlt, "a.md", "x/y")
    with pytest.raises(BadRequest):
        vault.rename(vlt, "a.md", "with [brackets]")
    with pytest.raises(BadRequest):
        vault.rename(vlt, "a.md", ".hidden")
    with pytest.raises(BadRequest):
        vault.rename(vlt, "", "root")
    with pytest.raises(NotFound):
        vault.rename(vlt, "gone.md", "x")
    assert vault.rename(vlt, "a.md", "Plan v1.2")["path"] == "Plan v1.2.md"
    assert vault.rename(vlt, "Plan v1.2.md", "plan V1.2.md")["path"] == "plan V1.2.md"


def test_rename_folder_rewrites_path_links(vlt: Path) -> None:
    put(vlt, "Area/Inner.md")
    put(vlt, "Area/pic.png")
    put(vlt, "Start.md", "[[Area/Inner]] [[Inner]] ![[Area/pic.png]]")
    result = vault.rename(vlt, "Area", "Region")
    assert result == {"path": "Region", "updated": ["Start.md"]}
    assert (vlt / "Start.md").read_text() == "[[Region/Inner]] [[Inner]] ![[Region/pic.png]]"


def test_move_keeps_links_working(vlt: Path) -> None:
    put(vlt, "Inbox/Idea.md", "Back to [[./Sibling]] and [[Hub]]")
    put(vlt, "Inbox/Sibling.md")
    put(vlt, "Archive/.keep")
    put(vlt, "Hub.md", "[[Idea]] [[Inbox/Idea|full]]")
    result = vault.move(vlt, "Inbox/Idea.md", "Archive")
    assert result["path"] == "Archive/Idea.md"
    assert result["updated"] == ["Archive/Idea.md", "Hub.md"]
    assert (vlt / "Hub.md").read_text() == "[[Idea]] [[Archive/Idea|full]]"
    # A link relative to the note's old folder is aimed again from where it is now.
    assert (vlt / "Archive/Idea.md").read_text() == "Back to [[Inbox/Sibling]] and [[Hub]]"


def test_move_rules(vlt: Path) -> None:
    put(vlt, "x.md")
    put(vlt, "Dir/x.md")
    put(vlt, "Dir/Sub/y.md")
    with pytest.raises(BadRequest, match="already"):
        vault.move(vlt, "x.md", "Dir")
    with pytest.raises(BadRequest, match="itself"):
        vault.move(vlt, "Dir", "Dir/Sub")
    with pytest.raises(NotFound):
        vault.move(vlt, "x.md", "Nowhere")
    with pytest.raises(BadRequest):
        vault.move(vlt, "x.md", "../")
    assert vault.move(vlt, "Dir/Sub", "") == {"path": "Sub", "updated": []}
    assert vault.move(vlt, "Sub/y.md", "Sub") == {"path": "Sub/y.md", "updated": []}


# ─────────────────────────────── Trash ───────────────────────────────


def test_trash_moves_into_obsidian_trash_with_free_names(vlt: Path) -> None:
    put(vlt, "a/Note.md", "one")
    put(vlt, "b/Note.md", "two")
    put(vlt, "c/Note.md", "three")
    put(vlt, "Folder/inside.md")
    assert vault.trash(vlt, "a/Note.md") == {"trashed_as": ".trash/Note.md"}
    assert vault.trash(vlt, "b/Note.md") == {"trashed_as": ".trash/Note 1.md"}
    assert vault.trash(vlt, "c/Note.md") == {"trashed_as": ".trash/Note 2.md"}
    assert (vlt / ".trash/Note 1.md").read_text() == "two"
    assert vault.trash(vlt, "Folder") == {"trashed_as": ".trash/Folder"}
    assert (vlt / ".trash/Folder/inside.md").exists()
    assert ".trash" not in [e["name"] for e in vault.tree(vlt)]
    with pytest.raises(BadRequest):
        vault.trash(vlt, ".trash/Note.md")
    with pytest.raises(BadRequest):
        vault.trash(vlt, "")
    with pytest.raises(NotFound):
        vault.trash(vlt, "a/Note.md")


def test_walk_skips_hidden_and_tool_folders(vlt: Path) -> None:
    put(vlt, "keep.md")
    put(vlt, ".git/config")
    put(vlt, "node_modules/x.js")
    put(vlt, ".trash/old.md")
    put(vlt, "sub/.hidden.md")
    put(vlt, "sub/ok.txt")
    assert sorted(rel for rel, _p, _s in vault.walk(vlt)) == ["keep.md", "sub/ok.txt"]
