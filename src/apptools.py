"""Chat tools that make and change apps: the page, its data files, and the app itself.

`app_list`, `app_read` and `app_write` (records) live in src/chattools.py.
These are the rest, so any chat can build an app, not only the chat beside
one:

    app_guide       how to write an app page (src/prompts/apps.md)
    app_create      a new app, with or without its first page
    app_page_read   the page as it is now, and what data it can read
    app_page_write  the whole page at once (a new app, or a small one)
    app_page_edit   find-and-replace edits: only what changes is sent
    app_data_write  a data file the page reads with athena.data(name)

Every page goes through `apppage.clean_page`, so the sandbox rules are the
same as for a page made any other way. All the page changes of one chat
answer share one version (`ctx.turn`), so one Undo takes them all back.

A chat with no app is tied to the first app it makes or changes
(`ChatSession.app_id`): opening that app later shows this conversation.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from core.exceptions import BadRequest
from src.chattools import Decision, Outcome, ToolContext, ToolError, _apps_vault, _cap, _schema, plural, tool

GUIDE = Path(__file__).resolve().parent / "prompts" / "apps.md"
#: Edits one call may make.
MAX_EDITS = 40

APP = {"type": "string", "description": "The app's name, as app_list or app_create gives it."}


def guide() -> str:
    return GUIDE.read_text(encoding="utf-8").strip()


def decision(name: str, args: dict[str, Any], ctx: ToolContext) -> Decision:
    """Reading runs. Making and changing follow the mode, like a Vault write;
    an agent that may only read the Vault may not change an app."""
    if name in ("app_guide", "app_page_read"):
        return Decision("allow")
    app = str(args.get("app") or args.get("name") or "").strip()
    if ctx.vault is not None and ctx.read_only and not ctx.may_change((ctx.vault / "Apps" / (app or "x")).resolve()):
        return Decision("deny", detail="This agent may read the Vault but not change it.")
    if ctx.mode != "ask":
        return Decision("allow")
    if name == "app_create":
        return Decision("ask", f"Make the app {app or 'New app'}?", str(args.get("description") or "")[:400])
    if name == "app_data_write":
        return Decision("ask", f"Save the data file {args.get('name') or ''} in {app}?",
                        f"From Vault/{args['from']}" if args.get("from") else f"{len(args.get('rows') or [])} rows")
    if name == "app_page_edit":
        return Decision("ask", f"Change the page of {app}?", plural(len(args.get("edits") or []), "edit"))
    return Decision("ask", f"Write the page of {app}?", f"{len(str(args.get('page') or '')):,} characters")


def _tie(ctx: ToolContext, app_id: str) -> None:
    """A chat with no app belongs to the first app it makes or changes."""
    if ctx.app_id or not ctx.session_id:
        return
    from core import database as dbm
    from core.database import ChatSession
    from src import live

    dbm.engine()
    db = dbm.SessionLocal()
    try:
        row = db.get(ChatSession, ctx.session_id)
        if row is not None and row.kind != "agent" and not row.app_id:
            row.app_id = app_id[:80]
            db.commit()
            live.publish("chats", {"id": ctx.session_id, "app": app_id})
    finally:
        db.close()
    ctx.app_id = app_id


def _changed(app_id: str, change: str, rel: str = "") -> None:
    from src import live, vaultservice

    if rel:
        vaultservice.touch(rel)
    live.publish("apps", {"app": app_id, "change": change, "client": ""})


def _notes_line(notes: list[str]) -> str:
    return (" " + " ".join(notes) + " Check the page still works without them.") if notes else ""


def _phone_line(html: str) -> str:
    """What would break the page on a phone, for the model to fix (app_guide, On a phone)."""
    from src import apppage

    found = apppage.phone_check(html)
    return (" On a phone: " + " ".join(found) + " Fix with app_page_edit.") if found else ""


def _clean(html: Any) -> tuple[str, list[str]]:
    from src import apppage

    text = str(html or "")
    if "```" in text[:20]:
        text = apppage.extract_html(text)
    return apppage.clean_page(text)


def _set_page(vault: Path, app_id: str, html: str, ctx: ToolContext) -> dict[str, Any]:
    from src import apppage, apps

    current = apps.get_app(vault, app_id)
    # A stand-in page is not worth keeping as a version.
    keep = bool(current["html"].strip()) and apppage.EMPTY_MARK not in current["html"]
    note = ("Before: " + ctx.turn_note.splitlines()[0])[:200] if ctx.turn_note.strip() else "Before a chat change"
    return apps.set_page(vault, app_id, html, note=note, keep=keep, key=ctx.turn)


@tool("app_guide", "How to write an app page: the kit (athena.*), saving records, data files, charts and the rules. "
      "Read it once in a chat before you write or change an app's page.", _schema({}, []), "app")
async def app_guide(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    ctx.app_guide_read = True
    return Outcome(guide(), "Read how apps are built")


@tool("app_create", "Make a new app: a page in Project Athena's Apps, saved in Vault/Apps/<name>. Give a page now, or make "
      "the app first, save its data with app_data_write, then write the page with app_page_write. "
      "Use this whenever the person asks for an app, a dashboard, a tracker or a tool of their own.",
      _schema({"name": {"type": "string", "description": "A short name, like Online Retail sales."},
               "kind": {"type": "string", "enum": ["dashboard", "tasks", "notes", "tracker", "docs", "custom"],
                        "description": "What sort of app it is. custom when none fits."},
               "description": {"type": "string", "description": "One line: what it is for."},
               "page": {"type": "string", "description": "Optional: the whole page (see app_guide)."}}, ["name"]), "app")
async def app_create(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    from src import apppage, apps

    vault = _apps_vault(ctx)
    name = str(args.get("name") or "").strip()
    kind = str(args.get("kind") or "custom").strip().lower()
    kind = kind if kind in apps.KINDS else "custom"
    page = args.get("page")

    def work() -> tuple[dict[str, Any], list[str], str]:
        html, notes = (_clean(page) if str(page or "").strip() else (apppage.empty_page("This app has no page yet."), []))
        made = apps.create_app(vault, name or "New app", kind, html, description=str(args.get("description") or ""))
        _changed(made["id"], "created", f"{made['folder']}/{apps.PAGE}")
        return made, notes, html

    made, notes, html = await asyncio.to_thread(work)
    await asyncio.to_thread(_tie, ctx, made["id"])
    nxt = ("" if str(page or "").strip() else
           " It has no page yet: save its data with app_data_write if it needs any, then write the page with app_page_write"
           + ("" if ctx.app_guide_read else ", after reading app_guide") + ".")
    return Outcome(f"Made the app {made['id']} in Vault/{made['folder']}.{nxt}{_notes_line(notes)}{_phone_line(html)}", f"Made the app {made['id']}",
                   app={"app": made["id"], "name": made["name"], "change": "created", "key": ctx.turn})


@tool("app_page_read", "Read an app's page as it is now, with its data files (columns and row counts) and record collections. "
      "Read it before changing a page you have not read in this chat.", _schema({"app": APP}, ["app"]), "app")
async def app_page_read(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    from src import apppage, apps

    vault = _apps_vault(ctx)
    app_id = str(args.get("app") or "").strip()

    def work() -> str:
        app = apps.get_app(vault, app_id)
        data = apps.read_data(vault, app["id"])
        records = apps.all_records(vault, app["id"])
        parts = [f"App {app['id']} ({app['kindLabel']}), Vault/{app['folder']}."]
        if data:
            parts.append("Data files (athena.data):\n" + "\n".join(
                f"- {n}: {d.get('total', 0)} rows; columns: {', '.join(d.get('columns') or [])}" + (f" ({d['error']})" if d.get("error") else "")
                for n, d in data.items()))
        if app.get("source"):
            parts.append(f"Data source (athena.source): Vault/{app['source']}")
        if records:
            parts.append("Record collections (athena.records): " + ", ".join(f"{k} ({len(v)})" for k, v in records.items()))
        html = app["html"]
        if apppage.EMPTY_MARK in html or not html.strip():
            parts.append("The page is empty: write it with app_page_write.")
        else:
            parts.append(f"The page ({len(html):,} characters):\n```html\n{html}\n```")
        return "\n\n".join(parts)

    text = await asyncio.to_thread(work)
    return Outcome(_cap(text, 220_000), f"Read the page of {app_id}")


@tool("app_page_write", "Write an app's whole page. For a new app, or to start a page over. To change part of a page, "
      "use app_page_edit instead: it sends only what changes.",
      _schema({"app": APP, "page": {"type": "string", "description": "The whole page: markup, at most one <style> and one <script> (see app_guide)."}},
              ["app", "page"]), "app")
async def app_page_write(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    from src import apps

    vault = _apps_vault(ctx)
    app_id = str(args.get("app") or "").strip()

    def work() -> tuple[dict[str, Any], list[str]]:
        apps.get_app(vault, app_id)
        html, notes = _clean(args.get("page"))
        saved = _set_page(vault, app_id, html, ctx)
        _changed(saved["id"], "page", f"{saved['folder']}/{apps.PAGE}")
        return saved, notes

    try:
        saved, notes = await asyncio.to_thread(work)
    except BadRequest as exc:
        raise ToolError(exc.message + ("" if ctx.app_guide_read else " Read app_guide for how a page is written.")) from exc
    await asyncio.to_thread(_tie, ctx, saved["id"])
    return Outcome(f"Saved the page of {saved['id']} ({len(saved['html']):,} characters). It shows in Apps now.{_notes_line(notes)}{_phone_line(saved['html'])}",
                   f"Wrote the page of {saved['id']}", app={"app": saved["id"], "name": saved["name"], "change": "page", "key": ctx.turn})


def apply_edits(html: str, edits: Any) -> str:
    """Each edit's `find` must be in the page exactly once (or set `all`).
    Nothing changes unless every edit fits."""
    if not isinstance(edits, list) or not edits:
        raise ToolError("Give the edits as a list of {find, replace}.")
    if len(edits) > MAX_EDITS:
        raise ToolError(f"Send at most {MAX_EDITS} edits at a time.")
    text = html
    for n, edit in enumerate(edits, 1):
        if not isinstance(edit, dict):
            raise ToolError(f"Edit {n} is not a {{find, replace}} object.")
        find = str(edit.get("find") or "")
        replace = str(edit.get("replace") if edit.get("replace") is not None else "")
        if not find:
            raise ToolError(f"Edit {n} has nothing to find.")
        count = text.count(find)
        if count == 0:
            raise ToolError(f"Edit {n}: the text to find is not in the page. Nothing was changed. Read the page with app_page_read "
                            "and copy the exact text.")
        if count > 1 and not edit.get("all"):
            raise ToolError(f"Edit {n}: the text to find is in the page {count} times. Nothing was changed. Add a few lines around it, "
                            "or set all to change every one.")
        text = text.replace(find, replace)
    return text


@tool("app_page_edit", "Change part of an app's page with find-and-replace edits. Each find is exact text from the page "
      "(read it first with app_page_read) and must be there once. All edits apply together, or none.",
      _schema({"app": APP,
               "edits": {"type": "array", "description": "The changes, in order.",
                         "items": {"type": "object", "properties": {
                             "find": {"type": "string", "description": "Exact text from the page."},
                             "replace": {"type": "string", "description": "What to put instead."},
                             "all": {"type": "boolean", "description": "Change every place it is found."}},
                             "required": ["find", "replace"]}}}, ["app", "edits"]), "app")
async def app_page_edit(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    from src import apppage, apps

    vault = _apps_vault(ctx)
    app_id = str(args.get("app") or "").strip()
    edits = args.get("edits")

    def work() -> tuple[dict[str, Any], list[str]]:
        app = apps.get_app(vault, app_id)
        if apppage.EMPTY_MARK in app["html"] or not app["html"].strip():
            raise ToolError("This app has no page yet. Write it with app_page_write.")
        html, notes = _clean(apply_edits(app["html"], edits))
        saved = _set_page(vault, app["id"], html, ctx)
        _changed(saved["id"], "page", f"{saved['folder']}/{apps.PAGE}")
        return saved, notes

    try:
        saved, notes = await asyncio.to_thread(work)
    except BadRequest as exc:
        raise ToolError(exc.message) from exc
    await asyncio.to_thread(_tie, ctx, saved["id"])
    count = len(edits) if isinstance(edits, list) else 0
    return Outcome(f"Changed the page of {saved['id']}: {plural(count, 'edit')}.{_notes_line(notes)}{_phone_line(saved['html'])}",
                   f"Changed the page of {saved['id']}: {plural(count, 'edit')}",
                   app={"app": saved["id"], "name": saved["name"], "change": "page", "key": ctx.turn})


@tool("app_data_write", "Save a data file in an app's folder (Vault/Apps/<app>/_data/<name>.json), which its page reads with "
      "athena.data(name). Give the rows, or copy a CSV or JSON file from the Vault. Work out totals first (run_python) so a big "
      "file becomes small ones: at most 5,000 rows and 2 MB each. A file of the same name is replaced.",
      _schema({"app": APP,
               "name": {"type": "string", "description": "Letters, digits, - or _, like monthly or by_country."},
               "rows": {"type": "array", "items": {"type": "object"}, "description": "The rows: objects of column name to value."},
               "from": {"type": "string", "description": "Or: a CSV or JSON file in the Vault to copy, like Data/monthly.csv."}},
              ["app", "name"]), "app")
async def app_data_write(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    from src import apps

    vault = _apps_vault(ctx)
    app_id = str(args.get("app") or "").strip()

    def work() -> dict[str, Any]:
        source = str(args.get("from") or "").strip()
        saved = apps.write_data(vault, app_id, args.get("name"), rows=None if source else args.get("rows"), source=source)
        _changed(app_id, "data", saved["path"])
        return saved

    try:
        saved = await asyncio.to_thread(work)
    except BadRequest as exc:
        raise ToolError(exc.message) from exc
    await asyncio.to_thread(_tie, ctx, apps._app_dir(vault, app_id).name)
    columns = ", ".join(saved["columns"][:30])
    return Outcome(f"Saved Vault/{saved['path']}: {plural(saved['total'], 'row')}, columns {columns}. "
                   f"The page reads it with athena.data({json.dumps(saved['name'])}).",
                   f"Saved the data file {saved['file']} in {app_id}",
                   app={"app": app_id, "name": app_id, "change": "data", "key": ctx.turn})
