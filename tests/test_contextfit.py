"""Fitting a chat into the model's room: shrinking older turns, summarizing
the oldest, the room each server says, and asking again when it ran out."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.database import ChatSession, set_pref
from src import chat, contextfit, providers
from src.providers import Target

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}
LMSTUDIO = Target("lmstudio", "http://127.0.0.1:1234/v1", "local-model", label="LM Studio")


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def sse(text: str, finish: str = "stop") -> httpx.Response:
    frames = [{"choices": [{"delta": {"content": text}}]}, {"choices": [{"delta": {}, "finish_reason": finish}]}]
    body = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


class Server:
    """An LM Studio that says its context size, writes summaries when asked
    for one, and answers everything else; `chat` can be scripted."""

    def __init__(self, size: int | None = 40_000) -> None:
        self.size = size
        self.gets: list[str] = []
        self.summaries: list[str] = []
        self.chats: list[list[dict[str, Any]]] = []
        self.chat_answers: list[httpx.Response] = []
        self.summary_fails = False
        self.notes: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.gets.append(request.url.path)
            if request.url.path == "/api/v0/models/local-model" and self.size:
                return httpx.Response(200, json={"id": "local-model", "state": "loaded", "loaded_context_length": self.size})
            return httpx.Response(404)
        body = json.loads(request.content)
        messages = body["messages"]
        if messages[0]["content"] == contextfit.WORK_PROMPT:
            self.notes.append(messages[1]["content"])
            return sse(f"NOTES {len(self.notes)}")
        if messages[0]["content"] == contextfit.SUMMARY_PROMPT:
            if self.summary_fails:
                return httpx.Response(500, text="broken")
            self.summaries.append(messages[1]["content"])
            return sse(f"SUMMARY {len(self.summaries)}")
        if not body.get("tools"):
            return sse("A title, or a memory line")  # asked in the background
        self.chats.append(messages)
        return self.chat_answers.pop(0) if self.chat_answers else sse("Done.")

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def run(session_id: str, text: str, server: Server) -> list[dict]:
    async def go() -> list[dict]:
        return [e async for e in chat.run_turn(session_id, text, transport=server.transport)]

    return asyncio.run(go())


def long_chat(db, turns: int = 14) -> ChatSession:
    """A chat with many long turns: a pasted text, and a long answer that wrote a page."""
    session = chat.create_session(db)
    for n in range(1, turns + 1):
        chat._save(db, session.id, "user", f"Turn {n}. " + "pasted text " * 750)
        chat._save(db, session.id, "assistant", "", tool_calls=[{"id": f"c{n}", "name": "app_page_write",
                                                                  "arguments": {"app": "sales", "html": "<div>page</div>" * 2_000}}])
        chat._save(db, session.id, "tool", "Saved the page.", tool_call_id=f"c{n}", name="app_page_write")
        chat._save(db, session.id, "assistant", f"Answer {n}. " + "a long answer " * 700)
    return session


def words(messages: list[dict[str, Any]]) -> str:
    return "\n".join(str(m.get("content") or "") for m in messages[1:])


# Fitting.


def msg(role: str, content: str = "", **more: Any) -> dict[str, Any]:
    return {"role": role, "content": content, **more}


def test_a_chat_that_fits_is_sent_as_it_is() -> None:
    messages = [msg("system", "Be brief."), msg("user", "Hi", _seq=1), msg("assistant", "Hello", _seq=2), msg("user", "Again")]
    fitted = contextfit.fit(messages, [], 10_000)
    assert fitted.messages == [msg("system", "Be brief."), msg("user", "Hi"), msg("assistant", "Hello"), msg("user", "Again")]
    assert not fitted.shrunk and not fitted.summarize


def test_older_turns_shrink_first_and_the_newest_message_goes_whole() -> None:
    page = "<p>row</p>" * 3_000
    messages = [
        msg("system", "Be brief."),
        msg("user", "Make it. " + "pasted " * 2_000, _seq=1),
        msg("assistant", "", tool_calls=[{"id": "c1", "name": "app_page_write", "arguments": {"app": "sales", "html": page}}], _seq=2),
        msg("tool", "Saved. " + "detail " * 500, tool_call_id="c1", name="app_page_write", _seq=3),
        msg("assistant", "Made it.", _seq=4),
        msg("user", "Now this, " + "new " * 3_000),
    ]
    fitted = contextfit.fit(messages, [], 12_000)
    assert fitted.shrunk and not fitted.summarize
    sent = fitted.messages
    assert sent[2]["tool_calls"][0]["arguments"] == {"app": "sales", "html": "(... 30,000 characters left out to make room)"}
    assert "left out to make room. Read them again with the tools" in sent[1]["content"] and len(sent[1]["content"]) < 2_400
    assert len(sent[3]["content"]) < 1_000
    assert sent[-1] == msg("user", "Now this, " + "new " * 3_000), "the newest message is whole"
    assert all("_seq" not in m for m in sent)
    assert contextfit.tokens(sent) <= contextfit.budget(12_000)


def test_earlier_rounds_of_the_turn_shrink_but_the_newest_round_does_not() -> None:
    big = "result " * 4_000
    messages = [
        msg("system", "Be brief."), msg("user", "Do it"),
        msg("assistant", "", tool_calls=[{"id": "a", "name": "read_file", "arguments": {"path": "x"}}]),
        msg("tool", big, tool_call_id="a", name="read_file"),
        msg("assistant", "", tool_calls=[{"id": "b", "name": "read_file", "arguments": {"path": "y"}}]),
        msg("tool", big, tool_call_id="b", name="read_file"),
    ]
    sent = contextfit.fit(messages, [], 12_000).messages
    assert len(sent[3]["content"]) < 2_500 and sent[5]["content"] == big


def test_when_shrinking_is_not_enough_the_oldest_turns_are_summarized() -> None:
    messages = [msg("system", "Be brief.")]
    for n in range(1, 31):
        messages += [msg("user", f"Turn {n}. " + "text " * 400, _seq=2 * n - 1), msg("assistant", f"Answer {n}. " + "words " * 400, _seq=2 * n)]
    messages.append(msg("user", "And now?"))
    fitted = contextfit.fit(messages, [], 20_000)
    assert fitted.summarize, "something to summarize"
    assert fitted.summarize[0]["content"].startswith("Turn 1.")
    kept = fitted.messages[1:-1]
    assert kept[0]["role"] == "user" and kept[0]["content"].startswith(f"Turn {(fitted.keep_from + 1) // 2}.")
    assert fitted.messages[-1] == msg("user", "And now?")
    assert messages[fitted.keep_from]["_seq"] == len(fitted.summarize) + 1


def test_the_summary_is_written_in_parts_that_fit_carrying_it_along() -> None:
    asked: list[list[dict[str, Any]]] = []

    async def ask(prompt: list[dict[str, Any]]) -> str:
        asked.append(prompt)
        return f"S{len(asked)}"

    old = [msg("user", "x" * 30_000), msg("assistant", "y" * 30_000)] * 4
    summary = asyncio.run(contextfit.summarize("S0", old, 16_000, ask))
    assert summary == f"S{len(asked)}" and len(asked) > 1
    assert "Summary so far:\nS0" in asked[0][1]["content"] and "Summary so far:\nS1" in asked[1][1]["content"]
    assert all(contextfit.tokens(p) <= contextfit.budget(16_000) for p in asked)


def test_a_cut_off_answer_is_from_the_room_only_when_it_came_near_the_end() -> None:
    assert contextfit.filled(contextfit.Room(32_000, False), 100, 10), "no size known: take it as the room"
    assert contextfit.filled(contextfit.Room(32_000, True), 18_000, 6_000)
    assert not contextfit.filled(contextfit.Room(200_000, True), 20_000, 90_000), "the most it writes at a time"


# The room each server says.


def size_of(target: Target, routes: dict[str, Any]) -> tuple[int | None, list[str]]:
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        found = routes.get(request.url.path)
        return httpx.Response(200, json=found) if found is not None else httpx.Response(404)

    size = asyncio.run(providers.context_size(target, transport=httpx.MockTransport(handler)))
    return size, asked


def test_each_server_says_its_room_its_own_way() -> None:
    assert size_of(LMSTUDIO, {"/api/v0/models/local-model": {"loaded_context_length": 8192, "max_context_length": 131072}})[0] == 8192
    vllm = Target("openai-compatible", "http://10.0.0.5:8000/v1", "qwen")
    assert size_of(vllm, {"/v1/models": {"data": [{"id": "other", "max_model_len": 4096}, {"id": "qwen", "max_model_len": 65536}]}})[0] == 65536
    llamacpp = Target("openai-compatible", "http://127.0.0.1:8080/v1", "model.gguf")
    assert size_of(llamacpp, {"/props": {"default_generation_settings": {"n_ctx": 16384}}})[0] == 16384
    assert size_of(Target("ollama", "http://127.0.0.1:11434", "qwen3"), {}) == (providers.OLLAMA_NUM_CTX, []), "set with every request"
    assert size_of(Target("anthropic", "https://api.anthropic.com", "claude-x", kind="cloud"), {}) == (200_000, [])
    size, asked = size_of(LMSTUDIO, {"/api/v0/models/local-model": {"state": "not-loaded", "max_context_length": 131072}})
    assert size is None and asked == ["/api/v0/models/local-model", "/v1/models", "/props"], "not loaded yet: nothing certain"


def test_a_server_that_refuses_a_long_request_says_how_much_room_it_has() -> None:
    bodies = {
        "vLLM": '{"message": "This model\'s maximum context length is 32768 tokens. However, you requested 40000 tokens"}',
        "llama.cpp": '{"error": {"code": 400, "message": "the request exceeds the available context size, try increasing it", '
                     '"type": "exceed_context_size_error", "n_prompt_tokens": 9000, "n_ctx": 8192}}',
        "Anthropic": '{"type": "error", "error": {"type": "invalid_request_error", "message": "prompt is too long: 210000 tokens > 200000 maximum"}}',
    }
    limits = {name: providers._error_from(400, body, LMSTUDIO) for name, body in bodies.items()}
    assert {n: (type(e).__name__, e.limit) for n, e in limits.items()} == {
        "vLLM": ("ContextFull", 32768), "llama.cpp": ("ContextFull", 8192), "Anthropic": ("ContextFull", 200000)}
    assert type(providers._error_from(400, "bad request: unknown field", LMSTUDIO)).__name__ == "ModelError"


# In a chat.


def test_a_small_room_is_asked_once_and_the_message_says_how_much_fits_in_one_step(db, vault) -> None:
    server = Server(size=40_000)
    session = chat.create_session(db)
    run(session.id, "Hi", server)
    run(session.id, "Build me a notebook app", server)
    # The server is asked for its room once (kept for five minutes), not for every message.
    assert server.gets == ["/api/v0/models/local-model"] and len(server.chats) == 2
    sent = server.chats[1][-1]["content"]
    assert sent.startswith("Build me a notebook app\n\n(From Project Athena: one step of your answer holds about ")
    assert sent.endswith("Write anything longer in parts, a step each, and do work over many rows of data in run_python, "
                         "and hand work that reads a lot to a helper.)")
    # It goes with the message being answered, not into the instructions or the saved chat.
    assert "one step of your answer" not in server.chats[1][0]["content"]
    assert "one step" not in server.chats[1][1]["content"]
    assert chat.transcript(db, session.id)[2]["text"] == "Build me a notebook app"


def test_a_large_room_gets_no_step_line() -> None:
    assert chat.step_line(contextfit.Room(1_000_000, True), 10_000) == ""
    assert chat.step_line(contextfit.Room(32_768, False), 10_000) == "", "a room the server did not say"
    line = chat.step_line(contextfit.Room(65_536, True), 15_536)
    assert "about 19,000 words here, or about 2,100 lines of code" in line
    # A request too big for the room is made smaller first, so the answer keeps its share (a quarter of the room).
    assert "about 3,000 words here" in chat.step_line(contextfit.Room(32_000, True), 90_000)


def test_a_long_chat_is_summarized_saved_and_the_summary_used_next_time(db, vault) -> None:
    server = Server(size=32_000)
    session = long_chat(db)
    events = run(session.id, "What now?", server)
    assert server.gets == ["/api/v0/models/local-model"]
    assert len(server.summaries) >= 1 and "Turn 1." in server.summaries[0]
    steps = [e for e in events if e["type"] == "step" and e.get("tool") == "summary"]
    assert [(s["label"], s["status"]) for s in steps] == [(chat.SUMMARIZING, "running"), (chat.SUMMARIZED, "done")]
    sent = server.chats[0]
    assert contextfit.SUMMARY_HEAD in sent[0]["content"] and f"SUMMARY {len(server.summaries)}" in sent[0]["content"]
    assert "Turn 1." not in words(sent) and "Turn 14." in words(sent) and sent[-1]["content"].startswith("What now?\n\n(From Project Athena")
    assert contextfit.tokens(sent, chat.chattools.definitions(chat.tool_context(db, session, web=True, mode="auto"))) \
        <= contextfit.budget(40_000)
    db.expire_all()
    saved = db.get(ChatSession, session.id)
    assert saved.summary == f"SUMMARY {len(server.summaries)}" and saved.summary_upto > 1
    assert chat.transcript(db, session.id)[-1]["steps"][0]["label"] == chat.SUMMARIZED, "kept with the answer"

    # The next turn starts after the summary and has room: no new summary.
    run(session.id, "And then?", server)
    assert len(server.chats) == 2 and contextfit.SUMMARY_HEAD in server.chats[1][0]["content"]
    assert "Turn 1." not in words(server.chats[1])
    assert len(server.summaries) == len(set(server.summaries)) and server.gets == ["/api/v0/models/local-model"], "the size is kept a while"


def test_when_the_summary_cannot_be_written_the_old_turns_are_left_out_this_time(db, vault) -> None:
    server = Server(size=32_000)
    server.summary_fails = True
    session = long_chat(db)
    events = run(session.id, "What now?", server)
    step = [e for e in events if e["type"] == "step" and e.get("tool") == "summary"][-1]
    assert (step["label"], step["status"]) == (chat.LEFT_OUT, "failed")
    assert server.chats and "Turn 1." not in words(server.chats[0])
    db.expire_all()
    assert db.get(ChatSession, session.id).summary is None, "tried again next time"


def test_a_server_that_refuses_the_request_as_too_long_is_asked_again_with_less(db, vault) -> None:
    server = Server(size=None)
    server.chat_answers = [httpx.Response(400, json={"error": {"message": "This model's maximum context length is 20000 tokens."}})]
    session = long_chat(db, turns=6)
    events = run(session.id, "What now?", server)
    assert len(server.chats) == 2 and [e["type"] for e in events if e["type"] == "error"] == []
    assert contextfit.tokens(server.chats[1]) < contextfit.tokens(server.chats[0])
    assert asyncio.run(contextfit.room(LMSTUDIO)).size == 20_000, "it remembers what the server said"
    assert chat.transcript(db, session.id)[-1]["text"] == "Done."


def test_a_server_that_refuses_it_twice_says_how_much_room_there_is(db, vault) -> None:
    server = Server(size=None)
    refusal = {"error": {"message": "This model's maximum context length is 4096 tokens."}}
    server.chat_answers = [httpx.Response(400, json=refusal), httpx.Response(400, json=refusal)]
    session = chat.create_session(db)
    events = run(session.id, "Hi", server)
    errors = [e["message"] for e in events if e["type"] == "error"]
    assert errors == ["This chat does not fit in local-model's room (about 4,096 tokens where it runs), even after making room. "
                      "A larger context length for the model where it runs, or fewer pages or files at a time, gives it more."]


def test_an_answer_cut_off_by_the_most_a_model_writes_goes_on_in_parts(db, vault) -> None:
    server = Server(size=200_000)
    server.chat_answers = [sse("x" * 20_000, finish="length"), sse("y" * 20_000, finish="length"), sse("The rest.")]
    session = chat.create_session(db)
    events = run(session.id, "Write a lot", server)
    # Not asked again with more room (the room was far from full): on in smaller parts instead.
    assert len(server.chats) == 3 and not [e for e in events if e["type"] == "rewind"]
    assert not [e for e in events if e["type"] == "notice"]
    note = server.chats[1][-1]["content"]
    assert "it reached the most local-model writes in one answer" in note and server.chats[1][-2]["content"] == "x" * 20_000
    assert "".join(e["text"] for e in events if e["type"] == "text").endswith("The rest.")


def test_after_two_parts_a_cut_off_answer_stops_with_the_notice(db, vault) -> None:
    server = Server(size=200_000)
    server.chat_answers = [sse("x" * 20_000, finish="length")] * 3
    session = chat.create_session(db)
    events = run(session.id, "Write a lot", server)
    assert len(server.chats) == 3
    assert [e["text"] for e in events if e["type"] == "notice"] == [
        "The answer was cut off at the most local-model writes at a time. Asking for it in parts works."]


def test_a_cut_off_step_counts_what_was_written_into_it(db, vault) -> None:
    """A page written into a tool call is most of what the model wrote: the room filled, not the per-answer limit."""
    from tests.fakemodel import openai_body

    server = Server(size=24_000)
    page = "<div>" + "note " * 9_000
    # Cut off at a length limit; the server counts what was written (about a token for every 4 characters of the page).
    cut = (openai_body([("call", "app_page_write", {"app": "notebook", "page": page})])
           .replace(b'"tool_calls"}', b'"length"}').replace(b'"completion_tokens": 5', b'"completion_tokens": 11500'))
    server.chat_answers = [httpx.Response(200, content=cut, headers={"content-type": "text/event-stream"})] * 2 + [sse("Done.")]
    session = chat.create_session(db)
    events = run(session.id, "Build a notebook app", server)
    # The room was full: asked again with more room first, then on in smaller parts, then done.
    assert len(server.chats) == 3 and not [e for e in events if e["type"] == "notice"]
    labels = [e["label"] for e in events if e["type"] == "step" and e.get("tool") == "cutoff"]
    assert labels and labels[0].startswith("The step app_page_write (") and labels[0].endswith(
        " characters so far) was more than fits in one step: going on in smaller parts")
    note = server.chats[-1][-1]["content"]
    assert "The step app_page_write" in note and "it ran out of room" in note and "app_page_edit for each further part" in note


def test_an_answer_that_ran_out_of_room_is_asked_again_with_one_summary_line(db, vault) -> None:
    server = Server(size=32_000)
    server.chat_answers = [sse("x" * 45_000, finish="length")]
    session = long_chat(db)
    events = run(session.id, "What now?", server)
    assert len(server.chats) == 2 and [e["text"] for e in events if e["type"] == "rewind"] == [45_000]
    assert contextfit.tokens(server.chats[1]) <= contextfit.tokens(server.chats[0]), "no more sent the second time"
    answer = chat.transcript(db, session.id)[-1]
    assert answer["text"] == "Done." and answer["notices"] == []
    assert [s["label"] for s in answer["steps"]] == [chat.SUMMARIZED], "one line for both summaries"


def test_digits_count_one_token_each_so_a_sheet_of_numbers_is_not_underestimated() -> None:
    numbers = "| 120.93 | 762.69 | 0.1089 |\n" * 100
    prose = "The allocation follows the run rate. " * 75
    assert contextfit.text_cost("1234567890") == 10
    assert contextfit.text_cost("abcdefghi") == 3
    assert contextfit.tokens([msg("user", numbers)]) >= 1_500 + 4
    assert contextfit.tokens([msg("user", prose)]) == 4 + len(prose) // 3


def rounds(count: int, size: int = 6_000) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n in range(1, count + 1):
        out.append(msg("assistant", f"Step {n}.", tool_calls=[{"id": f"c{n}", "name": "read_file", "arguments": {"path": f"f{n}.md"}}]))
        out.append(msg("tool", f"Result {n}. " + "word " * (size // 5), tool_call_id=f"c{n}", name="read_file"))
    return out


def test_an_answer_with_many_steps_keeps_less_of_its_older_steps() -> None:
    messages = [msg("system", "Be brief."), msg("user", "Do the work"), *rounds(12, 3_000)]
    fitted = contextfit.fit(messages, [], 10_000)
    assert fitted.shrunk and fitted.fold == (0, 0) and not fitted.summarize
    results = [m["content"] for m in fitted.messages if m["role"] == "tool"]
    # The newest three rounds as they are (the last one whole), older ones a little of each.
    assert len(results[0]) < contextfit.STEP_KEEP + 100 and results[-1] == messages[-1]["content"]
    assert len(results[-2]) <= contextfit.ROUND_RESULT_KEEP + 100 and len(results[-2]) > contextfit.STEP_KEEP + 100


def test_when_the_answer_alone_is_too_much_its_oldest_steps_are_folded() -> None:
    messages = [msg("system", "Be brief."), msg("user", "Do the work"), *rounds(40, 6_000)]
    fitted = contextfit.fit(messages, [], 12_000)
    start, end = fitted.fold
    assert start == 2 and messages[end]["role"] == "assistant" and end > start
    kept = [m for m in messages[end:] if m["role"] == "assistant"]
    assert len(kept) >= contextfit.TURN_KEEP_ROUNDS
    assert [m["role"] for m in fitted.messages[:3]] == ["system", "user", "assistant"]
    user = contextfit.with_work(messages[1], "Read f1 to f20.")
    assert user["content"] == f"Do the work\n\n{contextfit.WORK_HEAD}\nRead f1 to f20."
    assert contextfit.work_of(user) == "Read f1 to f20."
    # A newer note replaces the older one.
    assert contextfit.with_work(user, "Read f1 to f25.")["content"] == f"Do the work\n\n{contextfit.WORK_HEAD}\nRead f1 to f25."


def test_a_long_answer_writes_notes_on_its_earlier_steps_and_goes_on(db, vault) -> None:
    from tests.fakemodel import openai_body

    for n in range(1, 26):
        (vault / f"part{n}.md").write_text(f"Part {n}. " + "fact " * 4_000, encoding="utf-8")
    server = Server(size=16_000)
    server.chat_answers = [httpx.Response(200, content=openai_body([("call", "read_file", {"path": f"part{n}.md"})]),
                                          headers={"content-type": "text/event-stream"}) for n in range(1, 26)]
    session = chat.create_session(db)
    events = run(session.id, "Read all the parts", server)
    assert not [e for e in events if e["type"] == "notice"]
    labels = [e["label"] for e in events if e["type"] == "step" and e.get("tool") == "work"]
    assert labels and labels[-1] == chat.FOLDED
    assert server.notes and "Part 1." in server.notes[0]
    last = server.chats[-1]
    assert last[1]["role"] == "user" and contextfit.WORK_HEAD in last[1]["content"] and "NOTES" in last[1]["content"]
    assert "".join(e["text"] for e in events if e["type"] == "text").endswith("Done.")


# Keeping a local model's chat small.


def test_the_estimate_is_corrected_by_what_the_server_counted() -> None:
    target = Target(provider="llamacpp", base_url="http://127.0.0.1:8080/v1", model="qwen")
    assert contextfit.ratio(target) == 1.0
    contextfit.calibrate(target, 10_000, 15_000)
    assert contextfit.ratio(target) == 1.5
    contextfit.calibrate(target, 10_000, 12_000)
    assert contextfit.ratio(target) == 1.35, "the two counts are averaged"
    contextfit.calibrate(target, 10_000, 10, )
    assert contextfit.ratio(target) == 1.35, "a count far off is of something else"
    contextfit.calibrate(target, 500, 5_000)
    assert contextfit.ratio(target) == 1.35, "a small request says little"


def test_a_local_model_is_made_smaller_early_and_down_to_a_lower_mark() -> None:
    assert contextfit.marks(100_000) == (75_000, 75_000)
    assert contextfit.marks(100_000, local=True) == (60_000, 35_000)
    assert contextfit.marks(100_000, local=True, tight=True) == (50_000, 24_500)
    old = []
    for n in range(1, 13):
        old += [msg("user", f"Turn {n}. " + "word " * 300, _seq=2 * n - 1), msg("assistant", "Done. " + "word " * 150, _seq=2 * n)]
    messages = [msg("system", "Be brief."), *old, msg("user", "Next")]
    # About 9,000 tokens: under 60% of 20,000 for a local model, so sent as it is.
    assert not contextfit.fit(messages, [], 20_000, local=True).shrunk
    # Past 60% of 14,000: older turns are summarized until the rest is under 35%.
    fitted = contextfit.fit(messages, [], 14_000, local=True)
    assert fitted.summarize and contextfit.tokens(fitted.messages) <= 4_900
    # The same chat on a cloud model of that size is sent whole (it fits under the answer's share).
    assert not contextfit.fit(messages, [], 14_000).shrunk


def test_the_estimate_scale_counts_when_fitting() -> None:
    messages = [msg("system", "Be brief."), msg("user", "word " * 4_000)]
    assert not contextfit.fit(messages, [], 12_000, local=True).shrunk
    assert contextfit.fit(messages, [], 12_000, local=True, scale=1.6).over, "counted as the server counts it, it is too big"
