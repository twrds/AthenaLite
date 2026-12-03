"""What Claude Desktop makes or changes, waiting for the person.

Claude (through src/claudeserver.py) never changes anything that can run:

- A new agent, workflow or schedule is made at once, switched off, with a
  pending `create` proposal. It shows under Needs you on Home and as
  "Proposed by Claude" in the library. Turn on switches it on; Keep off
  leaves it off and puts the card away. Switching it on anywhere else (the
  library, the schedule card) counts as turning it on; deleting it ends the
  proposal.
- A change to an existing one is kept here as an `edit` proposal and the
  live item stays as it is until the person presses Apply. A second change
  to the same item is merged into the waiting one.
- An app is only made when the person presses Add, and a change to an app's
  page becomes a new version (so Undo works) only when they press Apply.

`views()` gives each proposal in words for the page: a summary of a new item,
or the fields an edit changes with how they read now and after.
"""

from __future__ import annotations

import difflib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import Agent, ClaudeProposal, Schedule, Workflow, get_pref, now_ms
from core.exceptions import BadRequest, NotFound

KINDS = ("agent", "workflow", "schedule", "app")
WORDS = {"agent": "agent", "workflow": "workflow", "schedule": "schedule", "app": "app"}
LABELS = {"agent": "Agent", "workflow": "Workflow", "schedule": "Schedule", "app": "App"}
#: Proposals that may wait at once. Claude is told to wait for the person beyond this.
PENDING_LIMIT = 100
#: Characters of a long text a card shows; the page clamps it further.
TEXT_LIMIT = 4_000
PROPOSED_ID = "proposed:"


def _model(kind: str) -> Any:
    return {"agent": Agent, "workflow": Workflow, "schedule": Schedule}[kind]


def payload_of(p: ClaudeProposal) -> dict[str, Any]:
    raw = ClaudeProposal.loads(p.payload_json, {})
    return raw if isinstance(raw, dict) else {}


def _settle(db: Session) -> None:
    """A new item switched on elsewhere was turned on; one deleted is gone."""
    changed = False
    for p in db.scalars(select(ClaudeProposal).where(ClaudeProposal.status == "pending", ClaudeProposal.kind != "app")):
        item = db.get(_model(p.kind), p.target_id or "")
        if item is None:
            p.status, p.resolved_at, changed = "discarded", now_ms(), True
        elif p.action == "create" and item.enabled is not False:
            p.status, p.resolved_at, changed = "applied", now_ms(), True
    if changed:
        db.commit()


def pending(db: Session) -> list[ClaudeProposal]:
    _settle(db)
    return list(db.scalars(select(ClaudeProposal).where(ClaudeProposal.status == "pending").order_by(ClaudeProposal.created_at)))


def pending_ids(db: Session, kind: str) -> set[str]:
    """Items made by Claude that wait to be turned on."""
    rows = db.scalars(select(ClaudeProposal.target_id).where(ClaudeProposal.status == "pending", ClaudeProposal.kind == kind,
                                                             ClaudeProposal.action == "create"))
    return {r for r in rows if r}


def is_new(db: Session, kind: str, target_id: str) -> bool:
    return target_id in pending_ids(db, kind)


def pending_edit(db: Session, kind: str, target_id: str) -> ClaudeProposal | None:
    return db.scalar(select(ClaudeProposal).where(ClaudeProposal.status == "pending", ClaudeProposal.kind == kind,
                                                  ClaudeProposal.action == "edit", ClaudeProposal.target_id == target_id).limit(1))


def proposed_app(db: Session, app_id: str) -> ClaudeProposal | None:
    """A new app that waits, by the id Claude was given ("proposed:<id>")."""
    if not str(app_id or "").startswith(PROPOSED_ID):
        return None
    p = db.get(ClaudeProposal, str(app_id)[len(PROPOSED_ID):])
    if p is None or p.kind != "app" or p.action != "create" or p.status != "pending":
        raise NotFound("That app does not exist.")
    return p


def proposed_apps(db: Session) -> list[ClaudeProposal]:
    return [p for p in pending(db) if p.kind == "app" and p.action == "create"]


def _room(db: Session) -> None:
    count = len(list(db.scalars(select(ClaudeProposal.id).where(ClaudeProposal.status == "pending"))))
    if count >= PENDING_LIMIT:
        raise BadRequest(f"{PENDING_LIMIT} changes already wait for the person. Ask them to look at Needs you in Project Athena first.")


def propose_create(db: Session, kind: str, target_id: str | None, name: str, payload: dict[str, Any] | None = None) -> ClaudeProposal:
    if kind not in KINDS:
        raise BadRequest("Unknown kind.")
    _room(db)
    stamp = now_ms()
    p = ClaudeProposal(kind=kind, action="create", target_id=target_id, name=str(name or "")[:120], payload_json=ClaudeProposal.dumps(payload or {}),
                       status="pending", created_at=stamp, updated_at=stamp)
    db.add(p)
    db.commit()
    return p


def propose_edit(db: Session, kind: str, target_id: str, name: str, payload: dict[str, Any]) -> ClaudeProposal:
    """Keep a change for the person. A change already waiting for the same item takes the new fields."""
    stamp = now_ms()
    existing = pending_edit(db, kind, target_id)
    if existing is not None:
        existing.payload_json = ClaudeProposal.dumps({**payload_of(existing), **payload})
        existing.name = str(name or existing.name)[:120]
        existing.updated_at = stamp
        db.commit()
        return existing
    _room(db)
    p = ClaudeProposal(kind=kind, action="edit", target_id=target_id, name=str(name or "")[:120], payload_json=ClaudeProposal.dumps(payload),
                       status="pending", created_at=stamp, updated_at=stamp)
    db.add(p)
    db.commit()
    return p


def update_new_app(db: Session, p: ClaudeProposal, payload: dict[str, Any]) -> ClaudeProposal:
    p.payload_json = ClaudeProposal.dumps({**payload_of(p), **payload})
    p.name = str(payload_of(p).get("name") or p.name)[:120]
    p.updated_at = now_ms()
    db.commit()
    return p


def touch(db: Session, kind: str, target_id: str, name: str) -> None:
    """A new item Claude changed again before it was turned on."""
    for p in db.scalars(select(ClaudeProposal).where(ClaudeProposal.status == "pending", ClaudeProposal.kind == kind,
                                                     ClaudeProposal.action == "create", ClaudeProposal.target_id == target_id)):
        p.name = str(name or p.name)[:120]
        p.updated_at = now_ms()
    db.commit()


def get(db: Session, proposal_id: str) -> ClaudeProposal:
    p = db.get(ClaudeProposal, str(proposal_id or ""))
    if p is None or p.status != "pending":
        raise NotFound("That change is not waiting any more.")
    return p


def _vault(db: Session):
    from src import apps

    return apps.vault_root(get_pref(db, "vaultPath"))


def _apps_changed(app_id: str, change: str, rel: str | None = None) -> None:
    from src import live, vaultservice

    if rel:
        try:
            vaultservice.touch(rel)
        except Exception:  # noqa: BLE001  the graph catches up on its own
            pass
    live.publish("apps", {"app": app_id, "change": change, "client": ""})


def apply(db: Session, proposal_id: str) -> dict[str, Any]:
    """Turn on a new item, add a new app, or apply a change. What it led to."""
    from src import agents, apps, scheduler, workflows

    p = get(db, proposal_id)
    payload = payload_of(p)
    out: dict[str, Any] = {"kind": p.kind, "action": p.action}
    if p.kind == "app":
        vault = _vault(db)
        if p.action == "create":
            made = apps.create_app(vault, payload.get("name") or p.name or "New app", payload.get("kind") or "custom", str(payload.get("page") or ""),
                                   description=str(payload.get("description") or ""))
            out["id"] = made["id"]
            _apps_changed(made["id"], "created", f"{made['folder']}/{apps.PAGE}")
        else:
            app_id = p.target_id or ""
            apps.get_app(vault, app_id)
            if "page" in payload:
                apps.set_page(vault, app_id, str(payload["page"]), note="Before Claude's change")
            changes = {k: payload[k] for k in ("name", "description") if k in payload}
            if changes:
                app_id = apps.update_app(vault, app_id, changes)["id"]
            out["id"] = app_id
            _apps_changed(app_id, "changed", f"{apps.APPS}/{app_id}/{apps.PAGE}")
    else:
        item = db.get(_model(p.kind), p.target_id or "")
        if item is None:
            raise NotFound(f"That {WORDS[p.kind]} was deleted. Discard this instead.")
        if p.action == "create":
            change = {"enabled": True}
        else:
            change = {k: v for k, v in payload.items() if k not in ("enabled", "starred")}
        if p.kind == "agent":
            agents.update(db, item, change)
        elif p.kind == "workflow":
            workflows.update(db, item, change)
        else:
            scheduler.update(db, item, change)
        out["id"] = item.id
    p.status = "applied"
    p.resolved_at = now_ms()
    db.commit()
    return out


def discard(db: Session, proposal_id: str) -> dict[str, Any]:
    """Keep a new item off (it stays, off), or drop a change or a new app."""
    p = get(db, proposal_id)
    p.status = "discarded"
    p.resolved_at = now_ms()
    db.commit()
    return {"kind": p.kind, "action": p.action, "id": p.target_id or ""}


# How a proposal reads on the page.


def _clip(text: Any) -> str:
    value = str(text or "")
    return value if len(value) <= TEXT_LIMIT else value[:TEXT_LIMIT] + "..."


MODE_WORDS = {"auto": "Auto: works without asking, except for important steps", "ask": "Ask first: asks before changing anything"}


def _agent_fields(db: Session, agent: Agent) -> list[tuple[str, str]]:
    from src import agents

    names = agents.services(db).get("connectionNames") or {}
    return [
        ("Name", agent.name or ""),
        ("Does", agent.description or ""),
        ("Instructions", _clip(agent.instructions)),
        ("Can use", "\n".join(agents.uses(agent, connection_names=names))),
        ("Mode", MODE_WORDS.get(agents.mode_of(agent), "")),
        ("Results", agents.result_words(agent)),
    ]


def _agent_after(agent: Agent, payload: dict[str, Any]) -> Agent:
    from src import agents

    copy = Agent(name=agent.name, description=agent.description, instructions=agent.instructions, model_json=agent.model_json,
                 abilities_json=agent.abilities_json, mode=agent.mode, folders_json=agent.folders_json, output_json=agent.output_json,
                 connections_json=agent.connections_json, enabled=agent.enabled)
    for key in ("name", "description", "instructions", "mode"):
        if key in payload:
            setattr(copy, key, payload[key])
    if "abilities" in payload:
        copy.abilities_json = json.dumps(agents.clean_abilities(payload["abilities"]))
    if "output" in payload:
        # Recipients are never set by Claude: the agent keeps its own.
        kept = agents.output_of(agent)
        copy.output_json = json.dumps({**payload["output"], **({"to": kept["to"]} if kept["to"] else {})})
    return copy


def _graph_lines(db: Session, graph: dict[str, Any]) -> tuple[str, str, str]:
    """(steps, links, Python code) in words."""
    from src import workflows

    names = {a.id: a.name for a in db.scalars(select(Agent))}
    label = lambda node_id: workflows.label_of(graph, node_id, names)  # noqa: E731
    try:
        ordered = workflows.order(graph)
    except Exception:  # noqa: BLE001  an odd graph still reads
        ordered = [n["id"] for n in graph.get("nodes") or []]
    by_id = {n["id"]: n for n in graph.get("nodes") or []}
    steps, code = [], []
    for number, node_id in enumerate(ordered, start=1):
        node = by_id.get(node_id) or {}
        if node.get("kind") == "python":
            lines = len(str(node.get("code") or "").splitlines())
            steps.append(f"{number}. {label(node_id)}: Python, {lines} line{'' if lines == 1 else 's'}")
            code.append(f"{label(node_id)}:\n{node.get('code') or ''}")
        else:
            agent = names.get(node.get("agentId") or "") or "no agent yet"
            prompt = " ".join(str(node.get("prompt") or "").split())
            steps.append(f"{number}. {label(node_id)} ({agent}): {prompt[:300]}")
    links = []
    for e in graph.get("edges") or []:
        line = f"{label(e['from'])} then {label(e['to'])}"
        when = e.get("when") or {}
        if when.get("otherwise"):
            line += ", otherwise"
        elif "ok" in when:
            line += ", when it succeeds" if when["ok"] else ", when it fails"
        elif when.get("field"):
            line += f", only when {when['field']} is {when.get('is')}"
        links.append(line)
    for back in graph.get("sendBack") or []:
        links.append(f"{label(back['node'])} can send work back to {label(back['to'])}, at most {back['times']} times")
    for pick in graph.get("picks") or []:
        links.append(f"{label(pick['by'])} picks one of {', '.join(label(n) for n in pick['nodes'])}")
    each = graph.get("forEach")
    if each:
        links.append(f"For each task {label(each['list'])} lists: {', '.join(label(n) for n in each['nodes'])}")
    return "\n".join(steps), "\n".join(links), _clip("\n\n".join(code))


def _workflow_fields(db: Session, name: str, description: str, graph: dict[str, Any]) -> list[tuple[str, str]]:
    steps, links, code = _graph_lines(db, graph)
    return [("Name", name), ("Does", description), ("Steps", steps), ("Links", links), ("Python", code)]


def _schedule_fields(db: Session, s: Schedule) -> list[tuple[str, str]]:
    from src import scheduler

    known = scheduler.known_targets(db)
    target = known.get((s.target_kind, s.target_id))
    runs = f"{target.name if target is not None else 'A deleted ' + s.target_kind} ({s.target_kind})"
    return [
        ("Name", s.name or ""),
        ("Runs", runs),
        ("When", scheduler.when_words(s, known)),
        ("Works on", _clip(s.task)),
        ("Results", "A note in the Vault" if s.output == "note" else "As the agent or workflow says"),
    ]


def _schedule_after(db: Session, s: Schedule, payload: dict[str, Any]) -> Schedule:
    from src import scheduler

    copy = Schedule(**{c.name: getattr(s, c.name) for c in Schedule.__table__.columns if c.name != "id"})
    scheduler._apply(db, copy, payload, now=now_ms())
    return copy


def _page_words(html: str) -> str:
    lines = len(str(html or "").splitlines())
    size = len(str(html or "").encode("utf-8"))
    return f"{lines} line{'' if lines == 1 else 's'}, {max(1, round(size / 1024))} KB"


def _page_change(before: str, after: str) -> str:
    added = removed = 0
    for line in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return f"{added} line{'' if added == 1 else 's'} added, {removed} taken out"


def _summary(fields: list[tuple[str, str]]) -> list[dict[str, str]]:
    """A new item in words. Its name is in the card's title already."""
    return [{"label": label, "value": value} for label, value in fields if label != "Name" and str(value or "").strip()]


def _changes(before: list[tuple[str, str]], after: list[tuple[str, str]]) -> list[dict[str, str]]:
    now = dict(before)
    return [{"label": label, "before": now.get(label, ""), "after": value} for label, value in after if now.get(label, "") != value]


def view(db: Session, p: ClaudeProposal) -> dict[str, Any]:
    from src import apps, workflows

    payload = payload_of(p)
    word = WORDS.get(p.kind, "item")
    out: dict[str, Any] = {"id": p.id, "kind": p.kind, "action": p.action, "kindLabel": LABELS.get(p.kind, "Item"), "name": p.name,
                           "at": p.updated_at or p.created_at, "targetId": p.target_id or "", "summary": [], "changes": [], "notes": [],
                           "gone": False, "link": ""}
    if p.kind == "app":
        out["title"] = f"Add the app {p.name}?" if p.action == "create" else f"Change the app {p.name}?"
        if p.action == "create":
            kind = payload.get("kind") or "custom"
            page = str(payload.get("page") or "")
            out["summary"] = _summary([("Does", payload.get("description") or ""), ("Kind", apps.KIND_LABELS.get(kind, "Made with AI")),
                                       ("Page", f"The {apps.KIND_LABELS[kind]} template" if kind != "custom" else _page_words(page))])
            return out
        try:
            current = apps.get_app(_vault(db), p.target_id or "")
        except (BadRequest, NotFound):
            out.update(gone=True, notes=["That app was deleted or renamed, so this can only be discarded."])
            return out
        out["link"] = f"#/apps/{p.target_id}"
        before = [("Name", current["name"]), ("Does", current["description"])]
        after = [("Name", payload.get("name", current["name"])), ("Does", payload.get("description", current["description"]))]
        out["changes"] = _changes(before, after)
        if "page" in payload and payload["page"] != current["html"]:
            out["changes"].append({"label": "Page", "before": _page_words(current["html"]),
                                   "after": f"{_page_words(payload['page'])} ({_page_change(current['html'], payload['page'])})"})
            out["notes"].append("The page it replaces is kept, so Undo in the app puts it back.")
        if not out["changes"]:
            out["notes"].append("This changes nothing.")
        return out

    item = db.get(_model(p.kind), p.target_id or "")
    out["title"] = f"Turn on the {word} {p.name}?" if p.action == "create" else f"Change the {word} {p.name}?"
    if item is None:
        out.update(gone=True, notes=[f"That {word} was deleted, so this can only be discarded."])
        return out
    out["name"] = item.name or p.name
    if p.kind == "agent":
        out["link"] = f"#/agents/{item.id}"
        if p.action == "create":
            out["summary"] = _summary(_agent_fields(db, item))
        else:
            out["changes"] = _changes(_agent_fields(db, item), _agent_fields(db, _agent_after(item, payload)))
    elif p.kind == "workflow":
        out["link"] = f"#/agents/workflows/{item.id}"
        graph = workflows.graph_of(item)
        if p.action == "create":
            out["summary"] = _summary(_workflow_fields(db, item.name, item.description or "", graph))
            problems = workflows.problems(graph, workflows.agents_by_id(db))
            out["notes"] = [f"Before it can run: {x['text']}" for x in problems[:4]]
        else:
            after_graph = payload.get("graph", graph)
            out["changes"] = _changes(_workflow_fields(db, item.name, item.description or "", graph),
                                      _workflow_fields(db, payload.get("name", item.name), payload.get("description", item.description or ""), after_graph))
            problems = workflows.problems(after_graph, workflows.agents_by_id(db))
            out["notes"] = [f"After the change, before it can run: {x['text']}" for x in problems[:4]]
    else:
        if p.action == "create":
            out["summary"] = _summary(_schedule_fields(db, item))
            target = db.get(Agent if item.target_kind == "agent" else Workflow, item.target_id)
            if target is not None and target.enabled is False:
                out["notes"] = [f"{target.name} is off, so nothing runs until it is on too."]
        else:
            try:
                after = _schedule_after(db, item, payload)
            except (BadRequest, NotFound) as exc:
                out["notes"] = [f"This change no longer fits: {exc.message}"]
                after = item
            out["changes"] = _changes(_schedule_fields(db, item), _schedule_fields(db, after))
    if p.action == "edit" and not out["changes"] and not out["notes"]:
        out["notes"].append("This changes nothing.")
    return out


def views(db: Session) -> list[dict[str, Any]]:
    return [view(db, p) for p in pending(db)]
