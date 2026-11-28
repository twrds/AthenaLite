"""Athena Lite's MCP server for Claude Desktop, at `POST /mcp`.

Streamable HTTP, stateless, plain JSON answers: JSON-RPC 2.0 with
`initialize`, `ping`, `tools/list` and `tools/call`. The `.mcpb` extension's
relay (src/claude/relay.js, built by src/claudeext.py) speaks MCP over stdio
to Claude Desktop and forwards each message here.

The door:

- The connector is off until the person sets it up in Settings, Claude
  Desktop; while it is off every request is refused (403).
- Every request carries the key from the data folder as a bearer token,
  compared in constant time; without it, or with an old one, it is refused
  (401). Reset key makes a new one and the old one stops working at once.
- Only the time and the tool or method name of a request are logged, for
  the status line in Settings. Never its arguments or what was answered.

What Claude can do is `TOOLS`, fixed here and pinned by a test: list, read,
create and edit agents, workflows, schedules and app definitions (an app's
name, description and page, never its records). Reading gives definitions
only. Nothing here can reach mail, the calendar, chats, Vault files, app
records, connections, skills, keys, settings, run results or traces, and
nothing can start a run or switch anything on: what Claude makes or changes
waits under Needs you (src/proposals.py).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from core import config
from core.database import Agent, ClaudeRequest, Schedule, Workflow, get_pref, now_ms, set_pref
from core.exceptions import AthenaError, BadRequest, NotFound
from src import proposals

log = logging.getLogger("athena.claude")

PATH = "/mcp"
#: Every answer from `/mcp` carries this header, so the relay can tell
#: Athena Lite from another program that holds the port.
MARK_HEADER = "X-Athena-Lite"
MARK_VALUE = "mcp"
ON_PREF = "claudeDesktopOn"
KEY_FILE = "claude-desktop.key"
#: Requests kept for the status line.
LOG_KEEP = 200
#: The largest message taken (an app page is at most 600 KB).
MAX_BODY = 2_000_000
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "athena-lite"

OFF_MESSAGE = "Claude Desktop is turned off in Athena Lite. Turn it on in Settings, Claude Desktop."
KEY_MESSAGE = "Athena Lite did not accept the key. Install the extension again from Athena Lite, Settings, Claude Desktop."
NEW_WAITS = ("It is switched off and waits under Needs you in Athena Lite until the person turns it on. "
             "Nothing runs until then.")
EDIT_WAITS = ("The change waits under Needs you in Athena Lite until the person applies it. "
              "Until then the {word} stays as it is.")
NEW_STILL = "It is still switched off and waits under Needs you. Your change is in it."
NEW_APP_STILL = "It is not made yet and waits under Needs you. Your change is in it."
STATUS_NEW = "proposed by Claude: off until the person turns it on in Athena Lite"


# The key and the switch.


def key_path() -> Path:
    return config.settings.data_dir / KEY_FILE


def _write_key(path: Path) -> str:
    key = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(key, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return key


def read_key() -> str:
    try:
        return key_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_key() -> str:
    return read_key() or _write_key(key_path())


def reset_key() -> str:
    """A new key. The old one stops working with the next request."""
    return _write_key(key_path())


def key_info() -> dict[str, Any]:
    path = key_path()
    try:
        return {"set": bool(read_key()), "at": int(path.stat().st_mtime * 1000)}
    except OSError:
        return {"set": False, "at": None}


def key_ok(authorization: str | None) -> bool:
    key = read_key()
    given = str(authorization or "")
    if not key or not given.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(given[7:].strip().encode("utf-8"), key.encode("utf-8"))


def is_on(db: Session) -> bool:
    return get_pref(db, ON_PREF, False) is True


def set_on(db: Session, on: bool) -> None:
    set_pref(db, ON_PREF, bool(on))
    db.commit()


# The request log: when, and which tool. Nothing else.


def note(db: Session, what: str, ok: bool) -> None:
    try:
        row = ClaudeRequest(at=now_ms(), what=str(what or "")[:64], ok=bool(ok))
        db.add(row)
        db.flush()
        db.execute(delete(ClaudeRequest).where(ClaudeRequest.id <= row.id - LOG_KEEP))
        db.commit()
    except Exception:  # noqa: BLE001  the log never fails a request
        db.rollback()


def last_request(db: Session) -> dict[str, Any] | None:
    row = db.scalar(select(ClaudeRequest).order_by(ClaudeRequest.id.desc()).limit(1))
    return {"at": row.at, "what": row.what, "ok": row.ok is not False} if row is not None else None


# The tools.

_ID = {"type": "string", "description": "The id from the list."}
_ABILITIES = {
    "type": "object",
    "description": "What the agent may use, each true or false. Keys you leave out keep their value (a new agent starts with "
                   "only vault_read). Turning one on also turns on what it needs.",
    "properties": {},
    "additionalProperties": False,
}
_OUTPUT = {
    "type": "object",
    "description": "Where its result goes: none (shown in the run), note (a markdown note in the Vault) or draft (an email draft, "
                   "never sent; the person adds who it goes to). folder is a Vault folder for notes, such as Agents/Reports.",
    "properties": {"kind": {"type": "string", "enum": ["none", "note", "draft"]}, "folder": {"type": "string"}},
    "required": ["kind"],
    "additionalProperties": False,
}
_GRAPH = {
    "type": "object",
    "description": (
        "The steps and links, replacing what is there. nodes: [{id (letters, digits, - or _), kind: agent or python, label, "
        "agentId (an agent's id from list_agents), prompt (What to do; may hold {{request}}, {{previous}}, {{feedback}}, "
        "{{folder}}, {{date}} and {{item}}), code (Python steps: it runs in a sandbox with the run folder; a JSON object it "
        "prints gives its answer fields), timeout (seconds, 5 to 600), answer: {fields: {name: text, number, boolean, or a "
        "list of words}}}]. edges: [{from, to, when}] where when is left out (Then), {field, is} (only when an answer field "
        "is that word), {otherwise: true}, or after a Python step {ok: true} or {ok: false}. sendBack: [{node, to, times}]: "
        "the checking step answers decision accept or again, and again sends the work back to an earlier step. picks: "
        "[{by, nodes}]: the chooser answers pick with a step's label or id. forEach: {list, nodes, most}: the steps in "
        "nodes run once per task on the list the step list writes. layout: {id: {x, y}} is optional. Steps run one at a "
        "time in order; every step may read and write files in the run folder."),
}
_TARGET = {
    "type": "object",
    "description": "An agent or a workflow, by kind and id.",
    "properties": {"kind": {"type": "string", "enum": ["agent", "workflow"]}, "id": {"type": "string"}},
    "required": ["kind", "id"],
    "additionalProperties": False,
}


def _abilities_schema() -> dict[str, Any]:
    from src import agents

    schema = json.loads(json.dumps(_ABILITIES))
    for ability in agents.ABILITIES:
        schema["properties"][ability["key"]] = {"type": "boolean", "description": ability["words"]}
    return schema


def _agent_props() -> dict[str, Any]:
    return {
        "name": {"type": "string", "description": "A short name."},
        "description": {"type": "string", "description": "One line: what it does."},
        "instructions": {"type": "string", "description": "How it works, in plain words, as the agent reads them on every run."},
        "abilities": _abilities_schema(),
        "mode": {"type": "string", "enum": ["auto", "ask"], "description": "auto works without asking except for important steps; "
                                                                           "ask asks before changing anything."},
        "output": _OUTPUT,
    }


def _workflow_props() -> dict[str, Any]:
    return {"name": {"type": "string"}, "description": {"type": "string", "description": "One line: what it does."}, "graph": _GRAPH}


def _schedule_props() -> dict[str, Any]:
    return {
        "name": {"type": "string", "description": "Optional; the agent's or workflow's name is used without one."},
        "target": {**_TARGET, "description": "What runs: an agent or a workflow."},
        "trigger": {"type": "string", "enum": ["time", "mail", "run"],
                    "description": "time (at the cron), mail (when an email arrives) or run (when a run of another agent or workflow finishes well)."},
        "cron": {"type": "string", "description": "For time: minute hour day-of-month month day-of-week, in this computer's time, such as 0 8 * * 1-5."},
        "words": {"type": "string", "description": "For mail: only when the email mentions one of these, comma separated. Empty for every email."},
        "after": {**_TARGET, "description": "For run: the agent or workflow whose finished run starts this one, with its answer."},
        "task": {"type": "string", "description": "What each run works on, so it makes sense on its own."},
        "output": {"type": "string", "enum": ["own", "note"], "description": "own: where the agent or workflow says; note: a note in the Vault."},
    }


def _app_props() -> dict[str, Any]:
    return {
        "name": {"type": "string"},
        "description": {"type": "string", "description": "One line: what the app is for."},
        "page": {"type": "string", "description": "The whole page: an HTML body fragment that uses the app kit (see the kit guide in "
                                                  "this server's instructions). It replaces the page there."},
    }


def _tool(name: str, title: str, description: str, properties: dict[str, Any] | None = None, required: list[str] | None = None,
          *, reads: bool) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "title": title, "description": description, "inputSchema": schema,
            "annotations": {"title": title, "readOnlyHint": reads, "destructiveHint": False, "idempotentHint": reads, "openWorldHint": False}}


def _tools() -> list[dict[str, Any]]:
    from src import apps

    templates = [k for k in apps.KINDS if k != "custom"]
    return [
        _tool("list_agents", "List agents", "The agents in Athena Lite: id, name, description and whether each is on.", reads=True),
        _tool("read_agent", "Read an agent", "One agent's definition: instructions, what it may use, mode and where results go.",
              {"id": _ID}, ["id"], reads=True),
        _tool("create_agent", "Create an agent", "Propose a new agent. It is made switched off and waits for the person to turn it "
              "on under Needs you in Athena Lite. The default model runs it.", _agent_props(), ["name"], reads=False),
        _tool("edit_agent", "Edit an agent", "Propose a change to an agent: only the fields you give change. The agent stays as it is "
              "until the person applies the change.", {"id": _ID, **_agent_props()}, ["id"], reads=False),
        _tool("list_workflows", "List workflows", "The workflows: id, name, description, how many steps, and whether each is on.", reads=True),
        _tool("read_workflow", "Read a workflow", "One workflow's steps and links, and what still stops it from running.",
              {"id": _ID}, ["id"], reads=True),
        _tool("create_workflow", "Create a workflow", "Propose a new workflow of agent and Python steps. It is made switched off and "
              "waits for the person to turn it on.", _workflow_props(), ["name"], reads=False),
        _tool("edit_workflow", "Edit a workflow", "Propose a change to a workflow: only the fields you give change, and a graph "
              "replaces the whole graph. It stays as it is until the person applies it.", {"id": _ID, **_workflow_props()}, ["id"], reads=False),
        _tool("list_schedules", "List schedules", "What runs on its own: id, name, what it runs, when, and whether each is on.", reads=True),
        _tool("read_schedule", "Read a schedule", "One schedule: what it runs, when, what it works on and where results go.",
              {"id": _ID}, ["id"], reads=True),
        _tool("create_schedule", "Create a schedule", "Propose running an agent or a workflow at a time, when an email arrives, or "
              "when another run finishes. It is made switched off and waits for the person to turn it on.",
              _schedule_props(), ["target", "task"], reads=False),
        _tool("edit_schedule", "Edit a schedule", "Propose a change to a schedule: only the fields you give change. It stays as it is "
              "until the person applies it.", {"id": _ID, **_schedule_props()}, ["id"], reads=False),
        _tool("list_apps", "List apps", "The apps: id, name, kind and description. Never the records saved in them.", reads=True),
        _tool("read_app", "Read an app", "One app's name, description and page. Never the records saved in it.", {"id": _ID}, ["id"], reads=True),
        _tool("create_app", "Create an app", "Propose a new app: a page you write with the app kit, or a template. The app is made "
              "when the person adds it under Needs you.",
              {**_app_props(), "template": {"type": "string", "enum": templates, "description": "Start from a template instead of a page."}},
              ["name"], reads=False),
        _tool("edit_app", "Edit an app", "Propose a change to an app's name, description or page. The page becomes a new version "
              "only when the person applies it, so Undo puts the old one back.", {"id": _ID, **_app_props()}, ["id"], reads=False),
    ]


TOOL_NAMES = ("list_agents", "read_agent", "create_agent", "edit_agent", "list_workflows", "read_workflow", "create_workflow",
              "edit_workflow", "list_schedules", "read_schedule", "create_schedule", "edit_schedule", "list_apps", "read_app",
              "create_app", "edit_app")


def tools() -> list[dict[str, Any]]:
    return _tools()


def kit_guide() -> str:
    """The app kit, from the guide the app maker uses (src/prompts/apps.md), without its rules about answering."""
    path = Path(__file__).resolve().parent / "prompts" / "apps.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    start = text.find("# The page")
    return text[start:].strip() if start >= 0 else ""


def instructions() -> str:
    return (
        "Athena Lite is the person's workspace on their own computer. Here you can list, read, create and edit its agents, "
        "workflows, schedules and apps. You only see definitions: never mail, calendar, chats, files, what apps saved, "
        "connections, keys, settings or what runs did, and you cannot start runs. Everything you create or change waits under "
        "Needs you in Athena Lite until the person turns it on or applies it; tell them to look there. Read before you edit, "
        "and keep names short and plain.\n\n"
        "An app page is an HTML body fragment that runs in a sandboxed frame with no network access, built with the app kit. "
        "At most one <style> and exactly one <script> at the end; no <html>, <head> or <body>; no fetch, storage, CDNs, external "
        "images or links; colours only from the CSS variables below.\n\n" + kit_guide()
    )


# Definitions as Claude reads them. Each names its fields: anything not
# named here (folders, mail recipients, connections, the model's server,
# templates, run times, results) is never given.


def _status(enabled: Any, new: bool) -> str:
    if new:
        return STATUS_NEW
    return "off" if enabled is False else "on"


def _agent_def(db: Session, agent: Agent) -> dict[str, Any]:
    from src import agents

    out = agents.output_of(agent)
    model = Agent.loads(agent.model_json, None)
    data: dict[str, Any] = {
        "id": agent.id,
        "name": agent.name,
        "description": agent.description or "",
        "instructions": agent.instructions or "",
        "abilities": agents.abilities_of(agent),
        "mode": agents.mode_of(agent),
        "output": {"kind": out["kind"], "folder": out["folder"]},
        "model": str(model.get("model") or "")[:120] if isinstance(model, dict) else "the default model",
        "status": _status(agent.enabled, proposals.is_new(db, "agent", agent.id)),
    }
    waiting = proposals.pending_edit(db, "agent", agent.id)
    if waiting is not None:
        data["waitingChange"] = proposals.payload_of(waiting)
    return data


def _workflow_def(db: Session, flow: Workflow) -> dict[str, Any]:
    from src import workflows

    graph = workflows.graph_of(flow)
    data: dict[str, Any] = {
        "id": flow.id,
        "name": flow.name,
        "description": flow.description or "",
        "graph": graph,
        "status": _status(flow.enabled, proposals.is_new(db, "workflow", flow.id)),
        "problems": [p["text"] for p in workflows.problems(graph, workflows.agents_by_id(db))],
    }
    waiting = proposals.pending_edit(db, "workflow", flow.id)
    if waiting is not None:
        data["waitingChange"] = proposals.payload_of(waiting)
    return data


def _schedule_def(db: Session, s: Schedule) -> dict[str, Any]:
    from src import scheduler

    known = scheduler.known_targets(db)
    target = known.get((s.target_kind, s.target_id))
    after = known.get((s.after_kind or "", s.after_id or "")) if s.trigger == "run" else None
    data: dict[str, Any] = {
        "id": s.id,
        "name": s.name or "",
        "target": {"kind": s.target_kind, "id": s.target_id, "name": target.name if target is not None else ""},
        "trigger": s.trigger,
        "cron": s.cron or "",
        "words": s.words or "",
        "after": {"kind": s.after_kind, "id": s.after_id, "name": after.name if after is not None else ""} if s.trigger == "run" else None,
        "task": s.task,
        "output": s.output if s.output in scheduler.OUTPUTS else "own",
        "when": scheduler.when_words(s, known),
        "status": _status(s.enabled, proposals.is_new(db, "schedule", s.id)),
    }
    waiting = proposals.pending_edit(db, "schedule", s.id)
    if waiting is not None:
        data["waitingChange"] = proposals.payload_of(waiting)
    return data


def _app_def(app: dict[str, Any], *, page: str | None = None, status: str = "on") -> dict[str, Any]:
    data = {"id": app["id"], "name": app["name"], "kind": app["kind"], "description": app.get("description") or "", "status": status}
    if page is not None:
        data["page"] = page
    return data


def _proposed_app_def(p: Any, *, page: bool) -> dict[str, Any]:
    payload = proposals.payload_of(p)
    data = {"id": proposals.PROPOSED_ID + p.id, "name": payload.get("name") or p.name, "kind": payload.get("kind") or "custom",
            "description": payload.get("description") or "", "status": "proposed by Claude: made when the person adds it in Athena Lite"}
    if page:
        data["page"] = payload.get("page") or ""
    return data


# Checking what Claude sends.


def _text(args: dict[str, Any], key: str, *, limit: int, required: bool = False, what: str = "") -> str | None:
    if key not in args or args[key] is None:
        if required:
            raise BadRequest(f"Give {what or key}.")
        return None
    if not isinstance(args[key], str):
        raise BadRequest(f"{key} is text.")
    value = args[key]
    if required and not value.strip():
        raise BadRequest(f"Give {what or key}.")
    return value[:limit]


def _only(args: dict[str, Any], allowed: tuple[str, ...]) -> None:
    extra = sorted(k for k in args if k not in allowed)
    if extra:
        raise BadRequest(f"Unknown field{'s' if len(extra) > 1 else ''}: {', '.join(extra)[:200]}. It takes {', '.join(allowed)}.")


AGENT_FIELDS = ("name", "description", "instructions", "abilities", "mode", "output")


def _agent_payload(db: Session, args: dict[str, Any], *, base_abilities: dict[str, bool]) -> dict[str, Any]:
    from src import agents

    payload: dict[str, Any] = {}
    name = _text(args, "name", limit=agents.NAME_LIMIT)
    if name is not None:
        if not name.strip():
            raise BadRequest("Give the agent a name.")
        payload["name"] = name.strip()
    for key, limit in (("description", agents.DESCRIPTION_LIMIT), ("instructions", agents.INSTRUCTIONS_LIMIT)):
        value = _text(args, key, limit=limit)
        if value is not None:
            payload[key] = value.strip() if key == "description" else value
    if "abilities" in args:
        given = args["abilities"]
        if not isinstance(given, dict):
            raise BadRequest("abilities is an object of true or false values.")
        unknown = sorted(k for k in given if k not in agents.KEYS)
        if unknown:
            raise BadRequest(f"Unknown abilities: {', '.join(unknown)[:200]}. They are {', '.join(agents.KEYS)}.")
        payload["abilities"] = agents.clean_abilities({**base_abilities, **{k: bool(v) for k, v in given.items()}})
    if "mode" in args:
        if args["mode"] not in agents.MODES:
            raise BadRequest("mode is auto or ask.")
        payload["mode"] = args["mode"]
    if "output" in args:
        raw = args["output"]
        if not isinstance(raw, dict) or raw.get("kind") not in agents.OUTPUTS:
            raise BadRequest("output is {kind: none, note or draft, folder}.")
        payload["output"] = json.loads(agents._clean_output({"kind": raw["kind"], **({"folder": raw["folder"]} if raw.get("folder") else {})}))
    return payload


def _workflow_payload(args: dict[str, Any]) -> dict[str, Any]:
    from src import workflows

    payload: dict[str, Any] = {}
    name = _text(args, "name", limit=workflows.NAME_LIMIT)
    if name is not None:
        if not " ".join(name.split()):
            raise BadRequest("Give the workflow a name.")
        payload["name"] = " ".join(name.split())
    description = _text(args, "description", limit=workflows.DESCRIPTION_LIMIT)
    if description is not None:
        payload["description"] = description.strip()
    if "graph" in args:
        payload["graph"] = workflows.validate(args["graph"])
    return payload


SCHEDULE_FIELDS = ("name", "target", "trigger", "cron", "words", "after", "task", "output")


def _schedule_payload(args: dict[str, Any]) -> dict[str, Any]:
    payload = {k: args[k] for k in SCHEDULE_FIELDS if k in args and args[k] is not None}
    for key in ("name", "trigger", "cron", "words", "task", "output"):
        if key in payload and payload[key] is not None and not isinstance(payload[key], str):
            raise BadRequest(f"{key} is text.")
    return payload


def _app_payload(args: dict[str, Any], *, creating: bool) -> tuple[dict[str, Any], list[str]]:
    from src import apppage, apps

    payload: dict[str, Any] = {}
    notes: list[str] = []
    name = _text(args, "name", limit=apps.MAX_NAME, required=creating, what="the app a name")
    if name is not None:
        apps.clean_name(name)
        payload["name"] = name.strip()
    description = _text(args, "description", limit=apps.MAX_DESCRIPTION)
    if description is not None:
        payload["description"] = description.strip()
    template = args.get("template")
    if template is not None:
        if not creating or template not in apps.KINDS or template == "custom":
            raise BadRequest("template is one of " + ", ".join(k for k in apps.KINDS if k != "custom") + ".")
        if args.get("page"):
            raise BadRequest("Give a page or a template, not both.")
        payload.update(kind=template, page=apppage.template(template))
    elif "page" in args:
        page = _text(args, "page", limit=apppage.MAX_PAGE_CHARS + 1, required=True, what="the page")
        html, notes = apppage.clean_page(page or "")
        payload["page"] = html
        if creating:
            payload["kind"] = "custom"
    elif creating:
        raise BadRequest("Give the page, or a template to start from.")
    return payload, notes


def _need_change(payload: dict[str, Any]) -> None:
    if not payload:
        raise BadRequest("Give at least one field to change.")


def _get(db: Session, model: Any, args: dict[str, Any], word: str) -> Any:
    item_id = args.get("id")
    item = db.get(model, item_id) if isinstance(item_id, str) and item_id else None
    if item is None:
        raise NotFound(f"There is no {word} with that id. list_{word}s gives the ids.")
    return item


def _vault(db: Session) -> Path:
    from src import apps

    raw = get_pref(db, "vaultPath")
    if not raw or not Path(raw).is_dir():
        raise BadRequest("Athena Lite has no Vault yet, so it has no apps. The person chooses one in Settings, General.")
    return apps.vault_root(raw)


# Each tool: (db, arguments) -> what Claude reads.


def list_agents(db: Session, args: dict[str, Any]) -> Any:
    _only(args, ())
    new = proposals.pending_ids(db, "agent")
    rows = sorted(db.scalars(select(Agent)), key=lambda a: a.name.lower())
    return {"agents": [{"id": a.id, "name": a.name, "description": a.description or "", "status": _status(a.enabled, a.id in new)} for a in rows]}


def read_agent(db: Session, args: dict[str, Any]) -> Any:
    _only(args, ("id",))
    return _agent_def(db, _get(db, Agent, args, "agent"))


def create_agent(db: Session, args: dict[str, Any]) -> Any:
    from src import agents

    _only(args, AGENT_FIELDS)
    if not isinstance(args.get("name"), str) or not args["name"].strip():
        raise BadRequest("Give the agent a name.")
    payload = _agent_payload(db, args, base_abilities=agents.clean_abilities(agents.DEFAULT_ABILITIES))
    agent = agents.create(db, {**payload, "enabled": False})
    proposals.propose_create(db, "agent", agent.id, agent.name)
    return {"agent": _agent_def(db, agent), "note": NEW_WAITS}


def edit_agent(db: Session, args: dict[str, Any]) -> Any:
    from src import agents

    _only(args, ("id", *AGENT_FIELDS))
    agent = _get(db, Agent, args, "agent")
    waiting = proposals.pending_edit(db, "agent", agent.id)
    base = (proposals.payload_of(waiting).get("abilities") if waiting is not None else None) or agents.abilities_of(agent)
    payload = _agent_payload(db, {k: v for k, v in args.items() if k != "id"}, base_abilities=base)
    _need_change(payload)
    if proposals.is_new(db, "agent", agent.id):
        agents.update(db, agent, payload)
        proposals.touch(db, "agent", agent.id, agent.name)
        return {"agent": _agent_def(db, agent), "note": NEW_STILL}
    proposals.propose_edit(db, "agent", agent.id, agent.name, payload)
    return {"agent": _agent_def(db, agent), "note": EDIT_WAITS.format(word="agent")}


def list_workflows(db: Session, args: dict[str, Any]) -> Any:
    from src import workflows

    _only(args, ())
    new = proposals.pending_ids(db, "workflow")
    rows = sorted(db.scalars(select(Workflow)), key=lambda f: f.name.lower())
    return {"workflows": [{"id": f.id, "name": f.name, "description": f.description or "", "steps": len(workflows.graph_of(f)["nodes"]),
                           "status": _status(f.enabled, f.id in new)} for f in rows]}


def read_workflow(db: Session, args: dict[str, Any]) -> Any:
    _only(args, ("id",))
    return _workflow_def(db, _get(db, Workflow, args, "workflow"))


def create_workflow(db: Session, args: dict[str, Any]) -> Any:
    from src import workflows

    _only(args, ("name", "description", "graph"))
    if not isinstance(args.get("name"), str) or not args["name"].strip():
        raise BadRequest("Give the workflow a name.")
    payload = _workflow_payload(args)
    flow = workflows.create(db, {**payload, "enabled": False})
    proposals.propose_create(db, "workflow", flow.id, flow.name)
    return {"workflow": _workflow_def(db, flow), "note": NEW_WAITS}


def edit_workflow(db: Session, args: dict[str, Any]) -> Any:
    from src import workflows

    _only(args, ("id", "name", "description", "graph"))
    flow = _get(db, Workflow, args, "workflow")
    payload = _workflow_payload({k: v for k, v in args.items() if k != "id"})
    _need_change(payload)
    if proposals.is_new(db, "workflow", flow.id):
        workflows.update(db, flow, payload)
        proposals.touch(db, "workflow", flow.id, flow.name)
        return {"workflow": _workflow_def(db, flow), "note": NEW_STILL}
    proposals.propose_edit(db, "workflow", flow.id, flow.name, payload)
    return {"workflow": _workflow_def(db, flow), "note": EDIT_WAITS.format(word="workflow")}


def list_schedules(db: Session, args: dict[str, Any]) -> Any:
    from src import scheduler

    _only(args, ())
    known = scheduler.known_targets(db)
    new = proposals.pending_ids(db, "schedule")
    rows = []
    for s in db.scalars(select(Schedule)):
        target = known.get((s.target_kind, s.target_id))
        rows.append({"id": s.id, "name": s.name or (target.name if target is not None else ""),
                     "runs": {"kind": s.target_kind, "id": s.target_id, "name": target.name if target is not None else ""},
                     "when": scheduler.when_words(s, known), "status": _status(s.enabled, s.id in new)})
    rows.sort(key=lambda r: r["name"].lower())
    return {"schedules": rows}


def read_schedule(db: Session, args: dict[str, Any]) -> Any:
    _only(args, ("id",))
    return _schedule_def(db, _get(db, Schedule, args, "schedule"))


def create_schedule(db: Session, args: dict[str, Any]) -> Any:
    from src import scheduler

    _only(args, SCHEDULE_FIELDS)
    s = scheduler.create(db, {**_schedule_payload(args), "enabled": False})
    proposals.propose_create(db, "schedule", s.id, s.name or scheduler.to_dict(s, scheduler.known_targets(db), now=now_ms())["name"])
    return {"schedule": _schedule_def(db, s), "note": NEW_WAITS}


def edit_schedule(db: Session, args: dict[str, Any]) -> Any:
    from src import scheduler

    _only(args, ("id", *SCHEDULE_FIELDS))
    s = _get(db, Schedule, args, "schedule")
    payload = _schedule_payload(args)
    _need_change(payload)
    name = scheduler.to_dict(s, scheduler.known_targets(db), now=now_ms())["name"]
    if proposals.is_new(db, "schedule", s.id):
        scheduler.update(db, s, payload)
        proposals.touch(db, "schedule", s.id, s.name or name)
        return {"schedule": _schedule_def(db, s), "note": NEW_STILL}
    waiting = proposals.pending_edit(db, "schedule", s.id)
    merged = {**(proposals.payload_of(waiting) if waiting is not None else {}), **payload}
    # Checked against the schedule as it is, on a copy: the live one does not change.
    proposals._schedule_after(db, s, merged)
    proposals.propose_edit(db, "schedule", s.id, name, payload)
    return {"schedule": _schedule_def(db, s), "note": EDIT_WAITS.format(word="schedule")}


def list_apps(db: Session, args: dict[str, Any]) -> Any:
    from src import apps

    _only(args, ())
    raw = get_pref(db, "vaultPath")
    made = apps.list_apps(apps.vault_root(raw)) if raw and Path(raw).is_dir() else []
    rows = [_app_def(a) for a in made] + [_proposed_app_def(p, page=False) for p in proposals.proposed_apps(db)]
    return {"apps": rows}


def read_app(db: Session, args: dict[str, Any]) -> Any:
    from src import apps

    _only(args, ("id",))
    app_id = args.get("id") if isinstance(args.get("id"), str) else ""
    waiting_new = proposals.proposed_app(db, app_id)
    if waiting_new is not None:
        return _proposed_app_def(waiting_new, page=True)
    app = apps.get_app(_vault(db), app_id)
    data = _app_def(app, page=app["html"])
    waiting = proposals.pending_edit(db, "app", app["id"])
    if waiting is not None:
        data["waitingChange"] = proposals.payload_of(waiting)
    return data


def create_app(db: Session, args: dict[str, Any]) -> Any:
    _only(args, ("name", "description", "page", "template"))
    _vault(db)
    payload, notes = _app_payload(args, creating=True)
    p = proposals.propose_create(db, "app", None, payload["name"], payload)
    out: dict[str, Any] = {"app": _proposed_app_def(p, page=False),
                           "note": "The app is made when the person adds it under Needs you in Athena Lite. Until then edit_app and "
                                   "read_app take this id."}
    if notes:
        out["changed"] = notes
    return out


def edit_app(db: Session, args: dict[str, Any]) -> Any:
    from src import apps

    _only(args, ("id", "name", "description", "page"))
    app_id = args.get("id") if isinstance(args.get("id"), str) else ""
    payload, notes = _app_payload({k: v for k, v in args.items() if k != "id"}, creating=False)
    _need_change(payload)
    waiting_new = proposals.proposed_app(db, app_id)
    if waiting_new is not None:
        proposals.update_new_app(db, waiting_new, payload)
        out: dict[str, Any] = {"app": _proposed_app_def(waiting_new, page=False), "note": NEW_APP_STILL}
    else:
        app = apps.get_app(_vault(db), app_id)
        proposals.propose_edit(db, "app", app["id"], app["name"], payload)
        out = {"app": _app_def(app), "note": EDIT_WAITS.format(word="app")}
    if notes:
        out["changed"] = notes
    return out


HANDLERS = {
    "list_agents": list_agents, "read_agent": read_agent, "create_agent": create_agent, "edit_agent": edit_agent,
    "list_workflows": list_workflows, "read_workflow": read_workflow, "create_workflow": create_workflow, "edit_workflow": edit_workflow,
    "list_schedules": list_schedules, "read_schedule": read_schedule, "create_schedule": create_schedule, "edit_schedule": edit_schedule,
    "list_apps": list_apps, "read_app": read_app, "create_app": create_app, "edit_app": edit_app,
}


# JSON-RPC.


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _result_text(value: Any, *, error: bool = False) -> dict[str, Any]:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def call_tool(db: Session, name: str, arguments: Any) -> dict[str, Any]:
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _result_text("The arguments come as an object.", error=True)
    try:
        return _result_text(HANDLERS[name](db, arguments))
    except AthenaError as exc:
        db.rollback()
        return _result_text(exc.message, error=True)
    except Exception as exc:  # noqa: BLE001  Claude reads what failed, never a trace
        db.rollback()
        log.warning("claude tool %s failed: %s", name, exc.__class__.__name__)
        return _result_text(f"Something went wrong in Athena Lite ({exc.__class__.__name__}).", error=True)


def answer(db: Session, message: Any) -> dict[str, Any] | None:
    """One JSON-RPC message in, its answer out (None for a notification)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        msg_id = message.get("id") if isinstance(message, dict) else None
        if isinstance(message, dict) and "method" not in message and ("result" in message or "error" in message):
            return None  # an answer to something we never asked: ignore it
        return _error(msg_id, -32600, "That is not a JSON-RPC 2.0 request.")
    method = message["method"]
    if "id" not in message:
        return None
    msg_id = message["id"]
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method == "initialize":
        note(db, "initialize", True)
        wanted = str(params.get("protocolVersion") or "")
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": wanted if wanted in VERSIONS else VERSIONS[1],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": config.APP_NAME, "version": config.VERSION},
            "instructions": instructions(),
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        note(db, "tools/list", True)
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools()}}
    if method == "tools/call":
        name = params.get("name")
        if name not in HANDLERS:
            note(db, "(unknown tool)", False)
            return _error(msg_id, -32602, "Unknown tool. tools/list gives the tools.")
        result = call_tool(db, name, params.get("arguments"))
        note(db, name, not result["isError"])
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    note(db, "(other)", False)
    return _error(msg_id, -32601, "Athena Lite does not offer that.")


def handle(db: Session, raw: bytes, authorization: str | None) -> tuple[int, Any]:
    """`(HTTP status, JSON body or None)` for one POST to /mcp."""
    if not is_on(db):
        note(db, "(turned off)", False)
        return 403, _error(None, -32001, OFF_MESSAGE)
    if not key_ok(authorization):
        note(db, "(wrong key)", False)
        return 401, _error(None, -32001, KEY_MESSAGE)
    if len(raw) > MAX_BODY:
        return 413, _error(None, -32600, "That message is too large.")
    try:
        message = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return 400, _error(None, -32700, "That is not JSON.")
    if isinstance(message, list):
        if not message or len(message) > 50:
            return 400, _error(None, -32600, "A batch holds 1 to 50 messages.")
        answers = [a for a in (answer(db, m) for m in message) if a is not None]
        return (200, answers) if answers else (202, None)
    reply = answer(db, message)
    return (200, reply) if reply is not None else (202, None)
