"""The chat loop and its tools, against a fake model."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.database import ChatMessage, set_pref, set_secret
from src import chat, chattools, live
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}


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


def run(session_id: str, text: str, fake: FakeModel, *, answer: bool | None = None, stop_on: str | None = None, **kwargs: Any) -> list[dict]:
    async def go() -> list[dict]:
        events = []
        async for event in chat.run_turn(session_id, text, transport=fake.transport, **kwargs):
            events.append(event)
            if event["type"] == "confirm" and answer is not None:
                assert chat.answer_confirm(event["id"], answer)
            if stop_on and event["type"] == stop_on:
                chat.request_stop(session_id)
        return events

    return asyncio.run(go())


def test_a_plain_answer_is_streamed_and_saved(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hello there.")]])
    events = run(session.id, "Hi", fake)
    kinds = [e["type"] for e in events]
    assert kinds[0] == "start" and kinds[-1] == "done"
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Hello there."
    messages = chat.transcript(db, session.id)
    assert [(m["role"], m["text"]) for m in messages] == [("user", "Hi"), ("assistant", "Hello there.")]
    db.expire_all()
    assert db.get(type(session), session.id).title == "Hi"
    system = fake.requests[0]["body"]["messages"][0]["content"]
    assert "Vault" in system and "Athena" in system


def test_tools_run_and_the_answer_uses_them(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "read_file", {"path": "Notes/plan.md"})],
        [("call", "write_file", {"path": "Notes/summary.md", "content": "Ship it."})],
        [("text", "Saved a summary.")],
    ])
    events = run(session.id, "Summarize my plan", fake)
    steps = [e for e in events if e["type"] == "step"]
    assert [(s["status"], s["label"]) for s in steps] == [
        ("running", "Reading plan.md"), ("done", "Read plan.md"),
        ("running", "Writing summary.md"), ("done", f"Wrote {Path('Vault') / 'Notes' / 'summary.md'}"),
    ]
    files = next(e["files"] for e in events if e["type"] == "files")
    assert files[0]["name"] == "summary.md" and files[0]["action"] == "created"
    assert (vault / "Notes" / "summary.md").read_text() == "Ship it."
    second = fake.requests[1]["body"]["messages"]
    assert second[-1]["role"] == "tool" and "Ship the foundation." in second[-1]["content"]
    turn = chat.transcript(db, session.id)[1]
    assert turn["text"] == "Saved a summary."
    assert [s["status"] for s in turn["steps"]] == ["done", "done"]
    assert turn["files"][0]["name"] == "summary.md"


def test_history_is_sent_on_the_next_turn(db, vault) -> None:
    session = chat.create_session(db)
    run(session.id, "Read it", FakeModel([[("call", "read_file", {"path": "Notes/plan.md"})], [("text", "It says ship.")]]))
    fake = FakeModel([[("text", "Yes.")]])
    run(session.id, "Sure?", fake)
    roles = [m["role"] for m in fake.requests[0]["body"]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]


def test_writing_outside_the_vault_asks_and_no_means_no(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    session = chat.create_session(db)
    fake = FakeModel([[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Okay, I did not save it.")]])
    events = run(session.id, "Save it outside", fake, answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"] == "Change files outside your Vault?"
    assert next(e for e in events if e["type"] == "confirmed")["allow"] is False
    assert not (outside / "x.md").exists()
    assert "said no" in fake.requests[1]["body"]["messages"][-1]["content"]
    assert chat.transcript(db, session.id)[1]["steps"][0]["status"] == "skipped"


def test_yes_lets_it_through(db, vault, env) -> None:
    outside = env["home"] / "Elsewhere"
    outside.mkdir()
    session = chat.create_session(db)
    fake = FakeModel([[("call", "write_file", {"path": str(outside / "x.md"), "content": "x"})], [("text", "Saved.")]])
    run(session.id, "Save it outside", fake, answer=True)
    assert (outside / "x.md").read_text() == "x"


def test_ask_first_mode_asks_for_writes_but_not_reads(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "read_file", {"path": "Notes/plan.md"}), ("call", "write_file", {"path": "n.md", "content": "y"})], [("text", "Done")]])
    events = run(session.id, "Go", fake, answer=True, mode="ask")
    confirms = [e for e in events if e["type"] == "confirm"]
    assert len(confirms) == 1 and confirms[0]["title"].startswith("Save ")


def test_attached_folders_are_inside(db, vault, env) -> None:
    project = env["home"] / "Project"
    project.mkdir()
    (project / "data.csv").write_text("a,b\n1,2\n")
    session = chat.create_session(db)
    session.folders_json = json.dumps([str(project)])
    db.commit()
    fake = FakeModel([[("call", "read_file", {"path": str(project / "data.csv")})], [("text", "Two columns.")]])
    events = run(session.id, "Look", fake)
    assert not any(e["type"] == "confirm" for e in events)
    assert str(project) in fake.requests[0]["body"]["messages"][0]["content"]


def test_the_data_folder_is_never_reachable(db, vault, env) -> None:
    session = chat.create_session(db)
    key_file = env["data"] / ".app_key"
    fake = FakeModel([[("call", "read_file", {"path": str(key_file)})], [("text", "Could not.")]])
    events = run(session.id, "Read the key", fake, answer=True)
    assert not any(e["type"] == "confirm" for e in events)
    step = [e for e in events if e["type"] == "step"][-1]
    assert step["status"] == "failed" and "Project Athena itself" in step["label"]


def test_obsidian_settings_are_not_changed(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "write_file", {"path": ".obsidian/app.json", "content": "{}"})], [("text", "No.")]])
    events = run(session.id, "Change obsidian", fake)
    assert [e["status"] for e in events if e["type"] == "step"] == ["failed"]


def test_trash_moves_into_the_vault_trash(db, vault) -> None:
    session = chat.create_session(db)
    run(session.id, "Delete the plan", FakeModel([[("call", "move_to_trash", {"path": "Notes/plan.md"})], [("text", "Moved.")]]))
    assert not (vault / "Notes" / "plan.md").exists()
    assert (vault / ".trash" / "plan.md").exists()


def test_edits_keep_a_backup(db, vault, env) -> None:
    session = chat.create_session(db)
    run(session.id, "Edit", FakeModel([[("call", "edit_file", {"path": "Notes/plan.md", "find": "Ship", "replace": "Test"})], [("text", "Edited.")]]))
    assert (vault / "Notes" / "plan.md").read_text().startswith("# Plan\nTest")
    backups = list((env["data"] / "backups").rglob("plan.md"))
    assert backups and "Ship the foundation." in backups[0].read_text()


def test_web_tools_are_left_out_when_web_is_off(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Ok")]])
    run(session.id, "Hi", fake, web=False)
    names = [t["function"]["name"] for t in fake.requests[0]["body"]["tools"]]
    assert "web_search" not in names and "read_file" in names
    fake2 = FakeModel([[("text", "Ok")]])
    run(session.id, "Hi again", fake2, web=True)
    assert "web_search" in [t["function"]["name"] for t in fake2.requests[0]["body"]["tools"]]


def test_a_model_without_tools_still_answers(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Plain answer.")]])
    fake.fail_with = (400, '{"error":"model does not support tools"}')
    events = run(session.id, "Hi", fake)
    assert any(e["type"] == "notice" and "cannot use tools" in e["text"] for e in events)
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Plain answer."
    assert "tools" not in fake.requests[1]["body"]


def test_a_repeating_step_is_stopped(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "list_files", {})]])
    events = run(session.id, "Loop", fake)
    assert any(e["type"] == "notice" and "repeating" in e["text"] for e in events)
    assert len(fake.requests) == 3


def test_stop_keeps_what_was_said(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "First part. Second part.")]])
    events = run(session.id, "Talk", fake, stop_on="text")
    assert events[-1]["type"] == "done"
    turn = chat.transcript(db, session.id)[1]
    assert turn.get("stopped") is True and turn["text"]


def test_model_errors_are_saved_and_shown(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "x")]])
    fake.fail_with = (401, "bad key")
    events = run(session.id, "Hi", fake)
    assert events[-1]["type"] == "error" and "refused the API key" in events[-1]["message"]
    assert "refused the API key" in chat.transcript(db, session.id)[1]["error"]


def test_no_model_chosen(db, env) -> None:
    session = chat.create_session(db)
    events = run(session.id, "Hi", FakeModel([[("text", "x")]]))
    assert events == [{"type": "error", "message": "Choose a model first, in Settings, Models.", "kind": "bad-request"}]


def test_an_old_single_cloud_key_moves_into_a_model_server(db, vault) -> None:
    from core.database import Endpoint, get_pref, get_secret
    from src import endpoints

    set_pref(db, "model", {"kind": "cloud", "provider": "anthropic", "label": "Anthropic", "baseUrl": "https://api.anthropic.com", "model": "claude-test"})
    set_secret(db, "model.apiKey", "test-key-abcd1234")
    db.commit()
    endpoints.migrate_single_key(db)
    endpoints.migrate_single_key(db)
    assert db.query(Endpoint).count() == 1
    assert get_pref(db, "model")["endpointId"] and get_secret(db, "model.apiKey") == ""
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hi")]], "anthropic")
    run(session.id, "Hi", fake)
    assert fake.requests[0]["headers"]["x-api-key"] == "test-key-abcd1234"


def test_attachments_are_read_into_the_message(db, vault) -> None:
    (vault / "Attachments").mkdir()
    (vault / "Attachments" / "list.csv").write_text("name,qty\nRye,3\n")
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Rye: 3")]])
    run(session.id, "What is in it?", fake, attachments=[{"path": str(vault / "Attachments" / "list.csv"), "name": "list.csv", "display": "Vault/Attachments/list.csv"}])
    content = fake.requests[0]["body"]["messages"][-1]["content"]
    assert "[Attached file: Vault/Attachments/list.csv]" in content and "Rye" in content


def test_history_is_repaired_after_a_stop_mid_tool(db, vault) -> None:
    session = chat.create_session(db)
    run(session.id, "Hi", FakeModel([[("text", "Hello")]]))
    chat._save(db, session.id, "user", "Read")
    chat._save(db, session.id, "assistant", "", tool_calls=[{"id": "lost", "name": "read_file", "arguments": {"path": "x"}}])
    history = chat._history(db, session.id)
    assert all(not m.get("tool_calls") for m in history)
    assert db.query(ChatMessage).count() == 4


def test_decide_rules(vault) -> None:
    ctx = chattools.ToolContext(vault=vault)
    assert chattools.decide("read_file", {"path": "Notes/plan.md"}, ctx).action == "allow"
    assert chattools.decide("read_file", {"path": "/etc/hosts"}, ctx).action == "ask"
    assert chattools.decide("run_python", {"code": "print(1)"}, ctx).action == "allow"
    assert chattools.decide("nope", {}, ctx).action == "deny"
    ctx.web = False
    assert chattools.decide("web_search", {"query": "x"}, ctx).action == "deny"
    ctx.mode = "ask"
    assert chattools.decide("run_python", {"code": "print(1)"}, ctx).action == "ask"
    assert chattools.decide("list_files", {}, ctx).action == "allow"


def test_a_path_shown_as_vault_slash_means_the_vault_itself(vault) -> None:
    (vault / "Apps" / "Sales").mkdir(parents=True)
    page = vault / "Apps" / "Sales" / "app.html"
    page.write_text("<main>old</main>", encoding="utf-8")
    ctx = chattools.ToolContext(vault=vault)
    assert chattools.resolve(ctx, "Vault/Apps/Sales/app.html") == page.resolve()
    assert chattools.resolve(ctx, "Vault") == vault.resolve()
    result = asyncio.run(chattools.run("edit_file", {"path": "Vault/Apps/Sales/app.html", "find": "old", "replace": "new"}, ctx))
    assert result.ok, result.content
    assert page.read_text(encoding="utf-8") == "<main>new</main>"
    assert not (vault / "Vault").exists()
    # A Vault that really has a folder named Vault keeps it.
    (vault / "Vault").mkdir()
    assert chattools.resolve(ctx, "Vault/notes.md") == (vault / "Vault" / "notes.md").resolve()


def test_run_python_saves_its_files_into_the_vault(db, vault) -> None:
    session = chat.create_session(db)
    code = "import csv\nwith open('out.csv','w',newline='') as f: csv.writer(f).writerows([['a'],[1]])\nprint('made it')"
    events = run(session.id, "Make a csv", FakeModel([[("call", "run_python", {"code": code, "save_to": "Data"})], [("text", "Done.")]]))
    assert (vault / "Data" / "out.csv").read_text().splitlines() == ["a", "1"]
    step = [e for e in events if e["type"] == "step"][-1]
    assert step["status"] == "done" and "saved 1 file" in step["label"]


def test_the_routes(client, vault, monkeypatch) -> None:
    fake = FakeModel([[("text", "Hi from the route.")]])
    real = chat.run_turn

    def with_fake(*args: Any, **kwargs: Any):
        return real(*args, transport=fake.transport, **kwargs)

    monkeypatch.setattr(chat, "run_turn", with_fake)
    session = client.post("/api/chat/sessions", json={}).json()["session"]
    with client.stream("POST", f"/api/chat/sessions/{session['id']}/messages", json={"text": "Hello", "web": False, "mode": "auto"}) as response:
        body = "".join(response.iter_text())
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "start" and events[-1]["type"] == "done"
    listed = client.get("/api/chat/sessions").json()["sessions"]
    assert listed[0]["id"] == session["id"] and listed[0]["title"] == "Hello"
    read = client.get(f"/api/chat/sessions/{session['id']}").json()
    assert [m["role"] for m in read["messages"]] == ["user", "assistant"]
    assert client.get("/api/prefs").json()["chatWeb"] is False
    assert client.patch(f"/api/chat/sessions/{session['id']}", json={"title": " Renamed "}).json()["session"]["title"] == "Renamed"
    assert client.patch(f"/api/chat/sessions/{session['id']}", json={"model": {"oops": 1}}).status_code == 400
    assert client.post("/api/chat/confirm/nothing", json={"allow": True}).status_code == 400
    assert client.delete(f"/api/chat/sessions/{session['id']}").json() == {"ok": True}
    assert client.get(f"/api/chat/sessions/{session['id']}").status_code == 404


def test_upload_and_folders(client, vault, env) -> None:
    session = client.post("/api/chat/sessions", json={}).json()["session"]
    response = client.post("/api/chat/upload", files={"file": ("../evil name?.csv", b"a,b\n1,2\n", "text/csv")})
    attachment = response.json()["attachment"]
    assert attachment["name"] == "evil name_.csv"
    assert Path(attachment["path"]).parent == (vault / "Attachments").resolve() or Path(attachment["path"]).parent == vault / "Attachments"
    again = client.post("/api/chat/upload", files={"file": ("evil name_.csv", b"x", "text/csv")}).json()["attachment"]
    assert again["name"] == "evil name_ 2.csv"
    project = env["home"] / "Project"
    project.mkdir()
    attached = client.post(f"/api/chat/sessions/{session['id']}/folders", json={"path": str(project)}).json()["session"]
    assert attached["folders"] == [str(project.resolve())]
    assert client.post(f"/api/chat/sessions/{session['id']}/folders", json={"path": "/"}).status_code == 400
    assert client.post(f"/api/chat/sessions/{session['id']}/folders", json={"path": "relative"}).status_code == 400
    detached = client.delete(f"/api/chat/sessions/{session['id']}/folders", params={"path": str(project.resolve())}).json()["session"]
    assert detached["folders"] == []
    assert client.post("/api/chat/files/open", json={"path": "/etc/hosts"}).status_code == 400


def test_closing_the_stream_marks_the_answer_stopped(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "One two three four five six.")]])

    async def go() -> None:
        stream = chat.run_turn(session.id, "Talk", transport=fake.transport)
        async for event in stream:
            if event["type"] == "text":
                break
        await stream.aclose()

    asyncio.run(go())
    turn = chat.transcript(db, session.id)[1]
    assert turn.get("stopped") is True and turn["text"]
    assert not chat.is_running(session.id)


def test_the_end_of_a_stopped_answer_tells_the_rail(db, vault) -> None:
    """The last save of a stopped answer can come before it stops running, so
    the end itself is announced; the rail would otherwise keep its Answering dot."""
    from src import live

    session = chat.create_session(db)
    fake = FakeModel([[("text", "One two three four five six.")]])
    live.reset()

    async def go() -> None:
        stream = chat.run_turn(session.id, "Talk", transport=fake.transport)
        async for event in stream:
            if event["type"] == "text":
                break
        await stream.aclose()

    asyncio.run(go())
    last = [json.loads(frame.split("data: ", 1)[1]) for _, frame in live._ring if "event: chats" in frame][-1]
    assert last["id"] == session.id and last["running"] is False
    assert not chat.is_running(session.id)


def test_file_search_matches_words_not_the_whole_phrase(db, vault) -> None:
    (vault / "Projects").mkdir()
    (vault / "Projects" / "Supplier review.md").write_text("Week 41: 4 of 12 deliveries were late.")
    ctx = chattools.ToolContext(vault=vault)
    result = asyncio.run(chattools.run("search_files", {"query": "supplier review late deliveries"}, ctx))
    assert "Supplier review.md" in result.content and "1 match" in result.step
    none = asyncio.run(chattools.run("search_files", {"query": "supplier holidays"}, ctx))
    assert none.content == "Nothing found."


def test_sending_mail_always_asks_and_mail_tools_need_an_account(vault) -> None:
    ctx = chattools.ToolContext(vault=vault)
    names = {t["name"] for t in chattools.definitions(ctx)}
    assert not names & {"mail_search", "mail_read", "mail_draft", "mail_send"}
    ctx.mail = True
    names = {t["name"] for t in chattools.definitions(ctx)}
    assert {"mail_search", "mail_read", "mail_draft", "mail_send"} <= names
    for mode in ("auto", "ask"):
        ctx.mode = mode
        decision = chattools.decide("mail_send", {"to": ["lena@nordvik.example", "omar@nordvik.example"], "cc": "priya@nordvik.example",
                                                  "subject": "Q3 summary", "body": "Hi"}, ctx)
        assert decision.action == "ask"
        assert decision.title == "Send this email to 3 people?"
        assert "lena@nordvik.example, omar@nordvik.example, priya@nordvik.example" in decision.detail and "Q3 summary" in decision.detail
        assert decision.detail.endswith("\n\nHi"), "the person sees what is sent"
    ctx.mode = "auto"
    assert chattools.decide("mail_draft", {"to": ["a@b.example"], "subject": "x", "body": "y"}, ctx).action == "allow"
    assert chattools.decide("mail_search", {"query": "invoice"}, ctx).action == "allow"


def test_retry_answers_the_last_message_again_in_place_of_the_failed_answer(db, vault) -> None:
    session = chat.create_session(db)
    broken = FakeModel([[("text", "x")]])
    broken.fail_with = (500, "the model crashed")
    failed = run(session.id, "Summarize the plan", broken)
    assert any(e["type"] == "error" for e in failed)
    fake = FakeModel([[("text", "Ship the foundation.")]])
    events = run(session.id, "", fake, retry=True)
    start = next(e for e in events if e["type"] == "start")
    assert start["retry"] is True and start["userMessage"]["text"] == "Summarize the plan"
    assert fake.requests[0]["body"]["messages"][-1]["content"] == "Summarize the plan"
    db.expire_all()
    rows = list(db.query(ChatMessage).filter_by(session_id=session.id).order_by(ChatMessage.seq))
    assert [(r.role, r.content) for r in rows] == [("user", "Summarize the plan"), ("assistant", "Ship the foundation.")]
    assert "error" not in json.loads(rows[1].meta_json or "{}"), "the failed answer is gone"


def test_retry_needs_a_message(db, vault) -> None:
    session = chat.create_session(db)
    events = run(session.id, "", FakeModel([[("text", "x")]]), retry=True)
    assert [e["message"] for e in events if e["type"] == "error"] == ["There is no message to answer again."]


def test_the_retry_route_streams_a_new_answer(client, db, vault, monkeypatch) -> None:
    session = chat.create_session(db)
    broken = FakeModel([[("text", "x")]])
    broken.fail_with = (500, "the model crashed")
    run(session.id, "Hello", broken)
    fake = FakeModel([[("text", "Hi again.")]])
    real = chat.run_turn

    def patched(*args, **kwargs):
        return real(*args, **{**kwargs, "transport": fake.transport})

    monkeypatch.setattr(chat, "run_turn", patched)
    answer = client.post(f"/api/chat/sessions/{session.id}/retry", json={})
    assert answer.status_code == 200
    kinds = [json.loads(line[6:])["type"] for line in answer.text.splitlines() if line.startswith("data: ")]
    assert kinds[0] == "start" and "done" in kinds and "error" not in kinds
    loaded = client.get(f"/api/chat/sessions/{session.id}").json()
    texts = [m.get("text") for m in loaded["messages"]]
    assert texts == ["Hello", "Hi again."]


# Naming a chat.


def test_the_model_names_a_chat_after_its_first_message(db, vault, monkeypatch) -> None:
    monkeypatch.setenv("ATHENA_LITE_TITLES", "1")
    scheduled = []
    monkeypatch.setattr(chat, "schedule_title", lambda *a, **k: scheduled.append((a, k)))
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Here are the dates.")], [("text", '<think>short</think>Title: "VM670 release date."')]])
    asked = "can you find the release date of VM670 in the roadmap pdf please, and also VM640"
    events = run(session.id, asked, fake)
    assert next(e for e in events if e["type"] == "start")["title"] == asked[:60], "the first line stands in"
    [(args, kwargs)] = scheduled
    assert args[0] == session.id and args[1] == asked[:60] and args[3] == asked
    live.reset()
    found = asyncio.run(chat.name_chat(*args, **kwargs))
    assert found == "VM670 release date"
    ask = fake.requests[-1]["body"]["messages"]
    assert ask[0]["content"] == chat.TITLE_PROMPT and ask[1]["content"] == asked
    assert any('"title": "VM670 release date"' in frame for _seq, frame in live._ring), "the rail hears it"
    db.expire_all()
    assert chat.get_session(db, session.id).title == "VM670 release date"


def test_a_chat_renamed_by_hand_is_never_renamed_by_the_model(db, vault) -> None:
    session = chat.create_session(db)
    session.title = "My own name"
    db.commit()
    fake = FakeModel([[("text", "Supplier list")]])
    assert asyncio.run(chat.name_chat(session.id, "first line", chat.target_for(db, None), "x", transport=fake.transport)) == ""
    db.expire_all()
    assert chat.get_session(db, session.id).title == "My own name"


def test_a_title_answer_that_is_not_a_title_keeps_the_first_line(db, vault) -> None:
    session = chat.create_session(db)
    run(session.id, "Hello there", FakeModel([[("text", "Hi.")]]))
    for reply in ["", "<think>hmm</think>", "This conversation is about many different things and it would take a lot of words to say."]:
        fake = FakeModel([[("text", reply)]])
        assert asyncio.run(chat.name_chat(session.id, "Hello there", chat.target_for(db, None), "Hello there", transport=fake.transport)) == ""
    failing = FakeModel([[("text", "x")]])
    failing.fail_with = (500, "down")
    assert asyncio.run(chat.name_chat(session.id, "Hello there", chat.target_for(db, None), "Hello there", transport=failing.transport)) == ""
    db.expire_all()
    assert chat.get_session(db, session.id).title == "Hello there"


@pytest.mark.parametrize("raw, want", [("Supplier invoice check", "Supplier invoice check"), ("**Weekly report.**", "Weekly report"),
                                       ("Chat title: 'Harbor Mill callout'", "Harbor Mill callout"), ("“Q3 numbers”\n\nmore", "Q3 numbers")])
def test_titles_are_tidied(raw: str, want: str) -> None:
    assert chat.clean_title(raw) == want


def test_only_a_new_chat_is_named_and_never_an_agents(db, vault, monkeypatch) -> None:
    monkeypatch.setenv("ATHENA_LITE_TITLES", "1")
    called = []
    monkeypatch.setattr(chat, "schedule_title", lambda *a, **k: called.append(a[0]))
    session = chat.create_session(db)
    run(session.id, "First", FakeModel([[("text", "Hi.")]]))
    run(session.id, "Second", FakeModel([[("text", "Hi.")]]))
    assert called == [session.id]
    from core.database import ChatSession

    hidden = ChatSession(id="agentchat", title="New chat", kind="agent")
    db.add(hidden)
    db.commit()
    run("agentchat", "Task", FakeModel([[("text", "Done.")]]))
    assert called == [session.id]


def test_an_answer_cut_off_at_a_length_limit_is_asked_again_goes_on_in_parts_then_says_so(db, vault) -> None:
    class Cut(FakeModel):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(404)
            self.requests.append({"url": str(request.url), "headers": dict(request.headers), "body": json.loads(request.content or b"{}")})
            frames = [{"choices": [{"delta": {"content": "VM670 is released in Oct"}}]},
                      {"choices": [{"delta": {}, "finish_reason": "length"}]}]
            body = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
            return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    session = chat.create_session(db)
    fake = Cut([])
    events = run(session.id, "When is VM670 released?", fake)
    # Each time: asked once more with more room (the page drops the first try), then on in smaller parts, twice.
    assert len(fake.requests) == 6
    assert [e for e in events if e["type"] == "rewind"] == [{"type": "rewind", "text": 24, "reasoning": 0}] * 3
    parts = [e["label"] for e in events if e["type"] == "step" and e.get("tool") == "cutoff"]
    assert parts == ["The answer was more than fits in one step: going on in smaller parts"] * 2
    told = fake.requests[2]["body"]["messages"][-1]
    assert told["role"] == "user" and told["content"].startswith(
        "(From Project Athena, not the person: Your answer was cut off before it was complete: it ran out of room. "
        "Go on in smaller parts, each in its own step:")
    notes = [e["text"] for e in events if e["type"] == "notice"]
    assert len(notes) == 1 and re.fullmatch(
        r"The answer was cut off: local-model ran out of room \(about [\d,]+ tokens where it runs\)\. "
        r"A larger context length for the model where it runs, or fewer pages or files at a time, gives it more\.", notes[0])
    shown = chat.transcript(db, session.id)
    assert shown[1]["notices"] == notes and shown[1]["text"].startswith("VM670 is released in Oct")


def test_files_keep_their_own_line_endings_when_edited_on_any_system(db, vault) -> None:
    (vault / "Notes" / "windows.md").write_bytes(b"# List\r\nmilk\r\neggs\r\n")
    (vault / "Notes" / "plain.md").write_bytes(b"# List\nmilk\neggs\n")
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "edit_file", {"path": "Notes/windows.md", "find": "milk\neggs", "replace": "milk\nbread\neggs"})],
        [("call", "edit_file", {"path": "Notes/plain.md", "find": "milk\neggs", "replace": "milk\nbread\neggs"})],
        [("call", "write_file", {"path": "Notes/new.md", "content": "# New\nline\n"})],
        [("text", "Done.")],
    ])
    run(session.id, "Add bread", fake)
    assert (vault / "Notes" / "windows.md").read_bytes() == b"# List\r\nmilk\r\nbread\r\neggs\r\n", "a Windows file stays Windows"
    assert (vault / "Notes" / "plain.md").read_bytes() == b"# List\nmilk\nbread\neggs\n", "and \\n stays \\n, on Windows too"
    assert (vault / "Notes" / "new.md").read_bytes() == b"# New\nline\n"


def test_python_that_opens_an_input_by_its_vault_path_is_told_the_name(db, vault) -> None:
    (vault / "Data").mkdir()
    (vault / "Data" / "sales.csv").write_text("a\n1\n", encoding="utf-8")
    ctx = chattools.ToolContext(vault=vault)
    result = asyncio.run(chattools.run("run_python", {"code": "open('Data/sales.csv').read()", "input_files": ["Data/sales.csv"]}, ctx))
    assert not result.ok and "in the working folder by name: sales.csv" in result.content
    fixed = asyncio.run(chattools.run("run_python", {"code": "print(open('sales.csv').read().split()[1])", "input_files": ["Data/sales.csv"]}, ctx))
    assert fixed.ok and "1" in fixed.content


def test_a_long_spreadsheet_is_read_in_stretches(db, vault) -> None:
    from src import office

    office.write_xlsx(vault / "Allocation.xlsx", [{"name": "Plan", "rows": [["SKU", "Units"]] + [[f"S{n}", n / 3] for n in range(1, 241)]}])
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "read_file", {"path": "Allocation.xlsx"})],
        [("call", "read_file", {"path": "Allocation.xlsx", "rows": "21-30"})],
        [("text", "Read.")],
    ])
    events = run(session.id, "Forecast the allocation", fake)
    steps = [(s["status"], s["label"]) for s in events if s["type"] == "step" and s["status"] == "done"]
    assert steps == [("done", "Read Allocation.xlsx, 1 sheet"), ("done", "Read rows 21-30 of Allocation.xlsx")]
    first = fake.requests[1]["body"]["messages"][-1]["content"]
    assert "| S1 | 0.3333 |" in first and "| S21 |" not in first and "[Rows 1 to 20 of 240, counted after the header row.]" in first
    second = fake.requests[2]["body"]["messages"][-1]["content"]
    assert "| S21 | 7 |" in second and "| S30 | 10 |" in second and "| S31 |" not in second
    spec = next(t for t in fake.requests[0]["body"]["tools"] if t["function"]["name"] == "read_file")["function"]
    assert set(spec["parameters"]["properties"]) == {"path", "rows", "sheet"}


# How long an answer goes on.


def _notes(vault: Path, count: int) -> None:
    for n in range(1, count + 1):
        (vault / "Notes" / f"step{n}.md").write_text(f"Step {n} of the work.", encoding="utf-8")


def test_an_answer_takes_as_many_steps_as_it_needs(db, vault) -> None:
    _notes(vault, 30)
    session = chat.create_session(db)
    fake = FakeModel([[("call", "read_file", {"path": f"Notes/step{n}.md"})] for n in range(1, 31)] + [[("text", "All 30 read.")]])
    events = run(session.id, "Read every step", fake)
    assert not [e for e in events if e["type"] == "notice"]
    assert len(fake.requests) == 31
    assert "".join(e["text"] for e in events if e["type"] == "text") == "All 30 read."


def test_the_same_step_a_third_time_stops_the_answer(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "read_file", {"path": "Notes/plan.md"})]])
    events = run(session.id, "Read it", fake)
    assert [e["text"] for e in events if e["type"] == "notice"] == ["Stopped: the same step kept repeating."]
    assert len(fake.requests) == 3


def test_five_failed_steps_in_a_row_stop_the_answer(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "read_file", {"path": f"Notes/missing{n}.md"})] for n in range(1, 9)])
    events = run(session.id, "Read the missing notes", fake)
    assert [e["text"] for e in events if e["type"] == "notice"] == ["Stopped: the last 5 steps failed."]
    assert len(fake.requests) == 5


def test_a_failed_step_between_good_ones_does_not_count_toward_five(db, vault) -> None:
    _notes(vault, 6)
    session = chat.create_session(db)
    script = []
    for n in range(1, 7):
        script += [[("call", "read_file", {"path": f"Notes/gone{n}.md"})], [("call", "read_file", {"path": f"Notes/step{n}.md"})]]
    fake = FakeModel([*script, [("text", "Done.")]])
    events = run(session.id, "Try them all", fake)
    assert not [e for e in events if e["type"] == "notice"]


def test_the_same_result_four_times_stops_the_answer(db, vault) -> None:
    session = chat.create_session(db)
    paths = ["Notes/plan.md", "Vault/Notes/plan.md", "./Notes/plan.md", "Notes/../Notes/plan.md", "Notes/./plan.md"]
    fake = FakeModel([[("call", "read_file", {"path": p})] for p in paths])
    events = run(session.id, "Read it again and again", fake)
    assert [e["text"] for e in events if e["type"] == "notice"] == ["Stopped: the same result kept coming back."]
    assert len(fake.requests) == 4


def test_the_same_write_result_is_progress(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "write_file", {"path": f"Notes/out{n}.md", "content": "x"})] for n in range(1, 7)] + [[("text", "Done.")]])
    events = run(session.id, "Write six", fake)
    assert not [e for e in events if e["type"] == "notice"]


def test_an_agent_run_stops_at_its_most_rounds(db, vault, monkeypatch) -> None:
    _notes(vault, 6)
    monkeypatch.setattr(chat, "AGENT_MAX_ROUNDS", 4)
    session = chat.create_session(db)
    session.kind = "agent"
    db.commit()
    fake = FakeModel([[("call", "read_file", {"path": f"Notes/step{n}.md"})] for n in range(1, 7)])
    events = run(session.id, "Read them", fake)
    assert [e["text"] for e in events if e["type"] == "notice"] == ["Stopped after 4 rounds of steps, the most an agent run takes."]
    assert len(fake.requests) == 4


def test_a_long_file_is_written_in_parts(db, vault) -> None:
    (vault / "Notes" / "crlf.md").write_bytes(b"one\r\n")
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "write_file", {"path": "Notes/long.md", "content": "# Part 1\n"})],
        [("call", "write_file", {"path": "Notes/long.md", "content": "# Part 2\n", "append": True})],
        [("call", "write_file", {"path": "Notes/crlf.md", "content": "two\r\n", "append": True})],
        [("text", "Written.")],
    ])
    run(session.id, "Write it in parts", fake)
    assert (vault / "Notes" / "long.md").read_text() == "# Part 1\n# Part 2\n"
    assert (vault / "Notes" / "crlf.md").read_bytes() == b"one\r\ntwo\r\n", "what was written before stays as it was"
    told = fake.requests[2]["body"]["messages"][-1]["content"]
    assert told == f"Updated {Path('Vault') / 'Notes' / 'long.md'}. Added 9 characters; it has 18 now."


def test_a_big_result_goes_as_its_start_and_the_rest_is_read_on_request(db, vault) -> None:
    from core.database import ChatMessage
    from src import chattools as tools

    (vault / "Notes" / "long.md").write_text("".join(f"Line {n} of the report.\n" for n in range(1, 2_001)), encoding="utf-8")
    session = chat.create_session(db)
    fake = FakeModel([[("call", "read_file", {"path": "Notes/long.md"})], [("text", "Read.")]])
    run(session.id, "Read the report", fake)
    shown = fake.requests[1]["body"]["messages"][-1]["content"]
    row = db.query(ChatMessage).filter_by(session_id=session.id, role="tool").one()
    assert len(row.content) > tools.BIG_RESULT, "the whole result is kept with the chat"
    assert len(shown) < tools.BIG_RESULT_HEAD + 300 and "Line 1 of the report." in shown and "Line 2000 " not in shown
    assert shown.endswith(f"The rest is kept: read it with result_read, step {row.id}, from {shown.index(chr(10) + chr(10) + '[This')}.]")
    ctx = tools.ToolContext(vault=vault, session_id=session.id)
    more = asyncio.run(tools.result_read({"step": row.id, "start": len(row.content) - 30, "length": 100}, ctx))
    assert more.content.startswith(f"Characters {len(row.content) - 30:,} to {len(row.content):,} of {len(row.content):,} "
                                   "of the result of read_file: That is the end.")
    assert "Line 2000 of the report." in more.content
    other = tools.ToolContext(vault=vault, session_id="another-chat")
    with pytest.raises(tools.ToolError, match="There is no step result"):
        asyncio.run(tools.result_read({"step": row.id}, other))
