"""Chat's tools in areas that open on demand (src/toolareas.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.database import ChatSession, set_pref
from src import chat, chattools, contextfit, toolareas
from tests.fakemodel import FakeModel
from tests.test_chat import LOCAL, run


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Notes").mkdir()
    (folder / "Notes" / "plan.md").write_text("# Plan\nShip the foundation.\n", encoding="utf-8")
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def names(request: dict) -> set[str]:
    return {t["function"]["name"] for t in request["body"].get("tools") or []}


def door(request: dict) -> dict:
    return next(t["function"] for t in request["body"]["tools"] if t["function"]["name"] == "open_tools")


def opened(db, session_id: str) -> list[str]:
    db.expire_all()
    return json.loads(db.get(ChatSession, session_id).open_areas_json or "[]")


def test_a_new_chat_carries_the_core_tools_and_a_door_to_the_rest(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hello.")]])
    run(session.id, "Hi", fake)
    offered = names(fake.requests[0])
    assert {"read_file", "write_file", "run_python", "web_search", "skill_list", "memory_search", "open_tools"} <= offered
    assert not offered & {"create_word", "create_spreadsheet", "note_write", "app_create", "graph_query"}
    described = door(fake.requests[0])
    assert described["description"].startswith("Get tools that are put away until needed.")
    assert "documents (make and change Word, Excel and PowerPoint files, move files to the trash)" in described["description"]
    assert "notes (" in described["description"] and "apps (" in described["description"]
    # Mail and calendar are not set up here, so they are not areas either.
    assert "mail (" not in described["description"] and "calendar (" not in described["description"]
    system = fake.requests[0]["body"]["messages"][0]["content"]
    assert ("Some tools are put away until needed. open_tools lists them and gets them, and calling one by name works "
            "too. Check there before saying you cannot do something.") in system
    assert opened(db, session.id) == []


def test_the_core_set_is_well_under_half_of_every_tool(db, vault) -> None:
    ctx = chattools.ToolContext(vault=vault, mail=True, calendar=True, memory="chat", skills=[{"name": "s", "description": "d"}])
    every = contextfit.tokens([], chattools.definitions(ctx))
    ctx.areas = set()
    core = contextfit.tokens([], chattools.definitions(ctx))
    assert every > 8_000 and core < 3_500


def test_words_in_the_message_open_an_area_for_the_rest_of_the_chat(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Sure.")]])
    run(session.id, "Make a Word document of the plan", fake)
    assert {"create_word", "edit_spreadsheet", "move_to_trash"} <= names(fake.requests[0])
    assert "note_write" not in names(fake.requests[0])
    assert opened(db, session.id) == ["documents"]
    later = FakeModel([[("text", "You're welcome.")]])
    run(session.id, "Thanks", later)
    assert "create_word" in names(later.requests[0])
    assert "documents (" not in door(later.requests[0])["description"]


def test_the_model_opens_an_area_with_open_tools(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "open_tools", {"area": "Notes"})],
        [("call", "open_tools", {"area": "recipes"})],
        [("text", "Done.")],
    ])
    events = run(session.id, "Find what I wrote about the launch", fake)
    steps = [(e["status"], e["label"]) for e in events if e["type"] == "step"]
    assert steps[:2] == [("running", "Getting the Notes tools"), ("done", "Opened the notes tools")]
    assert "note_write" not in names(fake.requests[0]) and "note_write" in names(fake.requests[1])
    result = fake.requests[1]["body"]["messages"][-1]["content"]
    assert result.startswith("Opened. These tools can be used from the next step:\nnotes: notes_search, note_read, note_write")
    refused = fake.requests[2]["body"]["messages"][-1]["content"]
    assert "There is no area called recipes. Areas still put away: documents, apps, downloads." in refused
    assert opened(db, session.id) == ["notes"]


def test_a_tool_called_by_name_opens_its_area_and_runs(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "create_spreadsheet", {"path": "Reports/q.xlsx", "sheets": [{"name": "Q", "rows": [["a"], [1]]}]})],
        [("text", "Saved.")],
    ])
    events = run(session.id, "Put the numbers in a file", fake, answer=True)
    assert "create_spreadsheet" not in names(fake.requests[0])
    assert "create_spreadsheet" in names(fake.requests[1])
    assert (vault / "Reports" / "q.xlsx").is_file()
    assert [e["status"] for e in events if e["type"] == "step"][-1] == "done"
    assert opened(db, session.id) == ["documents"]


def test_the_chat_beside_an_app_starts_with_the_app_tools(db, vault) -> None:
    session = chat.create_session(db)
    session.app_id = "trip-planner"
    db.commit()
    fake = FakeModel([[("text", "Sure.")]])
    run(session.id, "Add a column", fake)
    assert {"app_page_edit", "app_create", "app_guide"} <= names(fake.requests[0])
    assert opened(db, session.id) == ["apps"]


def test_mail_and_calendar_are_areas_once_set_up_and_their_words_open_them(vault) -> None:
    ctx = chattools.ToolContext(vault=vault, mail=True, calendar=True)
    assert toolareas.available(ctx) == ["documents", "notes", "mail", "calendar", "apps", "downloads"]
    assert toolareas.wanted("Any unread email from Sam? And what is on my calendar tomorrow", ctx) == {"mail", "calendar"}
    assert toolareas.wanted("Use mail_draft for it", ctx) == {"mail"}
    assert toolareas.wanted("Forecast the allocation from the two Excel files", ctx) == {"documents"}
    assert toolareas.wanted("Hello there", ctx) == set()


def test_a_connection_is_its_own_area_opened_by_its_name(vault) -> None:
    spec = {"description": "Search the web.", "parameters": {"type": "object", "properties": {}},
            "connection": {"id": "c1", "name": "Firecrawl"}}
    ctx = chattools.ToolContext(vault=vault, extra={"firecrawl__search": spec, "firecrawl__scrape": spec})
    ctx.areas = set()
    assert toolareas.available(ctx) == ["documents", "notes", "apps", "downloads", "connection:c1"]
    assert "firecrawl__search" not in {t["name"] for t in chattools.definitions(ctx)}
    assert "Firecrawl (the tools of that connection)" in toolareas.door(ctx)["description"]
    assert toolareas.wanted("Use firecrawl to look at the Nordic market", ctx) == {"connection:c1"}
    assert toolareas.find("firecrawl", ctx) == ({"connection:c1"}, [])
    ctx.areas = {"connection:c1"}
    assert {"firecrawl__search", "firecrawl__scrape"} <= {t["name"] for t in chattools.definitions(ctx)}


def test_an_agent_run_names_its_own_tools_and_gets_no_areas(db, vault) -> None:
    session = chat.create_session(db)
    session.kind = "agent"
    db.commit()
    ctx = chattools.ToolContext(vault=vault, allowed=frozenset({"read_file", "create_word"}))
    toolareas.start(db, session, "Hi", ctx)
    assert ctx.areas is None
    assert {t["name"] for t in chattools.definitions(ctx)} == {"read_file", "create_word", "result_read"}
