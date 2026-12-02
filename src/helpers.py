"""Helpers: a piece of work handed to a fresh, small context.

A model on the person's own computer has a small room, and every step of a
long task stays in it. With `helper`, a chat (or an agent run) hands one
self-contained piece of work to a helper: a hidden chat of kind "helper"
(`ChatSession.parent_id` is the chat that asked), run by the same loop as
every chat (`chat.run_turn`). Compaction, cut-off recovery, the stuck check,
OK cards and Stop all work in it. The chat grows by the task and the helper's
short answer, not by everything the helper read.

What a helper gets (`shaper`): the chat's model and reasoning choice, the
chat's tools and permissions (never wider), the tool areas open in the chat,
memory to look up only, no answer cards in its instructions, and at most
MAX_ROUNDS rounds of steps. Helpers start no helpers, and one answer starts
at most MAX_PER_ANSWER.

In the chat a helper is one step (tool "helper") with its own steps beneath
it: each carries `parent`, the helper step's id, and is saved with the chat's
answer. OK cards from inside the helper pass up as the chat's own; files,
sources and app changes show in the chat's answer.

On a llama.cpp server with more than one slot (`providers.slot_count`), the
chat goes on in slot 0 and helpers work in the last slot, so the chat's
cached start survives the helper. Elsewhere the server reads the chat again
once when it goes on.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from src.chattools import Decision, Outcome, ToolContext, ToolError, _schema, tool

#: Helpers one answer may start; the next is told to do the rest itself.
MAX_PER_ANSWER = 8
#: Rounds of steps a helper takes at most.
MAX_ROUNDS = 40
#: The task as the step names it.
LABEL_LIMIT = 80
PROMPT = Path(__file__).resolve().parent / "prompts" / "helper.md"
DEFAULT_ANSWER = "a short answer, what you found or did."

#: The lines in a chat's instructions, the same words every time.
INSTRUCTIONS = ("For a piece of work that takes many steps or reads a lot (several files, many pages, a long search), use helper. "
                "It works in a fresh context and returns a short answer, so this chat stays small. It cannot see this chat: write "
                "its task so it stands on its own, with the paths and facts it needs. Do quick things (one read, one search) "
                "yourself.")


@tool("helper", "Hand one self-contained piece of work to a helper that works in a fresh context with the same tools and "
      "returns a short answer. Use it for work that takes many steps or reads a lot. It cannot see this chat.",
      _schema({"task": {"type": "string", "description": "What to do, complete and on its own: the helper cannot see this chat. "
                        "Give the paths, names and facts it needs."},
               "files": {"type": "array", "items": {"type": "string"},
                         "description": "Optional. Vault paths or attached files to start from."},
               "answer": {"type": "string", "description": "Optional. What to send back, like 'a table: company, price, free tier'."}},
              ["task"]), "helper")
async def helper(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    # The chat runs helpers itself (`events`), with its stream and its OK cards.
    raise ToolError("A helper is started by the chat itself.")


def decision(args: dict[str, Any], ctx: ToolContext) -> Decision:
    """Helpers start no helpers; Obsidian's own folders are not handed on.
    A file outside the Vault is checked when the helper reads it."""
    from src import chattools

    if not ctx.helpers:
        return Decision("deny", detail="A helper cannot start another helper. Do this part yourself.")
    try:
        paths = [chattools.resolve(ctx, raw) for raw in _files(args)]
    except ToolError as exc:
        return Decision("deny", detail=exc.message)
    if any(chattools._protected(ctx, p) for p in paths):
        return Decision("deny", detail="Obsidian's own settings and trash are not handed to a helper.")
    return Decision("allow")


def _files(args: dict[str, Any]) -> list[str]:
    raw = args.get("files")
    if isinstance(raw, str):
        raw = [raw]
    return [str(item).strip() for item in raw or [] if str(item or "").strip()][:50]


def label_of(task: str) -> str:
    first = " ".join((task or "").split())
    if len(first) > LABEL_LIMIT:
        first = first[:LABEL_LIMIT].rsplit(" ", 1)[0].rstrip(" ,;:.") + "..."
    return f"Helper: {first}"


def brief(args: dict[str, Any]) -> str:
    """The helper's message: its task and the files to start from."""
    task = str(args.get("task") or "").strip()
    files = _files(args)
    return task + (f"\n\nFiles to start from: {'; '.join(files)}" if files else "")


def prompt(args: dict[str, Any]) -> str:
    shape = " ".join(str(args.get("answer") or "").split())[:500]
    answer = f"in this shape: {shape}." if shape else DEFAULT_ANSWER
    return PROMPT.read_text(encoding="utf-8").format(answer=answer).strip()


def shaper(parent: ToolContext, slot: int | None):
    """The helper's tool context, taken from the chat's: never wider."""

    def shape(ctx: ToolContext) -> None:
        ctx.vault = parent.vault
        ctx.folders = list(parent.folders)
        ctx.read_only = list(parent.read_only)
        ctx.guard = parent.guard
        ctx.mode = parent.mode
        ctx.web = parent.web
        ctx.download = parent.download
        ctx.mail, ctx.calendar = parent.mail, parent.calendar
        ctx.extra = dict(parent.extra)
        ctx.skills, ctx.skills_off = list(parent.skills), parent.skills_off
        ctx.allowed = parent.allowed
        ctx.unattended = parent.unattended
        ctx.vision = ctx.vision and parent.vision
        # Memory to look things up in, nothing written and nothing recalled on its own.
        ctx.memory = "off" if parent.memory == "off" else "search"
        ctx.memory_agent = parent.memory_agent if parent.memory == "agent" else ""
        ctx.memory_agent_id = parent.memory_agent_id
        ctx.memory_allowed = False
        ctx.memory_learns = False
        ctx.helpers = False
        ctx.slot = slot

    return shape


def _start(parent_id: str, ctx: ToolContext, title: str) -> tuple[str, dict[str, Any] | None]:
    """The helper's hidden chat, on the chat's model, with the chat's open tool areas."""
    from core import database as dbm
    from core.database import ChatSession, new_id
    from src import chat

    with dbm.SessionLocal() as db:
        parent = db.get(ChatSession, parent_id)
        chosen = (chat._loads(parent.model_json, None) if parent is not None else None) or chat.default_model(db)
        session = ChatSession(id=new_id(), title=title[:200], kind="helper", parent_id=parent_id,
                              model_json=json.dumps(chosen, ensure_ascii=False) if chosen else None,
                              folders_json=json.dumps([str(p) for p in ctx.folders], ensure_ascii=False),
                              open_areas_json=json.dumps(sorted(ctx.areas)) if ctx.areas is not None else None)
        db.add(session)
        db.commit()
        return session.id, chosen


async def _slots(chosen: dict[str, Any] | None, transport: Any) -> int:
    from core import database as dbm
    from core.exceptions import AthenaError
    from src import chat, providers

    try:
        with dbm.SessionLocal() as db:
            target = chat.target_for(db, chosen)
            guard = chat.guard_for(db, endpoint=True)
        return await providers.slot_count(target, guard=guard, transport=transport)
    except AthenaError:
        return 1


def _answer(session_id: str) -> str:
    from core import database as dbm
    from src import chat

    with dbm.SessionLocal() as db:
        turns = chat.transcript(db, session_id)
    answers = [t for t in turns if t.get("role") == "assistant"]
    return (answers[-1].get("text") or "").strip() if answers else ""


def result_text(*, ok: bool, steps: int, answer: str, files: list[dict[str, Any]], reason: str = "") -> str:
    """What the chat's model reads back."""
    made = sorted({str(f.get("display") or f.get("path") or "") for f in files} - {""})
    tail = f"\nFiles it made: {', '.join(made)}" if made else ""
    word = "step" if steps == 1 else "steps"
    if ok:
        return f"Helper finished ({steps} {word}).\n{answer or '(It wrote no answer.)'}{tail}"
    return f"Helper stopped: {reason}\nWhat it had so far:\n{answer or '(nothing yet)'}{tail}"


async def events(call: dict[str, Any], ctx: ToolContext, meta: dict[str, Any], step_id: str, out: dict[str, Any], *,
                 transport: Any = None, timeout: float | None = None) -> AsyncIterator[dict[str, Any]]:
    """Run one helper call for the chat: its steps and OK cards as the chat's
    events, its Outcome in `out["result"]`."""
    from src import chat

    args = call.get("arguments") or {}
    task = str(args.get("task") or "").strip()
    label = label_of(task)
    if not task:
        step = {"id": step_id, "label": "Helper not started: no task", "status": "failed", "tool": "helper"}
        meta["steps"].append(step)
        yield {"type": "step", **step}
        out["result"] = Outcome("Say what the helper should do in task.", step["label"], ok=False)
        return
    if ctx.helpers_used >= MAX_PER_ANSWER:
        step = {"id": step_id, "label": f"Helper not started: {MAX_PER_ANSWER} in one answer is the most", "status": "failed",
                "tool": "helper"}
        meta["steps"].append(step)
        yield {"type": "step", **step}
        out["result"] = Outcome(f"This answer has started {MAX_PER_ANSWER} helpers, the most it may. Do the rest yourself.",
                                step["label"], ok=False)
        return
    ctx.helpers_used += 1

    head = {"id": step_id, "label": label, "status": "running", "tool": "helper"}
    # Placed now, so its steps come after it in a saved chat.
    meta["steps"].append(head)
    yield {"type": "step", **head}

    child, chosen = _start(ctx.session_id, ctx, label)
    slots = await _slots(chosen, transport)
    slot = slots - 1 if slots > 1 else None
    if slot is not None:
        # From here the chat keeps to slot 0, and the helper to its own.
        ctx.slot = 0

    seen: dict[str, dict[str, Any]] = {}
    made: list[dict[str, Any]] = []
    error = ""
    stops: list[str] = []
    chat.add_child(ctx.session_id, child)
    try:
        stream = chat.run_turn(child, brief(args), web=ctx.web, mode=ctx.mode, transport=transport, system_extra=prompt(args),
                               shape=shaper(ctx, slot), confirm_timeout=timeout)
        async with contextlib.aclosing(stream) as inner:
            async for event in inner:
                kind = event.get("type")
                if kind == "step":
                    step = {k: event[k] for k in ("id", "label", "status", "tool") if k in event}
                    step["parent"] = step_id
                    yield {"type": "step", **step}
                    if step["status"] != "running":
                        if step["id"] in seen:
                            seen[step["id"]].update(step)
                        else:
                            seen[step["id"]] = step
                            meta["steps"].append(step)
                elif kind in ("confirm", "confirmed"):
                    yield event
                elif kind == "files":
                    made += event["files"]
                    meta["files"] += event["files"]
                    yield event
                elif kind == "sources":
                    fresh = [s for s in event["sources"] if s not in meta["sources"]]
                    meta["sources"] += fresh
                    if fresh:
                        yield {"type": "sources", "sources": fresh}
                elif kind == "app":
                    item = event["app"]
                    others = [a for a in meta.get("apps") or [] if not (a["app"] == item["app"] and a.get("key") == item.get("key"))]
                    meta["apps"] = [*others, item]
                    yield event
                elif kind == "notice":
                    if str(event.get("text") or "").startswith("Stopped"):
                        stops.append(str(event["text"]))
                elif kind == "error":
                    error = str(event.get("message") or "it failed")
    finally:
        chat.drop_child(ctx.session_id, child)

    steps = sum(1 for s in seen.values() if s.get("tool") not in ("summary", "work", "cutoff"))
    answer = _answer(child)
    if chat.stop_asked(ctx.session_id):
        reason = "the person stopped it."
    elif error:
        reason = f"{error.rstrip('.')}."
    elif stops:
        reason = stops[-1].removeprefix("Stopped:").strip().rstrip(".") + "."
        reason = reason[:1].lower() + reason[1:]
    else:
        reason = ""
    ok = not reason
    head.update(status="done" if ok else "failed", count=steps)
    yield {"type": "step", **head}
    text = result_text(ok=ok, steps=steps, answer=answer, files=made, reason=reason)
    out["result"] = Outcome(text, label, ok=ok)
