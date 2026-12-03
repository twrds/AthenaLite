"""Chat's tools in areas that open on demand.

Every tool definition goes with every request, and a model's room is shared
with the chat itself: all of chat's tools came to about 9,000 tokens before
the person had typed a word, more with each connection. So a chat carries a
core set (files, web, Python, skills, memory) and the rest waits in areas:

    documents   making and changing Word, Excel and PowerPoint files, the trash
    notes       the person's notes and how they link
    mail        searching, reading, drafting and sending email
    calendar    reading and changing the calendar
    apps        the app builder
    downloads   saving a file from a link (only while the web is on)
    docker      building and testing code in a container (only while Docker answers)
    each connection the person added, on its own

An area opens for the rest of the chat in three ways: the message has one of
its words (`wanted`), the model calls one of its tools by name (the chat
opens it first), or the model calls `open_tools`. Opened areas are kept on
the chat (`ChatSession.open_areas_json`), so the tool list only grows and a
server's prompt cache is rebuilt once per opening, not on every message.

Agent runs name their own tools (`ToolContext.allowed`) and get no areas.
The chat beside an app starts with the apps area open.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from src.chattools import TOOLS, Outcome, ToolContext, ToolError, _schema, tool

OPEN_TOOL = "open_tools"
CONNECTION = "connection:"


@dataclass(frozen=True)
class Area:
    key: str
    #: What the area holds, a few words for the door's description.
    note: str
    tools: tuple[str, ...]
    #: Words in a message that open it, matched whole and in lower case.
    words: tuple[str, ...]


AREAS: tuple[Area, ...] = (
    Area("documents", "make and change Word, Excel and PowerPoint files, move files to the trash",
         ("create_word", "edit_word", "create_spreadsheet", "edit_spreadsheet", "create_slides", "edit_slides", "move_to_trash"),
         ("word", "docx", "excel", "xlsx", "xlsm", "spreadsheet", "spreadsheets", "workbook", "workbooks", "powerpoint", "pptx",
          "slide", "slides", "deck", "presentation", "presentations", "trash", "delete")),
    Area("notes", "search, read and write the person's notes, and see how they link",
         ("notes_search", "note_read", "note_write", "note_links", "graph_query"),
         ("note", "notes", "obsidian", "backlink", "backlinks", "journal", "graph")),
    Area("mail", "search, read, draft and send email, read and save attachments",
         ("mail_search", "mail_read", "mail_read_attachment", "mail_save_attachments", "mail_draft", "mail_send"),
         ("mail", "mails", "email", "emails", "e-mail", "inbox", "unread", "reply", "replies")),
    Area("calendar", "read the calendar and add, change or delete events",
         ("calendar_agenda", "calendar_search", "calendar_add", "calendar_edit"),
         ("calendar", "calendars", "meeting", "meetings", "event", "events", "appointment", "appointments", "agenda",
          "schedule", "scheduled", "reschedule", "today", "tomorrow")),
    Area("apps", "build and change apps (small pages like a dashboard or a tracker) and read or save their records",
         ("app_list", "app_read", "app_write", "app_guide", "app_create", "app_page_read", "app_page_write", "app_page_edit",
          "app_data_write"),
         ("app", "apps", "dashboard", "dashboards", "tracker", "trackers", "widget", "widgets")),
    Area("downloads", "save a file from a link in the Vault", ("web_download",),
         ("download", "downloads", "downloading", "link", "links", "url", "urls")),
    Area("docker", "build and test code in a Docker container, on a project folder",
         ("docker_run",),
         ("docker", "container", "containers", "build", "builds", "compile", "npm", "pnpm", "yarn", "node", "pytest",
          "cargo", "make", "gradle", "maven", "tests", "unittest", "lint")),
)
BY_KEY = {area.key: area for area in AREAS}
_AREA_OF = {name: area.key for area in AREAS for name in area.tools}
_WORD = re.compile(r"[a-z0-9][a-z0-9_-]*")


# What is where.


def _connections(ctx: ToolContext) -> dict[str, dict[str, Any]]:
    """The connection areas: {key: {"name", "tools"}}, in the order they were added."""
    out: dict[str, dict[str, Any]] = {}
    for name, spec in ctx.extra.items():
        conn = spec.get("connection") or {}
        key = CONNECTION + str(conn.get("id") or name)
        out.setdefault(key, {"name": str(conn.get("name") or name), "tools": []})["tools"].append(name)
    return out


def area_of(name: str, ctx: ToolContext) -> str:
    """The area a tool is in, or "" for a core tool."""
    if name in _AREA_OF:
        return _AREA_OF[name]
    spec = ctx.extra.get(name)
    if spec is not None:
        return CONNECTION + str((spec.get("connection") or {}).get("id") or name)
    return ""


def available(ctx: ToolContext) -> list[str]:
    """The areas this chat can open: mail and calendar only once they are set up, downloads only with the web on."""
    keys = [a.key for a in AREAS if (a.key != "mail" or ctx.mail) and (a.key != "calendar" or ctx.calendar)
            and (a.key != "downloads" or ctx.web or ctx.download) and (a.key != "docker" or ctx.docker)]
    return keys + list(_connections(ctx))


def closed(ctx: ToolContext) -> list[str]:
    if ctx.areas is None:
        return []
    return [key for key in available(ctx) if key not in ctx.areas]


def label(key: str, ctx: ToolContext) -> str:
    return _connections(ctx).get(key, {}).get("name", key) if key.startswith(CONNECTION) else key


def offered(name: str, ctx: ToolContext) -> bool:
    """Whether a tool goes with this request. The door is added on its own (`door`)."""
    if name == OPEN_TOOL:
        return False
    if ctx.areas is None:
        return True
    area = area_of(name, ctx)
    return not area or area in ctx.areas


def door(ctx: ToolContext) -> dict[str, Any] | None:
    """`open_tools`, describing the closed areas, or None when nothing is closed."""
    shut = closed(ctx)
    if not shut or ctx.allowed is not None:
        return None
    connections = _connections(ctx)
    parts = [f"{key} ({BY_KEY[key].note})" for key in shut if key in BY_KEY]
    parts += [f"{connections[key]['name']} (the tools of that connection)" for key in shut if key in connections]
    return {
        "name": OPEN_TOOL,
        "description": ("Get tools that are put away until needed. They can be used from the next step and stay for the "
                        "rest of the chat. Calling one of them by name opens it too. Areas: " + "; ".join(parts) + "."),
        "parameters": _schema({"area": {"type": "string", "description": "The area, or several separated by commas: "
                                        + ", ".join(label(key, ctx) for key in shut) + "."}}, ["area"]),
    }


# Opening.


def wanted(text: str, ctx: ToolContext) -> set[str]:
    """The areas a message asks for: one of their words, a tool named outright, or a connection's name."""
    lowered = (text or "").lower()
    if not lowered.strip():
        return set()
    words = set(_WORD.findall(lowered))
    out: set[str] = set()
    for key in available(ctx):
        area = BY_KEY.get(key)
        if area is not None:
            if words & set(area.words) or words & set(area.tools):
                out.add(key)
            continue
        info = _connections(ctx)[key]
        name = info["name"].lower().strip()
        if (name and re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", lowered)) or words & set(info["tools"]):
            out.add(key)
    return out


def stored(raw: str | None) -> set[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return set()
    return {key for key in value if isinstance(key, str)} if isinstance(value, list) else set()


def start(db: Any, session: Any, text: str, ctx: ToolContext) -> None:
    """Set the areas for this turn: the ones the chat opened before, the
    ones this message asks for, and apps in the chat beside an app. An agent
    run (its own tool list) gets none: every tool it names is offered."""
    if ctx.allowed is not None or getattr(session, "kind", None) == "agent":
        ctx.areas = None
        return
    before = stored(session.open_areas_json)
    areas = before | wanted(text, ctx) | ({"apps"} if ctx.app_id else set())
    ctx.areas = areas
    if areas != before:
        session.open_areas_json = json.dumps(sorted(areas))
        db.commit()


def open_areas(ctx: ToolContext, keys: set[str]) -> list[str]:
    """Open areas now and keep them on the chat. Returns the ones that were closed."""
    if ctx.areas is None:
        return []
    new = [key for key in available(ctx) if key in keys and key not in ctx.areas]
    if not new:
        return []
    ctx.areas |= set(new)
    if ctx.session_id:
        from core import database as dbm
        from core.database import ChatSession

        with dbm.SessionLocal() as db:
            session = db.get(ChatSession, ctx.session_id)
            if session is not None:
                session.open_areas_json = json.dumps(sorted(stored(session.open_areas_json) | ctx.areas))
                db.commit()
    return new


def names_in(key: str, ctx: ToolContext) -> list[str]:
    if key in BY_KEY:
        return [name for name in BY_KEY[key].tools if name in TOOLS]
    return _connections(ctx).get(key, {}).get("tools", [])


def find(raw: str, ctx: ToolContext) -> tuple[set[str], list[str]]:
    """The area keys a model's `area` names, and the names it gave that are no area."""
    keys: set[str] = set()
    unknown: list[str] = []
    for part in re.split(r"[,;]| and ", str(raw or "")):
        wanted_name = part.strip().strip("\"'").lower()
        if not wanted_name:
            continue
        match = next((key for key in available(ctx) if wanted_name in (key, label(key, ctx).lower())), None)
        if match is None:
            # A tool's name opens its area, as a call to it would.
            match = area_of(wanted_name, ctx) or None
        if match is None:
            unknown.append(part.strip())
        else:
            keys.add(match)
    return keys, unknown


@tool(OPEN_TOOL, "Get tools that are put away until needed.",
      _schema({"area": {"type": "string", "description": "The area."}}, ["area"]), "read")
async def open_tools(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    keys, unknown = find(args.get("area"), ctx)
    if ctx.areas is None:
        raise ToolError("Every tool is already here.")
    if not keys:
        shut = ", ".join(label(key, ctx) for key in closed(ctx)) or "none"
        raise ToolError(f"There is no area called {', '.join(unknown) or 'that'}. Areas still put away: {shut}.")
    opened = open_areas(ctx, keys)
    lines = [f"{label(key, ctx)}: {', '.join(names_in(key, ctx))}" for key in sorted(keys)]
    head = "Opened" if opened else "Already open"
    text = f"{head}. These tools can be used from the next step:\n" + "\n".join(lines)
    if unknown:
        text += f"\nNot an area: {', '.join(unknown)}."
    shown = ", ".join(label(key, ctx) for key in sorted(keys))
    return Outcome(text, f"Opened the {shown} tools" if opened else f"The {shown} tools were already open")
