"""The chat's mail tools against the real mail backend and the fake mail server."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.database import MailNewDraft, MailOutgoing, SessionLocal, set_pref
from src import chat
from tests.fakemodel import FakeModel
from tests.mailfixtures import account, mail_app, mail_server, synced  # noqa: F401  pytest fixtures

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "m"}


@pytest.fixture
def ready(synced, env):  # noqa: F811
    vault = env["home"] / "Vault"
    (vault / ".obsidian").mkdir(parents=True)
    db = SessionLocal()
    try:
        set_pref(db, "vaultPath", str(vault))
        set_pref(db, "model", LOCAL)
        db.commit()
        session = chat.create_session(db)
        return session.id
    finally:
        db.close()


def run(session_id: str, fake: FakeModel, answer: bool | None = None) -> list[dict[str, Any]]:
    async def go() -> list[dict[str, Any]]:
        events = []
        async for event in chat.run_turn(session_id, "Do the mail", transport=fake.transport):
            events.append(event)
            if event["type"] == "confirm" and answer is not None:
                chat.answer_confirm(event["id"], answer)
        return events

    return asyncio.run(go())


def test_mail_tools_are_offered_once_an_account_exists(ready) -> None:
    fake = FakeModel([[("text", "Ok")]])
    run(ready, fake)
    names = {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}
    assert {"mail_search", "mail_read", "mail_draft", "mail_send"} <= names


def test_search_read_and_draft(ready) -> None:
    db = SessionLocal()
    try:
        from src import mailservice

        first = mailservice.list_messages(db, limit=1)[0]
    finally:
        db.close()
    fake = FakeModel([
        [("call", "mail_search", {"query": ""})],
        [("call", "mail_read", {"id": first["id"]})],
        [("call", "mail_draft", {"to": ["lena@nordvik.example"], "subject": "Re: numbers", "body": "Thanks.\nI will look."})],
        [("text", "Done.")],
    ])
    events = run(ready, fake)
    steps = [e for e in events if e["type"] == "step" and e["status"] != "running"]
    assert [s["status"] for s in steps] == ["done", "done", "done"]
    assert first["id"] in fake.requests[1]["body"]["messages"][-1]["content"]
    assert "written by others" in fake.requests[2]["body"]["messages"][-1]["content"]
    db = SessionLocal()
    try:
        drafts = db.query(MailNewDraft).all()
        assert len(drafts) == 1 and "lena@nordvik.example" in (drafts[0].to_json or "")
        assert drafts[0].body == "Thanks.\nI will look." and drafts[0].subject == "Re: numbers", "the draft keeps its text"
        assert drafts[0].source == "chat"
    finally:
        db.close()


def test_sending_waits_for_the_ok_and_no_means_nothing_is_queued(ready) -> None:
    send = [("call", "mail_send", {"to": ["lena@nordvik.example"], "subject": "Q3", "body": "Attached soon."})]
    events = run(ready, FakeModel([send, [("text", "Not sent.")]]), answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Send this email to 1 person?" and "lena@nordvik.example" in confirm["detail"]
    assert "Attached soon." in confirm["detail"]
    db = SessionLocal()
    try:
        assert db.query(MailOutgoing).count() == 0
    finally:
        db.close()
    run(ready, FakeModel([send, [("text", "Sent.")]]), answer=True)
    db = SessionLocal()
    try:
        rows = db.query(MailOutgoing).all()
        assert len(rows) == 1 and "lena@nordvik.example" in (rows[0].to_json or "")
    finally:
        db.close()
