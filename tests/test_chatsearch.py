"""Searching all chats: the FTS5 index over what was said, kept current by
triggers, filled for older chats on start, and the search route."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from core import database
from core.database import ChatMessage, ChatSession, set_pref
from src import chat, chatindex
from tests.fakemodel import FakeModel
from tests.test_chat import LOCAL, run


@pytest.fixture
def model(db) -> None:
    set_pref(db, "model", LOCAL)
    db.commit()


def _say(db, session_id: str, role: str, content: str) -> ChatMessage:
    return chat._save(db, session_id, role, content)


def _ids(results: list[dict]) -> list[str]:
    return [r["sessionId"] for r in results]


def test_messages_and_answers_are_found_by_word_prefix(db) -> None:
    session = chat.create_session(db, "Plans")
    _say(db, session.id, "user", "When does the foundation ship?")
    _say(db, session.id, "assistant", "The **foundation** ships on Monday.")
    results = chatindex.search(db, "foundat")
    assert _ids(results) == [session.id]
    assert results[0]["title"] == "Plans"
    first = results[0]["matches"][0]
    assert first["role"] == "assistant" and first["snippet"] == "The foundation ships on Monday."
    assert [first["snippet"][a:b] for a, b in first["hits"]] == ["foundation"]
    assert [m["role"] for m in results[0]["matches"]] == ["assistant", "user"], "newest first"
    assert _ids(chatindex.search(db, "SHIP mon")) == [session.id], "every word, any case, as a prefix"
    assert chatindex.search(db, "foundation tuesday") == []


def test_tool_results_are_not_searched(db, model, env) -> None:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "notes.md").write_text("Zanzibar inventory list.", encoding="utf-8")
    set_pref(db, "vaultPath", str(folder))
    db.commit()
    session = chat.create_session(db)
    run(session.id, "Read my notes", FakeModel([[("call", "read_file", {"path": "notes.md"})], [("text", "It is a list.")]]))
    assert db.query(ChatMessage).filter_by(session_id=session.id, role="tool").count() == 1
    assert chatindex.search(db, "zanzibar") == []
    assert _ids(chatindex.search(db, "list")) == [session.id]


def test_quotes_and_search_syntax_are_safe_and_empty_finds_nothing(db) -> None:
    session = chat.create_session(db)
    _say(db, session.id, "user", 'She said "ship it" (twice) AND left.')
    for q in ['"ship', 'ship"*', "(twice", "AND", "NEAR(ship", "ship OR", "*", "-ship", "ship:it", "'"]:
        found = chatindex.search(db, q)
        assert isinstance(found, list), q
    assert _ids(chatindex.search(db, '"ship')) == [session.id]
    assert _ids(chatindex.search(db, "and")) == [session.id], "AND is a word, not an operator"
    for q in ["", "   ", '""', "*", "()"]:
        assert chatindex.search(db, q) == [], q


def test_an_answer_that_grows_or_changes_is_found_by_its_new_words(db) -> None:
    session = chat.create_session(db)
    row = _say(db, session.id, "assistant", "")
    assert chatindex.search(db, "pretzel") == []
    row.content = "A pretzel stand."
    db.commit()
    assert _ids(chatindex.search(db, "pretzel")) == [session.id]
    row.content = "A bagel stand."
    db.commit()
    assert chatindex.search(db, "pretzel") == []
    assert _ids(chatindex.search(db, "bagel")) == [session.id]


def test_retry_takes_the_failed_answer_out_of_the_index(db, model) -> None:
    session = chat.create_session(db)
    run(session.id, "Summarize the plan", FakeModel([[("text", "Marmalade first.")]]))
    assert _ids(chatindex.search(db, "marmalade")) == [session.id]
    run(session.id, "", FakeModel([[("text", "Ship the foundation.")]]), retry=True)
    assert chatindex.search(db, "marmalade") == []
    assert _ids(chatindex.search(db, "foundation")) == [session.id]
    assert _ids(chatindex.search(db, "summarize")) == [session.id], "the message itself stays"


def test_a_deleted_chat_leaves_the_index(db) -> None:
    keep, gone = chat.create_session(db, "Keep"), chat.create_session(db, "Gone")
    _say(db, keep.id, "user", "Rye bread order")
    _say(db, gone.id, "user", "Rye flour order")
    chat.delete_session(db, gone.id)
    assert _ids(chatindex.search(db, "rye")) == [keep.id]
    assert db.execute(text("SELECT count(*) FROM chat_fts")).scalar() == 1


def test_results_are_grouped_per_chat_newest_first_and_capped(db) -> None:
    made = []
    for n in range(chatindex.MAX_CHATS + 5):
        session = chat.create_session(db, f"Chat {n}")
        for i in range(5):
            row = _say(db, session.id, "user", f"Oat delivery {i}")
            row.created_at = 1_000_000 + n * 100 + i
        made.append(session.id)
    db.commit()
    results = chatindex.search(db, "oat")
    assert len(results) == chatindex.MAX_CHATS
    assert _ids(results) == made[::-1][: chatindex.MAX_CHATS]
    assert all(len(r["matches"]) == chatindex.PER_CHAT for r in results)
    times = [m["at"] for m in results[0]["matches"]]
    assert times == sorted(times, reverse=True) and results[0]["at"] == times[0]


def test_an_answer_in_several_rounds_points_at_the_answer_the_page_shows(db) -> None:
    session = chat.create_session(db)
    _say(db, session.id, "user", "Count the files")
    chat._save(db, session.id, "assistant", "", tool_calls=[{"id": "c1", "name": "list_files", "arguments": {}}])
    chat._save(db, session.id, "tool", "a.md b.md", tool_call_id="c1", name="list_files")
    _say(db, session.id, "assistant", "There are two quince files.")
    shown = chat.transcript(db, session.id)
    match = chatindex.search(db, "quince")[0]["matches"][0]
    assert match["messageId"] == shown[1]["id"]
    assert chatindex.search(db, "count")[0]["matches"][0]["messageId"] == shown[0]["id"]


def test_existing_messages_are_indexed_on_start_and_nothing_is_dropped(db, env) -> None:
    session = chat.create_session(db, "Older")
    _say(db, session.id, "user", "Walnut harvest")
    # A data file from before the index: no table, no triggers, a message saved without them.
    with database.engine().begin() as conn:
        for trigger in ("chat_fts_insert", "chat_fts_delete", "chat_fts_update"):
            conn.execute(text(f"DROP TRIGGER {trigger}"))
        conn.execute(text("DROP TABLE chat_fts"))
    _say(db, session.id, "assistant", "The walnut harvest starts in October.")
    before = [(r.id, r.content) for r in db.query(ChatMessage).order_by(ChatMessage.seq)]
    database.init_db()
    db.expire_all()
    assert [(r.id, r.content) for r in db.query(ChatMessage).order_by(ChatMessage.seq)] == before
    assert db.get(ChatSession, session.id).title == "Older"
    assert len(chatindex.search(db, "walnut")[0]["matches"]) == 2
    assert chatindex.ensure(database.engine()) == {"available": True, "created": False, "filled": 0}, "a second start changes nothing"
    _say(db, session.id, "user", "And the almonds?")
    assert _ids(chatindex.search(db, "almonds")) == [session.id], "the triggers are back"


def test_an_index_that_drifted_is_rebuilt_on_start(db) -> None:
    session = chat.create_session(db)
    _say(db, session.id, "user", "Hazelnut prices")
    db.execute(text("DELETE FROM chat_fts"))
    db.commit()
    assert chatindex.search(db, "hazelnut") == []
    result = chatindex.ensure(database.engine())
    assert result["filled"] == 1
    assert _ids(chatindex.search(db, "hazelnut")) == [session.id]


def test_without_fts5_the_search_still_works(db, monkeypatch) -> None:
    session = chat.create_session(db)
    _say(db, session.id, "user", "Chestnut soup")
    _say(db, session.id, "tool", "chestnut in a tool result")
    monkeypatch.setitem(chatindex._STATE, "fts", False)
    results = chatindex.search(db, "chestn")
    assert _ids(results) == [session.id] and len(results[0]["matches"]) == 1
    assert chatindex.search(db, "") == []


def test_the_search_route(client, db) -> None:
    session = chat.create_session(db, "Supplier review")
    _say(db, session.id, "user", "Week 41: deliveries were late.")
    found = client.get("/api/chat/search", params={"q": "deliver"}).json()["results"]
    assert [(r["sessionId"], r["title"]) for r in found] == [(session.id, "Supplier review")]
    match = found[0]["matches"][0]
    assert set(match) == {"messageId", "role", "snippet", "hits", "at"}
    assert client.get("/api/chat/search", params={"q": ""}).json() == {"results": []}
    assert client.get("/api/chat/search").json() == {"results": []}
    assert client.get("/api/chat/search", params={"q": '"("'}).status_code == 200
    assert json.dumps(found).count("Week 41") == 1


def test_the_matching_line_starts_close_to_the_match() -> None:
    content = "## Notes\n" + "Some words before the part that matters, " * 4 + "then the **walnut** harvest starts in October."
    snippet, hits = chatindex.line(content, ["walnut"])
    assert snippet.startswith("...") and "**" not in snippet and "##" not in snippet
    assert [snippet[a:b] for a, b in hits] == ["walnut"]
    assert hits[0][0] <= chatindex.LEAD_CHARS + 3
    short, short_hits = chatindex.line("Walnuts and more walnut cake", ["walnut"])
    assert short == "Walnuts and more walnut cake"
    assert [short[a:b] for a, b in short_hits] == ["Walnuts", "walnut"]
    assert chatindex.line("", ["x"]) == ("", [])


def test_the_matching_line_shows_plain_text() -> None:
    from src import chatindex

    answer = "For the Falcon project:\n\n- **Travel cap:** ==green:6,500 EUR==\n- Review: ==December 9== in [the plan](Notes/plan.md), ~~maybe~~"
    shown, hits = chatindex.line(answer, ["december"])
    assert "==" not in shown and "**" not in shown and "~~" not in shown and "](" not in shown and "- " not in shown
    assert "Review: December 9 in the plan, maybe" in shown
    assert [shown[a:b] for a, b in hits] == ["December"]
