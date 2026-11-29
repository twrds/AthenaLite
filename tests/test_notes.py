"""Notes: markdown files in Vault/Notes, their front matter, folders, renaming
after the title, the stale-write check, the trash, search, paths that try to
leave the Vault, the API with its live events, and the chat tools."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from core.database import set_pref
from core.exceptions import BadRequest, Conflict, NotFound
from src import chattools, live, notes, notetools


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    return folder.resolve()


def write(root: Path, rel: str, text: str, *, age: float = 0) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    # As written: \n stays \n on Windows too, the way a note from Obsidian is.
    path.write_bytes(text.encode("utf-8"))
    if age:
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
    return path


def events(topic: str = "notes") -> list[dict]:
    out = []
    for _, frame in list(live._ring):
        if frame.startswith("id: ") and f"\nevent: {topic}\n" in frame:
            out.append(json.loads(frame.split("data: ", 1)[1]))
    return out


# ─────────────────────────── Files and front matter ───────────────────────────


def test_a_new_note_is_a_markdown_file_with_created_in_its_front_matter(root) -> None:
    note = notes.create_note(root, "Linden Street site visit", "Site visits", "Second fix on floors 3 and 4.")
    assert note["path"] == "Notes/Site visits/Linden Street site visit.md"
    text = (root / note["path"]).read_text(encoding="utf-8")
    assert text.startswith("---\ncreated: ") and "\n---\nSecond fix on floors 3 and 4.\n" in text
    assert note["body"] == "Second fix on floors 3 and 4.\n", "the editor never sees the front matter"
    assert note["folder"] == "Site visits" and note["title"] == "Linden Street site visit" and note["pinned"] is False
    again = notes.create_note(root, "Linden Street site visit", "Site visits")
    assert again["path"] == "Notes/Site visits/Linden Street site visit 1.md", "a taken name gets a number"
    assert notes.create_note(root, "  ")["path"] == "Notes/Untitled.md"
    odd = notes.create_note(root, "Quote #12 [draft]: Harbor/Mill?")
    assert "#" not in odd["path"] and "[" not in odd["path"] and odd["path"].startswith("Notes/Quote 12 draft")


def test_saving_keeps_every_other_front_matter_line_as_it_was(root) -> None:
    raw = "---\ntags: [site, snags]\nclient:\n  name: Harbor Electric\ncreated: 2026-11-02T08:15\n---\n\n# Old\n"
    write(root, "Notes/Van servicing dates.md", raw)
    note = notes.read_note(root, "Notes/Van servicing dates.md")
    assert note["body"] == "# Old\n" and note["created"] == notes._parse_created("2026-11-02T08:15")
    notes.save_note(root, note["path"], "Van 2 due on Dec 4.", expected_mtime=note["mtime"])
    text = (root / note["path"]).read_text(encoding="utf-8")
    assert text == "---\ntags: [site, snags]\nclient:\n  name: Harbor Electric\ncreated: 2026-11-02T08:15\n---\n\nVan 2 due on Dec 4.\n"
    pinned = notes.set_pinned(root, note["path"], True)
    assert pinned["pinned"] is True and "pinned: true" in (root / note["path"]).read_text(encoding="utf-8")
    assert "  name: Harbor Electric" in (root / note["path"]).read_text(encoding="utf-8")
    notes.set_pinned(root, note["path"], False)
    after = (root / note["path"]).read_text(encoding="utf-8")
    assert "pinned" not in after and after.startswith("---\ntags: [site, snags]\n")


def test_a_note_without_front_matter_stays_without_it_until_pinned(root) -> None:
    write(root, "Notes/Quote checklist.md", "Site address, access, parking, materials.\n")
    saved = notes.save_note(root, "Notes/Quote checklist.md", "Site address, access.\n")
    assert saved["changed"] and (root / "Notes/Quote checklist.md").read_text(encoding="utf-8") == "Site address, access.\n"
    same = notes.save_note(root, "Notes/Quote checklist.md", "Site address, access.")
    assert same["changed"] is False, "the same text is not written again"
    notes.set_pinned(root, "Notes/Quote checklist.md", True)
    assert (root / "Notes/Quote checklist.md").read_text(encoding="utf-8") == "---\npinned: true\n---\nSite address, access.\n"


def test_saving_refuses_to_overwrite_a_newer_file(root) -> None:
    write(root, "Notes/Call with Brightline Supply.md", "Cable prices go up 6% from January.\n")
    note = notes.read_note(root, "Notes/Call with Brightline Supply.md")
    time.sleep(0.01)
    (root / note["path"]).write_text("Changed in Obsidian.\n", encoding="utf-8")
    with pytest.raises(Conflict):
        notes.save_note(root, note["path"], "Mine.", expected_mtime=note["mtime"])
    assert (root / note["path"]).read_text(encoding="utf-8") == "Changed in Obsidian.\n"
    with pytest.raises(Conflict):
        notes.save_note(root, note["path"], "Changed in Obsidian.\n", expected_mtime=note["mtime"])
    notes.save_note(root, note["path"], "Mine.")
    assert (root / note["path"]).read_text(encoding="utf-8") == "Mine.\n", "without the check, the save goes through"


# ─────────────────────────── The list ───────────────────────────


def test_the_list_has_titles_folders_first_lines_and_no_bodies(root) -> None:
    write(root, "Notes/Site visits/Linden Street site visit.md",
          "---\npinned: true\n---\n# Linden Street site visit\n\n- [ ] Unit 14: **switch** upside down, see [[Brightline|the call]]\n", age=10)
    write(root, "Notes/Ideas for the Q1 newsletter.md", "```\ncode first\n```\nShort piece on EV chargers at home.\n", age=86_400 * 2)
    write(root, "Notes/Suppliers/Prices/Cable.md", "", age=5)
    write(root, "Notes/.hidden.md", "hidden")
    write(root, "Notes/photo.png", "not a note")
    write(root, "Projects/Elsewhere.md", "not in Notes")
    (root / "Notes" / "Meetings").mkdir()
    data = notes.list_notes(root)
    paths = [n["path"] for n in data["notes"]]
    assert paths == ["Notes/Suppliers/Prices/Cable.md", "Notes/Site visits/Linden Street site visit.md", "Notes/Ideas for the Q1 newsletter.md"]
    first = data["notes"][1]
    assert first["line"] == "Unit 14: switch upside down, see the call" and first["pinned"] is True and first["folder"] == "Site visits"
    assert data["notes"][2]["line"] == "Short piece on EV chargers at home."
    assert all("body" not in n for n in data["notes"])
    assert data["folders"] == [
        {"path": "Meetings", "name": "Meetings", "count": 0},
        {"path": "Site visits", "name": "Site visits", "count": 1},
        {"path": "Suppliers", "name": "Suppliers", "count": 1},
        {"path": "Suppliers/Prices", "name": "Prices", "count": 1},
    ]
    assert data["total"] == 3 and data["pinned"] == 1


def test_no_notes_folder_is_an_empty_list(root) -> None:
    assert notes.list_notes(root) == {"notes": [], "folders": [], "total": 0, "pinned": 0}


# ─────────────────────────── Rename, move, trash ───────────────────────────


def test_renaming_after_the_title_renames_the_file_and_its_links(root) -> None:
    write(root, "Notes/Call with Brightline Supply.md", "---\ntitle: Call with Brightline Supply\n---\nPrices.\n")
    write(root, "Notes/Site visits/Linden.md", "Order fans, see [[Call with Brightline Supply]].\n")
    write(root, "Notes/Brightline call.md", "taken\n")
    renamed = notes.rename_note(root, "Notes/Call with Brightline Supply.md", "Brightline call")
    assert renamed["path"] == "Notes/Brightline call 1.md", "a taken name gets a number"
    assert renamed["updated"] == ["Notes/Site visits/Linden.md"]
    assert "[[Brightline call 1]]" in (root / "Notes/Site visits/Linden.md").read_text(encoding="utf-8")
    assert "title: Brightline call" in (root / renamed["path"]).read_text(encoding="utf-8"), "a title key follows the name"
    case = notes.rename_note(root, renamed["path"], "brightline call 1")
    assert case["path"] == "Notes/brightline call 1.md"
    same = notes.rename_note(root, case["path"], "brightline call 1")
    assert same["path"] == case["path"] and same["updated"] == []
    assert notes.rename_note(root, case["path"], "Bad/name: [x]")["path"] == "Notes/Bad name x.md"


def test_moving_to_a_folder_and_into_the_trash(root) -> None:
    note = notes.create_note(root, "Harbor Mill callout", "", "Water in a junction box.")
    notes.create_folder(root, "Site visits")
    moved = notes.move_note(root, note["path"], "Site visits")
    assert moved["path"] == "Notes/Site visits/Harbor Mill callout.md" and moved["folder"] == "Site visits"
    back = notes.move_note(root, moved["path"], "")
    assert back["path"] == "Notes/Harbor Mill callout.md"
    with pytest.raises(NotFound):
        notes.move_note(root, back["path"], "No such folder")
    gone = notes.trash_note(root, back["path"])
    assert gone["trashedAs"] == ".trash/Harbor Mill callout.md"
    assert (root / ".trash" / "Harbor Mill callout.md").read_text(encoding="utf-8").endswith("Water in a junction box.\n")
    assert not (root / back["path"]).exists()
    with pytest.raises(NotFound):
        notes.read_note(root, back["path"])


def test_folders_are_made_renamed_and_deleted_only_when_empty(root) -> None:
    made = notes.create_folder(root, "Suppliers")
    assert made == {"path": "Suppliers", "name": "Suppliers", "count": 0} and (root / "Notes/Suppliers").is_dir()
    assert notes.create_folder(root, "Suppliers")["path"] == "Suppliers 1"
    note = notes.create_note(root, "Brightline", "Suppliers", "Cable.")
    renamed = notes.rename_folder(root, "Suppliers", "Wholesalers")
    assert renamed["path"] == "Wholesalers" and (root / "Notes/Wholesalers/Brightline.md").is_file()
    with pytest.raises(BadRequest):
        notes.rename_folder(root, "Wholesalers", "Suppliers 1")
    with pytest.raises(BadRequest, match="Only an empty folder"):
        notes.delete_folder(root, "Wholesalers")
    notes.trash_note(root, note["path"].replace("Suppliers", "Wholesalers"))
    (root / "Notes/Wholesalers/.DS_Store").write_bytes(b"x")
    assert notes.delete_folder(root, "Wholesalers") == {"path": "Wholesalers"}
    assert not (root / "Notes/Wholesalers").exists()
    with pytest.raises(BadRequest):
        notes.delete_folder(root, "")
    with pytest.raises(BadRequest):
        notes.create_folder(root, "  ")
    deep = notes.create_note(root, "Cable", "Suppliers 1/Prices")
    assert deep["path"] == "Notes/Suppliers 1/Prices/Cable.md", "a missing folder is made for a new note"


# ─────────────────────────── Search and finding ───────────────────────────


def test_search_finds_words_in_titles_and_text(root) -> None:
    write(root, "Notes/Call with Brightline Supply.md", "Cable prices go up 6% from January.\n", age=100)
    write(root, "Notes/Site visits/Linden Street site visit.md", "Order 4 extractor fans from **Brightline**.\n", age=10)
    write(root, "Notes/Toolbox talk.md", "Ladders and towers.\n")
    found = notes.search(root, "brightline")
    assert [r["path"] for r in found] == ["Notes/Call with Brightline Supply.md", "Notes/Site visits/Linden Street site visit.md"], \
        "title matches first"
    text_hit = found[1]
    assert text_hit["snippet"] == "Order 4 extractor fans from Brightline." and text_hit["hits"] == [[28, 38]]
    assert [r["title"] for r in notes.search(root, "fans linden")] == ["Linden Street site visit"], "every word, title or text"
    assert notes.search(root, "") == [] and notes.search(root, "plasterers") == []


def test_finding_a_note_by_title_or_path(root) -> None:
    write(root, "Notes/Site visits/Linden Street site visit.md", "x")
    write(root, "Notes/Linden Street site visit.md", "y")
    write(root, "Notes/Quote checklist.md", "z")
    assert notes.find(root, "Notes/Site visits/Linden Street site visit.md") == "Notes/Site visits/Linden Street site visit.md"
    assert notes.find(root, "Site visits/Linden Street site visit") == "Notes/Site visits/Linden Street site visit.md"
    assert notes.find(root, "linden street site visit") == "Notes/Linden Street site visit.md", "the shortest path wins"
    assert notes.find(root, "quote") == "Notes/Quote checklist.md", "the only one that holds the words"
    with pytest.raises(NotFound, match="Several notes"):
        notes.find(root, "linden street site")
    with pytest.raises(NotFound):
        notes.find(root, "Harbor Mill")


def test_a_link_leads_to_a_note_or_another_vault_file(root) -> None:
    write(root, "Notes/Call with Brightline Supply.md", "x")
    write(root, "Projects/Supplier review.md", "y")
    assert notes.resolve_link(root, "Call with Brightline Supply") == {"path": "Notes/Call with Brightline Supply.md", "note": True}
    assert notes.resolve_link(root, "Supplier review") == {"path": "Projects/Supplier review.md", "note": False}
    assert notes.resolve_link(root, "Nothing") == {"path": None, "note": False}


# ─────────────────────────── Staying inside the Vault ───────────────────────────


@pytest.mark.parametrize("bad", ["../outside.md", "Notes/../../outside.md", "/etc/passwd", "C:/Windows/x.md", "Notes/../Projects/a.md",
                                 "Notes/\x00.md"])
def test_paths_that_leave_the_vault_or_notes_are_refused(root, bad) -> None:
    write(root, "Projects/a.md", "not a note")
    (root.parent / "outside.md").write_text("secret", encoding="utf-8")
    notes.notes_dir(root, create=True)
    for call in (lambda: notes.read_note(root, bad), lambda: notes.save_note(root, bad, "x"), lambda: notes.trash_note(root, bad),
                 lambda: notes.rename_note(root, bad, "y"), lambda: notes.move_note(root, bad, "")):
        with pytest.raises((BadRequest, NotFound)):
            call()
    assert (root.parent / "outside.md").read_text(encoding="utf-8") == "secret"
    assert (root / "Projects/a.md").read_text(encoding="utf-8") == "not a note"


def test_folders_and_links_that_point_outside_are_refused(root, tmp_path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "Secret.md").write_text("secret", encoding="utf-8")
    notes.notes_dir(root, create=True)
    with pytest.raises(BadRequest):
        notes.create_folder(root, "x", "../..")
    with pytest.raises(BadRequest):
        notes.move_note(root, notes.create_note(root, "A")["path"], "../../elsewhere")
    os.symlink(outside, root / "Notes" / "Linked")
    assert notes.list_notes(root)["total"] == 1, "a folder link that leaves the Vault is not walked"
    with pytest.raises(BadRequest):
        notes.read_note(root, "Notes/Linked/Secret.md")
    # A whole Notes folder that leads out of the Vault.
    other = tmp_path / "Vault2"
    other.mkdir()
    os.symlink(outside, other / "Notes")
    with pytest.raises(BadRequest):
        notes.list_notes(other)


# ─────────────────────────── The API ───────────────────────────


@pytest.fixture
def api_vault(client, env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    db.commit()
    return folder.resolve()


def test_without_a_vault_the_list_says_so(client, env) -> None:
    assert client.get("/api/notes").json() == {"vault": False, "notes": [], "folders": [], "total": 0, "pinned": 0}
    assert client.post("/api/notes", json={"title": "x"}).status_code == 400


def test_the_api_makes_saves_pins_moves_and_trashes_notes_and_tells_the_page(client, api_vault) -> None:
    made = client.post("/api/notes", json={"title": "Linden Street site visit", "folder": "Site visits", "body": "Snags."}).json()["note"]
    assert made["path"] == "Notes/Site visits/Linden Street site visit.md"
    listed = client.get("/api/notes").json()
    assert listed["vault"] and listed["total"] == 1 and listed["folders"][0]["name"] == "Site visits"
    read = client.get("/api/notes/note", params={"path": made["path"]}).json()["note"]
    assert read["body"] == "Snags.\n"
    saved = client.put("/api/notes/note", json={"path": made["path"], "body": "Snags in units 12 and 14.", "expectedMtime": read["mtime"]}).json()["note"]
    assert saved["line"] == "Snags in units 12 and 14."
    stale = client.put("/api/notes/note", json={"path": made["path"], "body": "old", "expectedMtime": read["mtime"] - 100})
    assert stale.status_code == 409 and stale.json()["error"]["kind"] == "conflict"
    assert client.post("/api/notes/pin", json={"path": made["path"], "pinned": True}).json()["note"]["pinned"] is True
    renamed = client.post("/api/notes/rename", json={"path": made["path"], "title": "Linden St visit"}).json()["note"]
    assert renamed["path"] == "Notes/Site visits/Linden St visit.md"
    moved = client.post("/api/notes/move", json={"path": renamed["path"], "folder": ""}).json()["note"]
    assert moved["path"] == "Notes/Linden St visit.md"
    found = client.get("/api/notes/search", params={"q": "units"}).json()["results"]
    assert [r["path"] for r in found] == ["Notes/Linden St visit.md"]
    assert client.get("/api/notes/resolve", params={"target": "Linden St visit"}).json() == {"path": "Notes/Linden St visit.md", "note": True}
    folder = client.post("/api/notes/folders", json={"name": "Suppliers"}).json()["folder"]
    assert client.post("/api/notes/folders/rename", json={"folder": folder["path"], "name": "Wholesalers"}).json()["folder"]["path"] == "Wholesalers"
    assert client.post("/api/notes/folders/delete", json={"folder": "Wholesalers"}).json() == {"path": "Wholesalers"}
    assert client.post("/api/notes/trash", json={"path": moved["path"]}).json()["trashedAs"] == ".trash/Linden St visit.md"
    changes = [(e["change"], e.get("path")) for e in events()]
    assert changes[:2] == [("created", "Notes/Site visits/Linden Street site visit.md"), ("saved", "Notes/Site visits/Linden Street site visit.md")]
    assert ("renamed", "Notes/Site visits/Linden St visit.md") in changes and ("trashed", "Notes/Linden St visit.md") in changes
    assert all("mtime" in e for e in events() if e["change"] in ("created", "saved", "pinned"))
    assert any(e.get("changed") == "Notes/Site visits/Linden Street site visit.md" for e in events("vault")), "the Vault screen hears it too"


def test_the_api_refuses_paths_outside(client, api_vault) -> None:
    for path in ("../x.md", "Notes/../../x.md", "/etc/hosts"):
        assert client.get("/api/notes/note", params={"path": path}).status_code in (400, 404)
        assert client.put("/api/notes/note", json={"path": path, "body": "x"}).status_code in (400, 404)
    assert client.put("/api/notes/note", json={"path": "Notes/a.md", "body": 5}).status_code == 400


# ─────────────────────────── The chat tools ───────────────────────────


def tool_ctx(vault: Path, mode: str = "auto", **extra) -> chattools.ToolContext:
    return chattools.ToolContext(vault=vault, mode=mode, **extra)


def run(name: str, args: dict, ctx: chattools.ToolContext) -> chattools.Outcome:
    return asyncio.run(chattools.run(name, args, ctx))


def test_the_tools_are_registered_with_their_effects() -> None:
    assert {"notes_search", "note_read", "note_write"} <= set(chattools.TOOLS)
    assert chattools.TOOLS["notes_search"]["effect"] == "read" and chattools.TOOLS["note_read"]["effect"] == "read"
    assert chattools.TOOLS["note_write"]["effect"] == "note"
    names = {t["name"] for t in chattools.definitions(chattools.ToolContext(vault=None))}
    assert {"notes_search", "note_read", "note_write"} <= names


def test_chat_can_search_read_write_append_and_edit_notes(root) -> None:
    ctx = tool_ctx(root)
    wrote = run("note_write", {"title": "Linden Street site visit", "folder": "Site visits", "body": "## Snags\n\n- [ ] Unit 14 switch\n"}, ctx)
    assert wrote.ok and wrote.content == "Created the note Linden Street site visit in Vault/Notes/Site visits/Linden Street site visit.md."
    assert wrote.files[0]["action"] == "created" and wrote.files[0]["display"].replace("\\", "/") == "Vault/Notes/Site visits/Linden Street site visit.md"
    assert wrote.step == "Wrote the note Linden Street site visit"
    found = run("notes_search", {"query": "unit 14"}, ctx)
    assert "Linden Street site visit (folder: Site visits; path: Notes/Site visits/Linden Street site visit.md)" in found.content
    assert found.step == 'Searched notes for "unit 14", 1 match'
    read = run("note_read", {"note": "linden street site visit"}, ctx)
    assert "Folder: Site visits" in read.content and "- [ ] Unit 14 switch" in read.content and "created:" not in read.content
    added = run("note_write", {"note": "Linden Street site visit", "append": "Book the inspection for Dec 9."}, ctx)
    assert added.ok and added.files[0]["action"] == "edited" and added.files[0]["summary"] == "Added to the end."
    body = notes.read_note(root, "Notes/Site visits/Linden Street site visit.md")["body"]
    assert body == "## Snags\n\n- [ ] Unit 14 switch\n\nBook the inspection for Dec 9.\n"
    edited = run("note_write", {"note": "Vault/Notes/Site visits/Linden Street site visit.md",
                                "edits": [{"find": "- [ ] Unit 14", "replace": "- [x] Unit 14"}, {"find": "Dec 9", "replace": "Dec 10"}]}, ctx)
    assert edited.ok and "2 changes." in edited.content
    assert notes.read_note(root, "Notes/Site visits/Linden Street site visit.md")["body"].endswith("- [x] Unit 14 switch\n\nBook the inspection for Dec 10.\n")
    text = (root / "Notes/Site visits/Linden Street site visit.md").read_text(encoding="utf-8")
    assert text.startswith("---\ncreated: "), "the front matter stays"


def test_edits_that_do_not_match_change_nothing(root) -> None:
    ctx = tool_ctx(root)
    run("note_write", {"title": "Quote checklist", "body": "Site address, access."}, ctx)
    before = (root / "Notes/Quote checklist.md").read_text(encoding="utf-8")
    failed = run("note_write", {"note": "Quote checklist", "edits": [{"find": "Site", "replace": "Job"}, {"find": "parking", "replace": "x"}]}, ctx)
    assert not failed.ok and "Nothing was changed" in failed.content
    assert (root / "Notes/Quote checklist.md").read_text(encoding="utf-8") == before
    missing = run("note_read", {"note": "Harbor Mill"}, ctx)
    assert not missing.ok and "There is no note called Harbor Mill" in missing.content
    nameless = run("note_write", {"body": "x"}, ctx)
    assert not nameless.ok and "needs a title" in nameless.content
    outside = run("note_write", {"note": "../../etc/passwd", "append": "x"}, ctx)
    assert not outside.ok
    assert not run("notes_search", {"query": "x"}, tool_ctx(None)).ok  # type: ignore[arg-type]


def test_note_write_follows_auto_and_ask_first(root) -> None:
    args = {"title": "Harbor Mill callout", "folder": "Site visits", "body": "Water in a junction box."}
    assert notetools.decision("note_write", args, tool_ctx(root, "auto")).action == "allow"
    asked = notetools.decision("note_write", args, tool_ctx(root, "ask"))
    assert asked.action == "ask" and asked.title == "Save a new note in Site visits, Harbor Mill callout?"
    assert asked.detail == "Water in a junction box."
    append = notetools.decision("note_write", {"note": "Linden", "append": "More."}, tool_ctx(root, "ask"))
    assert append.title == "Add to the note Linden?" and append.detail == "More."
    edit = notetools.decision("note_write", {"note": "Linden", "edits": [{"find": "a", "replace": "b"}]}, tool_ctx(root, "ask"))
    assert edit.title == "Change the note Linden?" and edit.detail == "- a -> b"
    assert notetools.decision("note_read", {"note": "x"}, tool_ctx(root, "ask")).action == "allow"
    read_only = tool_ctx(root, "auto", read_only=[root])
    assert notetools.decision("note_write", args, read_only).action == "deny"
    # Until chattools sends the "note" effect here, reads still run in both modes.
    assert chattools.decide("notes_search", {"query": "x"}, tool_ctx(root, "ask")).action == "allow"
    assert chattools.decide("note_read", {"note": "x"}, tool_ctx(root, "ask")).action == "allow"


def test_the_tools_tell_the_notes_screen(client, api_vault) -> None:
    run("note_write", {"title": "Toolbox talk", "body": "Ladders."}, tool_ctx(api_vault))
    assert [e["change"] for e in events()][-1] == "created"
