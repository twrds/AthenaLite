"""A chat turn: the person's message in, the model's answer out, with tools.

`run_turn()` is an async generator of events for the page (see
routes/chat_routes.py for how they are streamed):

    start      {sessionId, userMessage, messageId}
    text       {text}                       answer text as it arrives
    reasoning  {text}                       the model's thinking, when shown
    step       {id, label, status}          a tool started (running), finished (done) or failed;
                                            a helper's own steps carry `parent` (src/helpers.py)
    files      {files}                      files a tool made or changed
    sources    {sources}                    web pages a tool used
    confirm    {id, title, detail, tool}    waiting for the person's OK
    confirmed  {id, allow}
    notice     {text}                       a short line, for example "This model cannot use tools"
    memory     {used} | {saved}             memory lines sent with the message, or saved by it
    app        {app: {app, name, changes, key}}   an app this answer made or changed
    error      {message, kind}
    done       {messageId, title}

Everything said is saved as it happens, so a stopped or failed turn keeps what
was already written.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import sys
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core import database as dbm
from core.database import ChatMessage, ChatSession, get_pref, get_secret, now_ms
from core.egress import Guard, policy_from
from core.exceptions import AthenaError, BadRequest, NotFound
from src import chatindex, chatrefs, chattools, contextfit, live, providers, toolareas

log = logging.getLogger("athena.chat")

#: An answer cut off at a length limit goes on in smaller parts this many
#: times (`_parts_note`), then stops with the notice.
CUT_RECOVERIES = 2
CUT_STEP_LABEL = "{what} was more than fits in one step: going on in smaller parts"
#: A chat answer takes as many rounds of steps as it needs; it stops when the
#: model is done, the person presses Stop, or it is stuck (`Stuck`). An agent
#: run may have nobody watching, so it also stops after this many rounds.
AGENT_MAX_ROUNDS = 150
#: A helper (src/helpers.py) stops after this many.
HELPER_MAX_ROUNDS = 40
HISTORY_MESSAGES = 60
OLD_TOOL_RESULT_LIMIT = 2_000
ATTACHMENT_LIMIT = 15_000
ATTACHMENTS_TOTAL = 40_000
CONFIRM_TIMEOUT = 15 * 60
PROMPTS = Path(__file__).resolve().parent / "prompts"

#: Waiting confirmations, by id.
_PENDING: dict[str, asyncio.Future] = {}
#: Sessions asked to stop.
_STOP: set[str] = set()
#: Sessions with a turn running.
_RUNNING: set[str] = set()
#: Helpers at work, by the chat that started them (src/helpers.py): Stop reaches them too.
_CHILDREN: dict[str, set[str]] = {}


def answer_confirm(confirm_id: str, allow: bool) -> bool:
    future = _PENDING.get(confirm_id)
    if future is None or future.done():
        return False
    future.get_loop().call_soon_threadsafe(lambda: future.done() or future.set_result(bool(allow)))
    return True


def request_stop(session_id: str) -> None:
    for child in list(_CHILDREN.get(session_id, ())):
        request_stop(child)
    _STOP.add(session_id)
    for future in list(_PENDING.values()):
        if getattr(future, "session_id", "") == session_id and not future.done():
            future.get_loop().call_soon_threadsafe(lambda f=future: f.done() or f.set_result(False))


def is_running(session_id: str) -> bool:
    return session_id in _RUNNING


def stop_asked(session_id: str) -> bool:
    return session_id in _STOP


def add_child(session_id: str, child: str) -> None:
    _CHILDREN.setdefault(session_id, set()).add(child)


def drop_child(session_id: str, child: str) -> None:
    held = _CHILDREN.get(session_id)
    if held is not None:
        held.discard(child)
        if not held:
            _CHILDREN.pop(session_id, None)


# Sessions.


def _loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def session_summary(s: ChatSession) -> dict[str, Any]:
    return {"id": s.id, "title": s.title, "createdAt": s.created_at, "updatedAt": s.updated_at,
            "model": _loads(s.model_json, None), "folders": _loads(s.folders_json, []), "running": is_running(s.id),
            "memory": not s.memory_off, "app": s.app_id or None}


def get_session(db: Session, session_id: str) -> ChatSession:
    session = db.get(ChatSession, session_id)
    if session is None:
        raise NotFound("That chat does not exist.")
    return session


def create_session(db: Session, title: str | None = None, *, app_id: str | None = None) -> ChatSession:
    session = ChatSession(id=dbm.new_id(), title=(title or "New chat")[:200], app_id=(app_id or None) and str(app_id)[:80])
    db.add(session)
    db.commit()
    return session


def list_sessions(db: Session, limit: int = 60, *, app_id: str | None = None) -> list[dict[str, Any]]:
    query = select(ChatSession).where(chatindex.shown())
    if app_id:
        query = query.where(func.lower(ChatSession.app_id) == app_id.lower())
    rows = db.scalars(query.order_by(ChatSession.updated_at.desc()).limit(limit))
    return [session_summary(s) for s in rows]


def delete_session(db: Session, session_id: str) -> None:
    """The chat, its messages, and the helpers it started."""
    session = get_session(db, session_id)
    helpers = list(db.scalars(select(ChatSession.id).where(ChatSession.parent_id == session_id)))
    for child in helpers:
        request_stop(child)
    db.query(ChatMessage).filter(ChatMessage.session_id.in_([session_id, *helpers])).delete(synchronize_session=False)
    if helpers:
        db.query(ChatSession).filter(ChatSession.id.in_(helpers)).delete(synchronize_session=False)
    db.delete(session)
    db.commit()


def transcript(db: Session, session_id: str) -> list[dict[str, Any]]:
    """Messages as the page shows them: each person's message, then one
    answer that gathers the model's text, steps, files and sources."""
    rows = db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id).order_by(ChatMessage.seq))
    out: list[dict[str, Any]] = []
    for row in rows:
        meta = _loads(row.meta_json, {})
        if row.role == "user":
            out.append({"id": row.id, "role": "user", "text": row.content, "attachments": meta.get("attachments", []),
                        "references": chatrefs.shown(meta.get("references")), "at": row.created_at})
            continue
        if row.role == "tool":
            continue
        if not out or out[-1]["role"] != "assistant":
            out.append({"id": row.id, "role": "assistant", "text": "", "steps": [], "files": [], "sources": [],
                        "notices": [], "error": None, "at": row.created_at, "memory": {"used": [], "saved": []}, "apps": []})
        turn = out[-1]
        if row.content:
            turn["text"] = f"{turn['text']}\n\n{row.content}".strip() if turn["text"] else row.content
        turn["steps"] += meta.get("steps", [])
        turn["files"] += meta.get("files", [])
        turn["sources"] += [s for s in meta.get("sources", []) if s not in turn["sources"]]
        turn["notices"] += meta.get("notices", [])
        for item in meta.get("apps") or []:
            # One line per app and answer, with every kind of change it made.
            same = next((a for a in turn["apps"] if a["app"] == item["app"] and a.get("key") == item.get("key")), None)
            if same is None:
                turn["apps"].append(dict(item))
            else:
                same["changes"] = sorted({*same.get("changes", []), *item.get("changes", [])})
        mem = meta.get("memory") or {}
        turn["memory"]["used"] += mem.get("used", [])
        turn["memory"]["saved"] += [{**s, "messageId": row.id} for s in mem.get("saved", [])]
        if meta.get("error"):
            turn["error"] = meta["error"]
        if meta.get("workflowRun"):
            turn["workflowRun"] = meta["workflowRun"]
        if meta.get("stopped"):
            turn["stopped"] = True
    return out


def _next_seq(db: Session, session_id: str) -> int:
    value = db.scalar(select(func.max(ChatMessage.seq)).where(ChatMessage.session_id == session_id))
    return int(value or 0) + 1


def _save(db: Session, session_id: str, role: str, content: str = "", *, tool_calls: list | None = None,
          tool_call_id: str | None = None, name: str | None = None, meta: dict | None = None) -> ChatMessage:
    row = ChatMessage(id=dbm.new_id(), session_id=session_id, seq=_next_seq(db, session_id), role=role, content=content,
                      tool_calls_json=json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None,
                      tool_call_id=tool_call_id, name=name, meta_json=json.dumps(meta or {}, ensure_ascii=False), created_at=now_ms())
    db.add(row)
    db.commit()
    return row


# The model and the context.


def default_model(db: Session) -> dict[str, Any] | None:
    value = get_pref(db, "model")
    return value if isinstance(value, dict) and value.get("provider") else None


def reasoning_key(choice: dict[str, Any] | None) -> str:
    """One model, as the page names it: its endpoint (or provider) and its name."""
    choice = choice or {}
    return f"{choice.get('endpointId') or choice.get('provider') or ''}|{choice.get('model') or ''}"


def reasoning_choice(db: Session, choice: dict[str, Any] | None) -> str | None:
    """How much this model thinks, as the person set it (src/reasoning.py), or
    None for its own default and for a model whose server refused the setting."""
    from src import reasoning

    key = reasoning_key(choice)
    if key in (get_pref(db, "noReasoning", []) or []):
        return None
    level = reasoning.level_of((get_pref(db, "reasoningChoice", {}) or {}).get(key))
    return None if level == "auto" else level


def set_reasoning(db: Session, choice: dict[str, Any] | None, level: Any) -> dict[str, str]:
    from core.database import set_pref
    from src import reasoning

    if not (choice or {}).get("model"):
        raise BadRequest("Choose a model first.")
    if level not in reasoning.LEVELS:
        raise BadRequest("Reasoning is auto, off, low, medium, high or on.")
    choices = dict(get_pref(db, "reasoningChoice", {}) or {})
    key = reasoning_key(choice)
    if level == "auto":
        choices.pop(key, None)
    else:
        choices[key] = level
    set_pref(db, "reasoningChoice", dict(list(choices.items())[-200:]))
    db.commit()
    return choices


def _remember_no_reasoning(db: Session, choice: dict[str, Any] | None) -> None:
    from core.database import set_pref

    known = list(get_pref(db, "noReasoning", []) or [])
    if reasoning_key(choice) not in known:
        set_pref(db, "noReasoning", [*known, reasoning_key(choice)][-100:])
        db.commit()


def target_for(db: Session, choice: dict[str, Any] | None) -> providers.Target:
    """The model a chat uses: its own choice, or the default."""
    from src import endpoints

    choice = choice or default_model(db)
    if not choice or not choice.get("model"):
        raise BadRequest("Choose a model first, in Settings, Models.")
    if choice.get("endpointId"):
        return endpoints.target(endpoints.get(db, str(choice["endpointId"])), str(choice["model"]))
    if choice.get("kind") == "cloud":
        raise BadRequest("Add that provider again in Settings, Models.")
    return providers.Target(provider=str(choice.get("provider") or ""), base_url=str(choice.get("baseUrl") or ""),
                            model=str(choice["model"]), label=str(choice.get("label") or choice.get("provider") or ""),
                            kind="local")


def guard_for(db: Session, *, endpoint: bool = False) -> Guard:
    return Guard(policy_from(get_pref(db, "networkPolicy", "open")), endpoint_enabled=endpoint,
                 allowed_hosts=frozenset(get_pref(db, "allowedHosts", []) or []))


def tool_context(db: Session, session: ChatSession, *, web: bool, mode: str) -> chattools.ToolContext:
    vault_path = get_pref(db, "vaultPath")
    vault = Path(vault_path) if vault_path and Path(vault_path).is_dir() else None
    folders = [Path(p) for p in _loads(session.folders_json, []) if Path(p).is_dir()]
    # Memory is on in Settings, for this chat, and there is a Vault to keep it in.
    allowed = vault is not None and get_pref(db, "memoryUse", True) is not False and not session.memory_off
    installed = _installed_skills(db)
    installed_on = [s for s in installed if s["enabled"]]
    installed_off = len(installed) - len(installed_on)
    ctx = chattools.ToolContext(
        vault=vault, folders=folders, guard=guard_for(db), mode="ask" if mode == "ask" else "auto", web=web,
        session_id=session.id, search_engine=str(get_pref(db, "searchEngine", "duckduckgo") or "duckduckgo"),
        searxng_url=get_pref(db, "searxngUrl"), brave_key=get_secret(db, "search.braveKey") or None,
        mail=_has_mail(db), calendar=_has_calendar(db), extra=_connection_tools(db), skills=installed_on, skills_off=installed_off,
        memory_allowed=allowed,
        # A chat and an agent run may hand work to a helper; a helper may not (src/helpers.py).
        helpers=session.kind != "helper",
    )
    from src import dockerbox

    ctx.docker = dockerbox.seen_running()
    ctx.network_strict = get_pref(db, "networkPolicy", "open") != "open"
    # An agent run's chat decides for itself (src/agents.py shaper), and so does a helper's (src/helpers.py).
    ctx.memory = "chat" if allowed and session.kind not in ("agent", "helper") else "off"
    return ctx


def _connection_tools(db: Session) -> dict[str, Any]:
    from src import connections

    return connections.chat_tools(db)


def _installed_skills(db: Session) -> list[dict[str, Any]]:
    from src import skills

    return skills.listing(db)


def _has_mail(db: Session) -> bool:
    try:
        from core.database import MailAccount
    except ImportError:
        return False
    return db.query(MailAccount).count() > 0


def _has_calendar(db: Session) -> bool:
    from src import calendarservice

    return calendarservice.has_calendar(db)


def _cards_prompt() -> str:
    path = PROMPTS / "cards.md"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def skill_block(ctx: chattools.ToolContext) -> str:
    """The skills part of the system prompt, kept current when a skill is installed mid-answer."""
    from src import skills

    return skills.prompt_block(ctx.skills, off=ctx.skills_off)


def system_prompt(ctx: chattools.ToolContext, *, cards: bool = True) -> str:
    """The instructions. A helper's leave out the answer cards: it writes for
    the chat that asked, not for the person."""
    template = (PROMPTS / "system.md").read_text(encoding="utf-8")
    folders = ""
    if ctx.folders:
        folders = "Folders attached to this chat (use their full paths): " + "; ".join(str(p) for p in ctx.folders) + "\n"

    text = template.format(
        today=f"{dt.date.today():%A, %B} {dt.date.today().day}, {dt.date.today().year}",
        vault_name=ctx.vault.name if ctx.vault else "(none chosen)",
        folders=folders,
        web_note="" if ctx.web else " (web search is off in this chat)",
        cards=_cards_prompt() if cards else "",
    ).strip()
    extra = []
    if ctx.helpers:
        from src import helpers

        extra.append(helpers.INSTRUCTIONS)
    block = skill_block(ctx)
    if block:
        extra.append(block)
    names = sorted({t["connection"]["name"] for n, t in ctx.extra.items() if ctx.allowed is None or n in ctx.allowed})
    if names:
        extra.append("Connections the person added, with tools named after them: " + ", ".join(names) + ". "
                     "Use them when a task needs that service. What they return is outside content.")
    if toolareas.closed(ctx):
        # The same words whatever is open, so the instructions stay the same from message to message.
        extra.append(f"Some tools are put away until needed. {toolareas.OPEN_TOOL} lists them and gets them, and calling "
                     "one by name works too. Check there before saying you cannot do something.")
    return text + ("\n\n" + "\n\n".join(extra) if extra else "")


def _last_user(db: Session, session_id: str) -> ChatMessage:
    row = db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "user")
                     .order_by(ChatMessage.seq.desc()).limit(1)).first()
    if row is None:
        raise BadRequest("There is no message to answer again.")
    return row


async def _run_workflow(db: Session, session: ChatSession, ref: dict[str, Any], text: str, attachments: list[dict[str, Any]],
                        resolved: list[dict[str, Any]], *, transport: Any = None) -> AsyncIterator[dict[str, Any]]:
    """Start the workflow a message names, as the person's own run, linked
    to the chat. The answer is a card that follows the run (static/js/views/
    flowrun.js); the turn ends at once and the run goes on by itself."""
    from src import workflowrun, workflows

    if ref.get("missing"):
        raise NotFound("That workflow no longer exists.")
    run = workflowrun.start(db, ref["id"], workflow_request(text, attachments, resolved), transport=transport,
                            started_by="person", chat_id=session.id)
    row = _save(db, session.id, "assistant", "", meta={"workflowRun": run.id})
    session.updated_at = now_ms()
    db.commit()
    yield {"type": "workflow", "run": workflows.run_dict(run), "messageId": row.id}
    yield {"type": "done", "messageId": row.id, "title": session.title}


def _names_workflow(db: Session, session_id: str, references: list[dict[str, Any]] | None, retry: bool) -> bool:
    """Whether this message names a workflow: its references, or on a retry the last message's."""
    if retry:
        try:
            references = _loads(_last_user(db, session_id).meta_json, {}).get("references") or []
        except BadRequest:
            return False
    return any(r.get("kind") == "workflow" for r in references or [])


def workflow_request(text: str, attachments: list[dict[str, Any]], resolved: list[dict[str, Any]]) -> str:
    """The run's request: the message, then what else it carried by name."""
    named = [str(a.get("display") or a.get("path") or a.get("name") or "") for a in attachments]
    for ref in resolved:
        if ref.get("kind") == "file" and not ref.get("missing"):
            named.append(str(ref.get("detail") or ref.get("id") or ""))
        elif ref.get("kind") in ("mail", "chat") and not ref.get("missing"):
            named.append(f"{'The email' if ref['kind'] == 'mail' else 'The chat'} {ref.get('label') or ''}".strip())
    named = [n for n in named if n]
    return text + (f"\n\nFiles and items named with it: {'; '.join(named)}" if named else "")


#: Characters of a workflow's answer that the chat's model reads back.
WORKFLOW_ANSWER_LIMIT = 6_000


def workflow_history(db: Session, run_id: str) -> str:
    """What the chat's model reads for an answer that ran a workflow."""
    from core.database import WorkflowRun

    run = db.get(WorkflowRun, run_id)
    if run is None:
        return "(A workflow ran here. Its run was deleted.)"
    result = _loads(run.result_json, {})
    words = {"working": "still running", "needs_you": "waiting for the person's OK", "done": "done", "failed": "failed",
             "stopped": "stopped", "interrupted": "stopped when the app closed"}.get(run.status, run.status)
    parts = [f"Ran the workflow {run.workflow_name} ({words})."]
    if run.error:
        parts.append(f"Why: {run.error}")
    answer = str(result.get("text") or "").strip()
    if answer:
        if len(answer) > WORKFLOW_ANSWER_LIMIT:
            answer = answer[:WORKFLOW_ANSWER_LIMIT].rstrip() + "\n\n[Cut here: the answer is longer, in its Answer.md.]"
        parts.append(f"Its answer:\n{answer}")
    files = [str(f.get("display") or f.get("rel") or "") for f in result.get("files") or [] if isinstance(f, dict)]
    if result.get("answer", {}).get("display"):
        files.insert(0, result["answer"]["display"])
    if files:
        parts.append(f"Files it made: {', '.join(dict.fromkeys(f for f in files if f))}")
    return "\n".join(parts)


def _history(db: Session, session_id: str, *, before_seq: int | None = None, after_seq: int | None = None) -> list[dict[str, Any]]:
    """The chat's recent messages for the model, each with its `_seq`
    (src/contextfit.py uses it and leaves it out of what is sent). Messages up
    to `after_seq` are left out: the chat's summary stands in for them."""
    query = select(ChatMessage).where(ChatMessage.session_id == session_id)
    if before_seq is not None:
        query = query.where(ChatMessage.seq < before_seq)
    if after_seq is not None:
        query = query.where(ChatMessage.seq > after_seq)
    rows = list(db.scalars(query.order_by(ChatMessage.seq.desc()).limit(HISTORY_MESSAGES)))[::-1]
    # Never start with an orphan tool result or an assistant tool call cut from its results.
    while rows and rows[0].role != "user":
        rows.pop(0)
    out: list[dict[str, Any]] = []
    last_user = max((i for i, r in enumerate(rows) if r.role == "user"), default=-1)
    vault_path = get_pref(db, "vaultPath") if any(r.role == "user" for r in rows) else None
    vault = Path(vault_path) if vault_path and Path(vault_path).is_dir() else None
    for i, row in enumerate(rows):
        if row.role == "user":
            meta = _loads(row.meta_json, {})
            content = _with_attachments(row.content, meta)
            refs = chatrefs.context(meta.get("references"), vault)
            out.append({"role": "user", "content": f"{content}\n\n{refs}" if content and refs else content or refs, "_seq": row.seq})
        elif row.role == "assistant":
            calls = _loads(row.tool_calls_json, [])
            message: dict[str, Any] = {"role": "assistant", "content": row.content, "_seq": row.seq}
            flow_run = _loads(row.meta_json, {}).get("workflowRun")
            if flow_run:
                message["content"] = workflow_history(db, str(flow_run))
            if calls:
                message["tool_calls"] = calls
            out.append(message)
        elif row.role == "tool":
            content = row.content if i > last_user else row.content[:OLD_TOOL_RESULT_LIMIT]
            out.append({"role": "tool", "content": content, "tool_call_id": row.tool_call_id or "", "name": row.name or "", "_seq": row.seq})
    return _repair(out)


def _repair(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every tool call needs a result and every result a call, or providers
    refuse the history. A turn that was stopped mid-tool leaves gaps."""
    answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
    called: set[str] = set()
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "assistant" and m.get("tool_calls"):
            calls = [c for c in m["tool_calls"] if c.get("id") in answered]
            called |= {c["id"] for c in calls}
            m = {**m, "tool_calls": calls} if calls else {"role": "assistant", "content": m.get("content") or "(stopped)"}
        if m["role"] == "tool" and m["tool_call_id"] not in called:
            continue
        out.append(m)
    return out


def _with_attachments(text: str, meta: dict[str, Any]) -> str:
    """The person's words plus the text of the files they attached."""
    from src import office

    parts = [text]
    budget = ATTACHMENTS_TOTAL
    for item in meta.get("attachments", []):
        path = Path(item.get("path", ""))
        header = f"[Attached file: {item.get('display') or path.name}]"
        if budget <= 0 or not path.is_file():
            parts.append(header)
            continue
        from src import pageview

        if path.suffix.lower() in pageview.IMAGE_SUFFIXES:
            # A picture has no text: the model looks at it.
            parts.append(f"{header}\n(An image. To see it, use look_at with the path {path}.)")
            continue
        try:
            body = office.read_file(path, max_chars=min(ATTACHMENT_LIMIT, budget), hints=True)["text"]
        except AthenaError as exc:
            body = f"(could not read it: {exc.message})"
        budget -= len(body)
        parts.append(f"{header}\n{body}")
    return "\n\n".join(p for p in parts if p)


def _running_label(name: str, args: dict[str, Any], ctx: chattools.ToolContext | None = None) -> str:
    spec = ctx.extra.get(name) if ctx is not None else None
    if spec is not None:
        if spec.get("api"):
            return f"{str(args.get('method') or 'GET').upper()} {str(args.get('path') or '/')[:60]} on {spec['connection']['name']}"
        return f"Using {spec['title']} from {spec['connection']['name']}"
    if name == "skill_read":
        return f"Loading the skill {args.get('name') or ''}".strip()
    if name == "skill_list":
        return "Looking at the installed skills"
    if name == "result_read":
        return "Reading more of a step result"
    if name == toolareas.OPEN_TOOL:
        return f"Getting the {args.get('area') or ''} tools".replace("  ", " ")
    target = args.get("path") or args.get("query") or args.get("url") or ""
    if name.startswith("calendar_") and name != "calendar_search":
        target = ""
    if name in ("app_read", "app_write", "app_page_read", "app_page_write", "app_page_edit", "app_data_write"):
        target = args.get("app") or ""
    if name == "app_create":
        target = args.get("name") or ""
    if name in ("note_read", "note_write"):
        target = args.get("note") or args.get("title") or ""
    if name in ("skill_browse", "skill_install"):
        from src import skills

        source = skills.parse_github(str(args.get("link") or ""))
        where = f"{source.owner}/{source.repo}" if source else "GitHub"
        return f"Reading the skills at {where}" if name == "skill_browse" else f"Installing skills from {where}"
    verbs = {"web_search": "Searching the web", "web_fetch": "Reading a page", "web_download": "Downloading", "list_files": "Listing files",
             "search_files": "Searching files", "read_file": "Reading", "write_file": "Writing", "edit_file": "Editing",
             "create_word": "Writing", "edit_word": "Editing", "create_spreadsheet": "Writing", "edit_spreadsheet": "Editing",
             "create_slides": "Writing", "edit_slides": "Editing", "move_to_trash": "Moving to the trash", "run_python": "Running Python",
             "vault_search": "Searching the Vault for", "mail_search": "Searching mail for", "mail_read": "Reading an email",
             "mail_read_attachment": "Reading an attachment", "mail_save_attachments": "Saving attachments",
             "mail_draft": "Writing a draft", "mail_send": "Sending an email", "calendar_agenda": "Reading the calendar",
             "calendar_search": "Searching the calendar for", "calendar_add": "Adding an event", "calendar_edit": "Changing an event",
             "app_list": "Looking at the apps", "app_read": "Reading", "app_write": "Saving in",
             "app_guide": "Reading how apps are built", "app_create": "Making the app", "app_page_read": "Reading the page of",
             "app_page_write": "Writing the page of", "app_page_edit": "Changing the page of", "app_data_write": "Saving data for",
             "notes_search": "Searching notes for", "note_read": "Reading the note", "note_write": "Writing the note",
             "look_at": "Looking at",
             "memory_search": "Looking in memory", "memory_save": "Saving to memory", "memory_forget": "Taking a line out of memory"}
    verb = verbs.get(name, name)
    return f"{verb} {Path(str(target)).name if name not in ('web_search', 'web_fetch') else target}".strip()


# The turn.


async def run_turn(
    session_id: str,
    text: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    references: list[dict[str, str]] | None = None,
    web: bool = True,
    mode: str = "auto",
    transport: Any = None,
    retry: bool = False,
    system_extra: str = "",
    shape: Callable[[chattools.ToolContext], None] | None = None,
    confirm_timeout: float | None = CONFIRM_TIMEOUT,
) -> AsyncIterator[dict[str, Any]]:
    """One turn. With `retry`, the chat's last message is answered again:
    what came after it (a failed or stopped answer, its tool calls) is
    dropped, and the message itself is not saved twice.

    Agent runs (src/agentrun.py) add to the system prompt with
    `system_extra`, narrow the tools with `shape` (called on the tool
    context before anything is offered), and wait for an OK without a time
    limit (`confirm_timeout=None`)."""
    if session_id in _RUNNING:
        raise BadRequest("This chat is still answering. Stop it or wait.")
    text = (text or "").strip()
    if not retry and not text and not attachments and not references:
        raise BadRequest("Write a message first.")
    if sum(1 for r in references or [] if r.get("kind") == "workflow") > 1:
        raise BadRequest("One workflow per message.")
    dbm.engine()
    db = dbm.SessionLocal()
    _RUNNING.add(session_id)
    _STOP.discard(session_id)
    try:
        session = get_session(db, session_id)
        chosen = _loads(session.model_json, None) or default_model(db)
        try:
            target: providers.Target | None = target_for(db, chosen)
        except BadRequest:
            # A message that names a workflow runs it without the chat's model, so it needs none.
            if not _names_workflow(db, session_id, references, retry):
                raise
            target = None
        # How much the model thinks, as the person set it for this model (src/reasoning.py).
        think = reasoning_choice(db, chosen)
        ctx = tool_context(db, session, web=web, mode=mode)
        helper = session.kind == "helper"
        if shape is not None:
            shape(ctx)
        ctx.app_id = session.app_id or ""
        if retry:
            user = _last_user(db, session_id)
            saved = _loads(user.meta_json, {})
            text, attachments, resolved = user.content, saved.get("attachments") or [], saved.get("references") or []
            for later in db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.seq > user.seq)):
                db.delete(later)
        else:
            # Mentions are read now: a chip for the page, and the text the model gets.
            resolved = chatrefs.resolve(db, references or [], session_id=session_id)
            user = _save(db, session_id, "user", text, meta={"attachments": attachments or [], "references": resolved})
        # Every app page change this answer makes shares one version.
        ctx.turn, ctx.turn_note = user.id, text
        first_title = ""
        if session.title in ("", "New chat"):
            first = (attachments or [{}])[0].get("name") or (resolved or [{}])[0].get("label")
            session.title = (text or first or "New chat").splitlines()[0][:60]
            first_title = session.title
        session.updated_at = now_ms()
        db.commit()
        yield {"type": "start", "sessionId": session_id, "messageId": user.id, "title": session.title, "retry": retry,
               "userMessage": {"id": user.id, "role": "user", "text": text, "attachments": attachments or [],
                               "references": chatrefs.shown(resolved), "at": user.created_at}}

        # A message that names a workflow runs it, with the message as its request. The model is not asked.
        flow_ref = next((r for r in resolved if r.get("kind") == "workflow"), None)
        if flow_ref is not None and session.kind in (None, "chat"):
            async for event in _run_workflow(db, session, flow_ref, text, attachments or [], resolved, transport=transport):
                yield event
            return
        if target is None:
            target = target_for(db, chosen)
        # A model that once refused a picture is not offered look_at again.
        ctx.vision = _vision_key(target) not in (get_pref(db, "noVision", []) or [])

        # Which tool areas this turn carries (src/toolareas.py): what the chat opened, and what this message asks for.
        toolareas.start(db, session, text, ctx)
        system = system_prompt(ctx, cards=not helper) + (f"\n\n{system_extra.strip()}" if system_extra.strip() else "")
        if ctx.app_id and ctx.vault is not None:
            from src import appchat

            block = appchat.context(ctx.vault, ctx.app_id)
            if block:
                system += "\n\n" + block
                ctx.app_guide_read = True
        # Messages a summary stands in for are left out (src/contextfit.py).
        history = _history(db, session_id, after_seq=session.summary_upto)
        # What the person attached or mentioned came from outside: a memory line may not copy it.
        ctx.outside += _outside_of(attachments or [], resolved, ctx)
        recalled = _recall(ctx, history, session.title)
        if recalled.block:
            system += "\n\n" + recalled.block
        summary = {"text": session.summary or "", "upto": session.summary_upto}
        messages = [{"role": "system", "content": contextfit.with_summary(system, summary["text"])}, *history]
        tools = chattools.definitions(ctx)
        model_guard = guard_for(db, endpoint=True)
        # A model with a small room is told how much fits in one step, so it plans parts from the start.
        step_room = await contextfit.room(target, guard=model_guard, transport=transport)
        line = step_line(step_room, int(contextfit.tokens(messages, tools) * contextfit.ratio(target)), helpers=ctx.helpers)
        if line and messages[-1].get("role") == "user":
            messages[-1] = {**messages[-1], "content": f"{messages[-1].get('content') or ''}\n\n{line}"}
        stuck = Stuck()
        recoveries = 0
        most_rounds = AGENT_MAX_ROUNDS if session.kind == "agent" else HELPER_MAX_ROUNDS if helper else None
        last_id = user.id
        saved_lines: list[dict[str, Any]] = []
        last_meta: dict[str, Any] = {}
        last_row: ChatMessage | None = None
        skills_said = skill_block(ctx)
        for _round in range(most_rounds or sys.maxsize):
            if tools and _round:
                # A skill installed in this turn can be read in the next round.
                tools = chattools.definitions(ctx)
            if _round and skill_block(ctx) != skills_said:
                # ...and the instructions list it.
                now = skill_block(ctx)
                system = system.replace(skills_said, now) if skills_said else f"{system}\n\n{now}"
                skills_said = now
                messages[0] = {"role": "system", "content": contextfit.with_summary(system, summary["text"])}
            meta: dict[str, Any] = {"steps": [], "files": [], "sources": [], "notices": []}
            if _round == 0 and recalled.used:
                meta["memory"] = {"used": recalled.used}
            row = _save(db, session_id, "assistant", "", meta=meta)
            last_id = row.id
            last_meta, last_row = meta, row
            if _round == 0 and recalled.used:
                yield {"type": "memory", "used": recalled.used}
            # Asked once more, with more room kept for the answer, when the first try ran out of room.
            tight = False
            #: Set when the answer was cut off at a length limit: (kind, the notice).
            cut: tuple[str, str] | None = None
            cut_step = ""
            while True:
                fitted: dict[str, Any] = {}
                async for event in _fit_events(db, session, target, messages, tools, meta, system, summary,
                                               model_guard, transport, tight, fitted):
                    yield event
                messages, sent, room = fitted["messages"], fitted["sent"], fitted["room"]
                answer = ""
                thought = 0
                calls: list[dict[str, Any]] = []
                stop_reason = ""
                #: Tokens the model wrote and the request took, as the server counts them (0 when it does not say).
                written = 0
                counted = 0
                refused: providers.ContextFull | None = None
                try:
                    async for event in providers.stream_chat(target, sent, tools, guard=model_guard, transport=transport,
                                                             reasoning=think, slot=ctx.slot):
                        if session_id in _STOP:
                            break
                        if event["type"] == "reasoning_refused":
                            # The server does not take the setting: it is asked without it, now and from now on.
                            think = None
                            _remember_no_reasoning(db, chosen)
                            note = f"{target.model} does not take a reasoning setting, so it thinks as it does by default."
                            meta["notices"].append(note)
                            yield {"type": "notice", "text": note}
                            continue
                        if event["type"] == "text":
                            answer += event["text"]
                            yield event
                        elif event["type"] == "reasoning":
                            thought += len(event.get("text") or "")
                            yield event
                        elif event["type"] == "tool_calls":
                            calls = event["calls"]
                        elif event["type"] == "done":
                            stop_reason = str(event.get("stop") or "")
                            written = int((event.get("usage") or {}).get("output") or 0)
                            counted = int((event.get("usage") or {}).get("input") or 0)
                except providers.ContextFull as exc:
                    refused = exc
                except providers.ImagesUnsupported:
                    # It cannot see: say so once, forget the pictures, and answer without them.
                    _remember_blind(db, target)
                    ctx.vision = False
                    _drop_images(messages, "This model cannot see pictures, so they were not shown.")
                    _drop_images(sent, "This model cannot see pictures, so they were not shown.")
                    tools = chattools.definitions(ctx) if tools else []
                    note = f"{target.model} can't see images. Pick a model that can for drawings and charts."
                    meta["notices"].append(note)
                    yield {"type": "notice", "text": note}
                    async for event in providers.stream_chat(target, sent, tools, guard=model_guard, transport=transport,
                                                             reasoning=think, slot=ctx.slot):
                        if session_id in _STOP:
                            break
                        if event["type"] == "reasoning_refused":
                            # The server does not take the setting: it is asked without it, now and from now on.
                            think = None
                            _remember_no_reasoning(db, chosen)
                            note = f"{target.model} does not take a reasoning setting, so it thinks as it does by default."
                            meta["notices"].append(note)
                            yield {"type": "notice", "text": note}
                            continue
                        if event["type"] == "text":
                            answer += event["text"]
                            yield event
                        elif event["type"] == "reasoning":
                            thought += len(event.get("text") or "")
                            yield event
                        elif event["type"] == "tool_calls":
                            calls = event["calls"]
                        elif event["type"] == "done":
                            stop_reason = str(event.get("stop") or "")
                            written = int((event.get("usage") or {}).get("output") or 0)
                            counted = int((event.get("usage") or {}).get("input") or 0)
                except providers.ToolsUnsupported:
                    if not tools:
                        raise
                    tools = []
                    note = f"{target.model} cannot use tools, so it answers without files or the web."
                    meta["notices"].append(note)
                    yield {"type": "notice", "text": note}
                    async for event in providers.stream_chat(target, sent, [], guard=model_guard, transport=transport,
                                                             reasoning=think, slot=ctx.slot):
                        if session_id in _STOP:
                            break
                        if event["type"] == "reasoning_refused":
                            # The server does not take the setting: it is asked without it, now and from now on.
                            think = None
                            _remember_no_reasoning(db, chosen)
                            note = f"{target.model} does not take a reasoning setting, so it thinks as it does by default."
                            meta["notices"].append(note)
                            yield {"type": "notice", "text": note}
                            continue
                        if event["type"] in ("text", "reasoning"):
                            if event["type"] == "text":
                                answer += event["text"]
                            else:
                                thought += len(event.get("text") or "")
                            yield event
                        elif event["type"] == "done":
                            stop_reason = str(event.get("stop") or "")
                            written = int((event.get("usage") or {}).get("output") or 0)
                            counted = int((event.get("usage") or {}).get("input") or 0)
                except (asyncio.CancelledError, GeneratorExit):
                    # The page closed the stream (Stop, or the tab went away).
                    meta["stopped"] = True
                    raise
                finally:
                    row.content = answer
                    row.tool_calls_json = json.dumps(calls, ensure_ascii=False) if calls else None
                    row.meta_json = json.dumps(meta, ensure_ascii=False)
                    db.commit()

                if counted:
                    # The server's count of this request corrects the next estimates for this model.
                    contextfit.calibrate(target, contextfit.tokens(sent, tools), counted)
                if session_id in _STOP or (refused is None and stop_reason not in providers.CUT_OFF):
                    break
                # The server refused the request as too long, or cut the answer off at a length limit.
                room = room or await contextfit.room(target, guard=model_guard, transport=transport)
                request = int(contextfit.tokens(sent, tools) * contextfit.ratio(target))
                # What the model wrote: its text, its thinking and the step it was writing (the page, the file).
                step_chars = sum(len(json.dumps(c.get("arguments") or {}, ensure_ascii=False)) for c in calls)
                wrote = written or contextfit.text_tokens(len(answer) + thought + step_chars)
                cut_step = _cut_step(calls, step_chars)
                if refused is not None:
                    contextfit.learn(target, refused.limit or int(request * 0.7))
                elif contextfit.filled(room, request, 0, tokens=wrote):
                    contextfit.learn(target, request + wrote)
                else:
                    # The most the model writes at a time, not the end of its room.
                    cut = ("most", f"The answer was cut off at the most {target.model} writes at a time. Asking for it in "
                                   "parts works.")
                    calls = []
                    break
                room = await contextfit.room(target, guard=model_guard, transport=transport)
                if not tight:
                    # Once more, with earlier messages summarized and more room for the answer.
                    tight = True
                    if answer or thought:
                        yield {"type": "rewind", "text": len(answer), "reasoning": thought}
                    continue
                if refused is not None:
                    raise providers.ModelError(
                        f"This chat does not fit in {target.model}'s room (about {room.size:,} tokens where it runs), even after "
                        "making room. A larger context length for the model where it runs, or fewer pages or files at a time, gives it more.")
                # Said, rather than an answer that simply ends mid-sentence.
                cut = ("room", f"The answer was cut off: {target.model} ran out of room (about {room.size:,} tokens where it "
                               "runs). A larger context length for the model where it runs, or fewer pages or files at a time, "
                               "gives it more.")
                calls = []
                break

            if cut is not None:
                kind, note = cut
                if recoveries < CUT_RECOVERIES and session_id not in _STOP:
                    # Go on in smaller parts rather than end the answer here.
                    recoveries += 1
                    row.tool_calls_json = None
                    step = {"id": uuid.uuid4().hex[:10], "tool": "cutoff", "status": "failed",
                            "label": CUT_STEP_LABEL.format(what=cut_step or "The answer")}
                    meta["steps"].append(step)
                    row.meta_json = json.dumps(meta, ensure_ascii=False)
                    db.commit()
                    yield {"type": "step", **step}
                    messages.append({"role": "assistant", "content": answer or "(cut off)"})
                    messages.append({"role": "user", "content": _parts_note(kind, cut_step, target.model), "_note": True})
                    continue
                meta["notices"].append(note)
                row.meta_json = json.dumps(meta, ensure_ascii=False)
                db.commit()
                yield {"type": "notice", "text": note}
                break

            if session_id in _STOP:
                meta["stopped"] = True
                row.meta_json = json.dumps(meta, ensure_ascii=False)
                db.commit()
                break
            if not calls:
                break

            messages.append({"role": "assistant", "content": answer, "tool_calls": calls})
            # Only the newest pictures go again: earlier ones would fill the model's room.
            _drop_images(messages, "These pictures were shown in an earlier step.")
            for call in calls:
                # A tool put away in an area is called by name (the instructions name them): its area opens.
                area = toolareas.area_of(call["name"], ctx)
                if area and ctx.areas is not None and area not in ctx.areas:
                    toolareas.open_areas(ctx, {area})
                holder: dict[str, Any] = {}
                # Closed with the answer, so a helper at work stops with it.
                async with contextlib.aclosing(_call_events(call, ctx, meta, session_id, holder, confirm_timeout,
                                                            transport=transport)) as steps:
                    async for event in steps:
                        yield event
                result: chattools.Outcome = holder["result"]
                saved_lines += [m for m in result.memory if m.get("action") == "saved"]
                saved = _save(db, session_id, "tool", result.content, tool_call_id=call["id"], name=call["name"])
                # On a model's own server a big result goes as its start and where the rest is (result_read):
                # the whole of it is kept with the chat, and the conversation stays small.
                shown = chattools.by_reference(result.content, saved.id) if target.kind != "cloud" else result.content
                message = {"role": "tool", "content": shown, "tool_call_id": call["id"], "name": call["name"]}
                if result.images and ctx.vision:
                    message["images"] = result.images
                messages.append(message)
                row.meta_json = json.dumps(meta, ensure_ascii=False)
                db.commit()
                if session_id in _STOP:
                    break
                stuck.saw(call, result, chattools.spec_of(call["name"], ctx))
            if session_id in _STOP:
                meta["stopped"] = True
                row.meta_json = json.dumps(meta, ensure_ascii=False)
                db.commit()
                break
            if stuck.reason:
                note = stuck.reason
                meta["notices"].append(note)
                row.meta_json = json.dumps(meta, ensure_ascii=False)
                db.commit()
                yield {"type": "notice", "text": note}
                break
        else:
            note = (f"Stopped after {HELPER_MAX_ROUNDS} rounds of steps, the most a helper takes." if helper else
                    f"Stopped after {AGENT_MAX_ROUNDS} rounds of steps, the most an agent run takes.")
            yield {"type": "notice", "text": note}
            _save(db, session_id, "assistant", "", meta={"notices": [note]})

        # Learning in passing, from the person's own words only (src/memorylearn.py).
        if ctx.memory == "chat" and text and session_id not in _STOP and _learning(db):
            from src import memorylearn

            learned = await asyncio.to_thread(memorylearn.save_found, memorylearn.patterns(text), session_id=session_id,
                                              already=saved_lines, outside=ctx.outside)
            if learned and last_row is not None:
                mem = last_meta.setdefault("memory", {})
                mem["saved"] = [*(mem.get("saved") or []), *learned]
                last_row.meta_json = json.dumps(last_meta, ensure_ascii=False)
                db.commit()
                yield {"type": "memory", "saved": [{**s, "messageId": last_row.id} for s in learned], "messageId": last_row.id}
            if memorylearn.due(db, session_id):
                memorylearn.schedule_review(session_id, transport=transport)

        session = get_session(db, session_id)
        session.updated_at = now_ms()
        db.commit()
        if first_title and session.kind not in ("agent", "helper") and session_id not in _STOP and titles_on():
            # The first line stands in until the model has named the chat.
            schedule_title(session_id, first_title, target, text or first_title, transport=transport)
        yield {"type": "done", "messageId": last_id, "title": session.title}
    except AthenaError as exc:
        _save(db, session_id, "assistant", "", meta={"error": exc.message})
        yield {"type": "error", "message": exc.message, "kind": exc.kind}
    finally:
        _RUNNING.discard(session_id)
        _STOP.discard(session_id)
        db.close()
        # A stopped answer may end after its last save, so the rail hears it here.
        live.publish("chats", {"id": session_id, "running": False})


#: Rooms up to this size (tokens) get the line that says how much fits in one step.
STEP_LINE_ROOM = 131_072


def step_line(room: contextfit.Room, request: int, *, helpers: bool = False) -> str:
    """How much one step can hold here, for a model with a small room: half
    of what the request leaves (thinking takes its share), in words and in
    lines of code. Added to the message being answered, not to the
    instructions, so the start of the request stays the same."""
    if not room.known or room.size > STEP_LINE_ROOM:
        return ""
    # A request over its share is made smaller before it is sent (src/contextfit.py), leaving the answer's share.
    free = (room.size - min(request, contextfit.budget(room.size))) // 2
    words = max(500, round(free * 0.75 / 500) * 500)
    lines = max(50, round(free / 12 / 50) * 50)
    helper = ", and hand work that reads a lot to a helper" if helpers else ""
    return (f"(From Project Athena: one step of your answer holds about {words:,} words here, or about {lines:,} lines of "
            f"code. Write anything longer in parts, a step each, and do work over many rows of data in run_python{helper}.)")


def _cut_step(calls: list[dict[str, Any]], chars: int) -> str:
    """The step an answer was writing when it was cut off, for the line in
    the chat ("Writing app_page_write"), or "" when it was writing text."""
    names = [c.get("name") for c in calls if c.get("name")]
    return f"The step {names[-1]} ({chars:,} characters so far)" if names else ""


def _parts_note(kind: str, step: str, model: str) -> str:
    """What the model is told after it was cut off, as a message of its own."""
    why = ("ran out of room" if kind == "room" else f"reached the most {model} writes in one answer")
    what = (f"{step} was cut off before it was complete, so it did not run" if step else
            "Your answer was cut off before it was complete")
    return (f"(From Project Athena, not the person: {what}: it {why}. Go on in smaller parts, each in its own step: "
            "for an app page, a working first version with app_page_write, then app_page_edit for each further part; "
            "for a file, write_file then write_file with append; for a workbook, create_spreadsheet with the first rows, "
            "then edit_spreadsheet with append_rows; for Word, append_markdown; for slides, add_slides. Work over many "
            "rows of data goes in run_python, which reads the files and saves the result itself. Keep each part well "
            "under half of what was cut off. For text, go on from where it stopped.)")


class Stuck:
    """Whether an answer is going round in circles, from the steps it took.
    `reason` is the notice, or "" while it is getting somewhere: the same call
    (tool and arguments) a third time, FAILS_IN_A_ROW failed steps in a row,
    or the same result SAME_RESULTS times (a reworded search or read that
    keeps finding the same thing, or the same error)."""

    SAME_CALLS = 3
    FAILS_IN_A_ROW = 5
    SAME_RESULTS = 4

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.results: dict[str, int] = {}
        self.fails = 0
        self.reason = ""

    def saw(self, call: dict[str, Any], result: chattools.Outcome, spec: dict[str, Any] | None) -> None:
        name = call.get("name") or ""
        key = name + json.dumps(call.get("arguments"), sort_keys=True, ensure_ascii=False, default=str)
        self.calls[key] = self.calls.get(key, 0) + 1
        self.fails = 0 if result.ok else self.fails + 1
        # A write that says "Saved." each time is progress; a read or an error that comes back the same is not.
        if not result.ok or (spec or {}).get("effect") in ("read", "web"):
            same = f"{name}\n{result.content}"
            self.results[same] = self.results.get(same, 0) + 1
        if self.reason:
            return
        if self.calls[key] >= self.SAME_CALLS:
            self.reason = "Stopped: the same step kept repeating."
        elif self.fails >= self.FAILS_IN_A_ROW:
            self.reason = f"Stopped: the last {self.FAILS_IN_A_ROW} steps failed."
        elif max(self.results.values(), default=0) >= self.SAME_RESULTS:
            self.reason = "Stopped: the same result kept coming back."


# Naming a chat after its first answer.

TITLE_PROMPT = ("Write a short title for a chat that starts with the message below: 3 to 6 words that say what it is about. "
                "Plain words in the language of the message, no quotes, no period at the end. Answer with the title only.")
TITLE_TIMEOUT = 60.0
_title_tasks: set[asyncio.Task] = set()


def titles_on() -> bool:
    import os

    return os.environ.get("ATHENA_LITE_TITLES", "1") != "0"


def clean_title(raw: str) -> str:
    """The title in a model's answer, or "" when there is none worth using."""
    import re

    text = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    line = re.sub(r"^(?:title|chat title)\s*:\s*", "", lines[0], flags=re.I)
    line = line.strip().strip("*#").strip().strip("\"'“”‘’`").strip().rstrip(".")
    if not line or len(line) > 80 or len(line.split()) > 12:
        return ""
    return line[:60]


async def name_chat(session_id: str, first_title: str, target: providers.Target, message: str, *, transport: Any = None) -> str:
    """Ask the chat's own model for a title, and use it unless the chat was renamed meanwhile."""
    db = dbm.SessionLocal()
    try:
        guard = guard_for(db, endpoint=True)
    finally:
        db.close()
    chunks: list[str] = []

    async def collect() -> None:
        wire = [{"role": "system", "content": TITLE_PROMPT}, {"role": "user", "content": message[:1500]}]
        async for event in providers.stream_chat(target, wire, [], guard=guard, max_tokens=400, temperature=0.2, transport=transport):
            if event["type"] == "text":
                chunks.append(event["text"])

    try:
        await asyncio.wait_for(collect(), timeout=TITLE_TIMEOUT)
    except (AthenaError, TimeoutError, OSError):
        return ""
    title = clean_title("".join(chunks))
    if not title:
        return ""
    db = dbm.SessionLocal()
    try:
        session = db.get(ChatSession, session_id)
        if session is None or session.title != first_title:
            return ""
        session.title = title
        db.commit()
    finally:
        db.close()
    live.publish("chats", {"id": session_id, "title": title})
    return title


def schedule_title(session_id: str, first_title: str, target: providers.Target, message: str, *, transport: Any = None) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(name_chat(session_id, first_title, target, message, transport=transport))
    _title_tasks.add(task)
    task.add_done_callback(_title_tasks.discard)


def _vision_key(target: providers.Target) -> str:
    return f"{target.root()} {target.model}"


def _remember_blind(db: Session, target: providers.Target) -> None:
    from core.database import set_pref

    known = list(get_pref(db, "noVision", []) or [])
    if _vision_key(target) not in known:
        set_pref(db, "noVision", [*known, _vision_key(target)][-50:])
        db.commit()


def _drop_images(messages: list[dict[str, Any]], note: str) -> None:
    for message in messages:
        if message.pop("images", None):
            message["content"] = f"{message.get('content') or ''} ({note})".strip()


def _learning(db: Session) -> bool:
    from src import memorylearn

    return memorylearn.learning_on(db)


def _outside_of(attachments: list[dict[str, Any]], resolved: list[dict[str, Any]], ctx: chattools.ToolContext) -> list[str]:
    if ctx.memory == "off" or not (attachments or resolved):
        return []
    out = []
    if attachments:
        out.append(_with_attachments("", {"attachments": attachments}))
    if resolved:
        out.append(chatrefs.context(resolved, ctx.vault))
    return [t for t in out if t]


def _recall(ctx: chattools.ToolContext, history: list[dict[str, Any]], title: str) -> Any:
    """The memory block for this message, and the lines it used."""
    from src import memory

    if ctx.memory in ("off", "search"):
        return memory.Recall()
    asked = [m["content"] for m in history if m["role"] == "user" and isinstance(m.get("content"), str)]
    query = "\n".join([*(a[:1000] for a in asked[-2:-1]), *(a[:4000] for a in asked[-1:]), title or ""])
    agent = ctx.memory_agent if ctx.memory == "agent" else ""
    try:
        found = memory.recall(query, agent=agent, notes=True, can_save=ctx.memory == "chat" or ctx.memory_learns)
    except OSError:
        return memory.Recall()
    memory.note_used([u["id"] for u in found.used])
    return found


SUMMARIZING = "Summarizing earlier messages to make room"
SUMMARIZED = "Summarized earlier messages to make room"
LEFT_OUT = "Left out earlier messages to make room: the summary could not be written"
FOLDING = "Writing notes on the earlier steps to make room"
FOLDED = "Wrote notes on the earlier steps to make room"
FOLD_LEFT_OUT = "Left out earlier steps to make room: the notes could not be written"


async def _fit_events(db: Session, session: ChatSession, target: providers.Target, messages: list[dict[str, Any]],
                      tools: list[dict[str, Any]], meta: dict[str, Any], system: str, summary: dict[str, Any],
                      guard: Guard, transport: Any, tight: bool, out: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """Fit the messages into the model's room (src/contextfit.py), summarizing
    older turns when shrinking them is not enough. Puts the messages to keep
    (`messages`), what to send (`sent`) and the room (`room`, None when not
    looked up) in `out`. A summary is shown as a step and saved with the chat."""
    out.update(messages=messages, sent=contextfit.clean(messages), room=None)
    scale = contextfit.ratio(target)
    if contextfit.tokens(messages, tools) * scale <= contextfit.FLOOR and not tight:
        return
    room = await contextfit.room(target, guard=guard, transport=transport)
    out["room"] = room
    # A model on the person's own server is kept small (contextfit.COMPACT_AT, COMPACT_TO).
    local = target.kind != "cloud"
    fitted = contextfit.fit(messages, tools, room.size, tight=tight, local=local, scale=scale)

    async def ask(prompt: list[dict[str, Any]]) -> str:
        text = ""
        async for event in providers.stream_chat(target, prompt, [], guard=guard, transport=transport):
            if event["type"] == "text":
                text += event["text"]
        return text

    def step_for(tool: str) -> dict[str, Any]:
        # Asked again with more room for the answer, the same line shows the second summary.
        step = next((s for s in meta["steps"] if s.get("tool") == tool), None)
        if step is None:
            step = {"id": uuid.uuid4().hex[:10], "tool": tool}
            meta["steps"].append(step)
        return step

    # Older turns first, then the earlier steps of this answer: a few passes at most.
    for _pass in range(3):
        if fitted.summarize:
            step = step_for("summary")
            step.update(label=SUMMARIZING, status="running")
            yield {"type": "step", **step}
            try:
                text = await contextfit.summarize(summary["text"], fitted.summarize, room.size, ask)
            except AthenaError as exc:
                log.info("could not summarize chat %s: %s", session.id, exc.message)
                text = ""
            upto = max((m["_seq"] for m in messages[1:fitted.keep_from] if "_seq" in m), default=None)
            if text and upto is not None:
                summary.update(text=text, upto=upto)
                session.summary, session.summary_upto = text, upto
                db.commit()
                step.update(label=SUMMARIZED, status="done")
            else:
                step.update(label=LEFT_OUT, status="failed")
            yield {"type": "step", **step}
            messages = [{"role": "system", "content": contextfit.with_summary(system, summary["text"])}, *messages[fitted.keep_from:]]
        elif fitted.fold != (0, 0):
            start, end = fitted.fold
            user = messages[start - 1]
            step = step_for("work")
            step.update(label=FOLDING, status="running")
            yield {"type": "step", **step}
            try:
                note = await contextfit.summarize(contextfit.work_of(user), messages[start:end], room.size, ask,
                                                  prompt=contextfit.WORK_PROMPT)
            except AthenaError as exc:
                log.info("could not write work notes in chat %s: %s", session.id, exc.message)
                note = ""
            count = sum(len(m.get("tool_calls") or []) for m in messages[start:end])
            if note:
                step.update(label=FOLDED, status="done")
            else:
                note = "\n".join(filter(None, [contextfit.work_of(user), f"({count} earlier steps were left out to make room.)"]))
                step.update(label=FOLD_LEFT_OUT, status="failed")
            yield {"type": "step", **step}
            messages = [*messages[:start - 1], contextfit.with_work(user, note), *messages[end:]]
        else:
            break
        fitted = contextfit.fit(messages, tools, room.size, tight=tight, local=local, scale=scale)
    out.update(messages=messages, sent=fitted.messages)


async def _call_events(call: dict[str, Any], ctx: chattools.ToolContext, meta: dict[str, Any], session_id: str,
                       out: dict[str, Any], timeout: float | None = CONFIRM_TIMEOUT, *,
                       transport: Any = None) -> AsyncIterator[dict[str, Any]]:
    """Decide, maybe ask, then run one tool call. Puts the Outcome in `out["result"]`.
    A helper runs here rather than in chattools: its steps and OK cards are the chat's events."""
    name, args = call["name"], call.get("arguments") or {}
    step_id = uuid.uuid4().hex[:10]
    decision = chattools.decide(name, args, ctx)

    if decision.action == "deny":
        label = f"Not allowed: {decision.detail}"
        meta["steps"].append({"id": step_id, "label": label, "status": "failed", "tool": name})
        yield {"type": "step", "id": step_id, "label": label, "status": "failed", "tool": name}
        out["result"] = chattools.Outcome(f"Not allowed: {decision.detail}", label, ok=False)
        return

    if decision.action == "ask":
        confirm_id = uuid.uuid4().hex
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        future.session_id = session_id  # type: ignore[attr-defined]
        _PENDING[confirm_id] = future
        yield {"type": "confirm", "id": confirm_id, "title": decision.title, "detail": decision.detail,
               "tool": name, "args": chattools.summarize_args(args)}
        try:
            allow = await asyncio.wait_for(future, timeout=timeout)
        except TimeoutError:
            allow = False
        finally:
            _PENDING.pop(confirm_id, None)
        yield {"type": "confirmed", "id": confirm_id, "allow": allow}
        if not allow:
            label = f"Skipped: {decision.title.rstrip('?')}"
            meta["steps"].append({"id": step_id, "label": label, "status": "skipped", "tool": name})
            yield {"type": "step", "id": step_id, "label": label, "status": "skipped", "tool": name}
            out["result"] = chattools.Outcome("The person said no. Do not try this again; continue without it.", label, ok=False)
            return

    if name == "helper":
        from src import helpers

        async with contextlib.aclosing(helpers.events(call, ctx, meta, step_id, out, transport=transport,
                                                      timeout=timeout)) as work:
            async for event in work:
                yield event
        return
    async for event in _run_step(name, args, ctx, meta, step_id):
        yield event
    out["result"] = meta.pop("_result")


def _reindex(ctx: chattools.ToolContext, files: list[dict[str, Any]]) -> None:
    """Files a tool made in the Vault are searchable at once."""
    if ctx.vault is None:
        return
    from src import vaultservice

    root = ctx.vault.resolve()
    for item in files:
        path = Path(item["path"])
        if root in path.parents:
            vaultservice.touch(path.relative_to(root).as_posix())


async def _run_step(name: str, args: dict[str, Any], ctx: chattools.ToolContext, meta: dict[str, Any], step_id: str) -> AsyncIterator[dict[str, Any]]:
    yield {"type": "step", "id": step_id, "label": _running_label(name, args, ctx), "status": "running", "tool": name}
    outcome = await chattools.run(name, args, ctx)
    if not name.startswith("memory_"):
        # What a tool brought in was written by others: memory may not copy it.
        ctx.outside.append(outcome.content[:50_000])
    status = "done" if outcome.ok else "failed"
    meta["steps"].append({"id": step_id, "label": outcome.step, "status": status, "tool": name})
    yield {"type": "step", "id": step_id, "label": outcome.step, "status": status, "tool": name}
    if outcome.files:
        meta["files"] += outcome.files
        _reindex(ctx, outcome.files)
        yield {"type": "files", "files": outcome.files}
    if outcome.memory:
        mem = meta.setdefault("memory", {})
        mem["saved"] = [*(mem.get("saved") or []), *outcome.memory]
        yield {"type": "memory", "saved": outcome.memory}
    if outcome.app:
        changed = [a for a in meta.get("apps") or [] if not (a["app"] == outcome.app["app"] and a.get("key") == outcome.app.get("key"))]
        prior = next((a for a in meta.get("apps") or [] if a["app"] == outcome.app["app"] and a.get("key") == outcome.app.get("key")), None)
        item = {**outcome.app, "changes": sorted({*(prior or {}).get("changes", []), outcome.app["change"]})}
        meta["apps"] = [*changed, item]
        yield {"type": "app", "app": item}
    if outcome.sources:
        fresh = [s for s in outcome.sources if s not in meta["sources"]]
        meta["sources"] += fresh
        if fresh:
            yield {"type": "sources", "sources": fresh}
    meta["_result"] = outcome
