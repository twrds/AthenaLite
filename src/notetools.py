"""The chat tools for Notes (src/notes.py): `notes_search`, `note_read` and `note_write`.

Imported by `src/chattools.py`, which holds the registry; the `@tool`
decorator adds them there. Reading and searching are "read" tools and run in
every mode. `note_write` has the effect "note", which `decision` below
decides: like a Vault write, it runs in Auto and asks first in Ask first,
and an agent that may only read the Vault may not use it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from core.exceptions import AthenaError
from src import notes
from src.chattools import Decision, Outcome, ToolContext, ToolError, _cap, _file_card, _schema, backup, plural, tool

NOTE_REF = {"type": "string", "description": "The note's title (like Linden Street site visit) or its path (like Notes/Site visits/Linden Street site visit.md)."}
PREVIEW = 400


def _vault(ctx: ToolContext) -> Path:
    if ctx.vault is None:
        raise ToolError("There is no Vault yet, so there are no notes. Choose one in Settings, General.")
    return ctx.vault.resolve()


def _ref(raw: Any) -> str:
    """A note reference as the model gives it: "Vault/Notes/x.md" is the Vault's own Notes."""
    text = str(raw or "").strip()
    if text.startswith(("Vault/", "Vault\\")):
        text = text[6:]
    return text


def _where(note: dict[str, Any]) -> str:
    return f"Vault/{note['path']}"


def _edits(args: dict[str, Any]) -> list[dict[str, Any]]:
    raw = args.get("edits")
    if raw in (None, ""):
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(e, dict) for e in raw):
        raise ToolError("edits is a list of {find, replace}.")
    return raw


def _mode(args: dict[str, Any]) -> str:
    if _edits(args):
        return "edit"
    if isinstance(args.get("append"), str) and args["append"].strip():
        return "append"
    return "new"


def decision(name: str, args: dict[str, Any], ctx: ToolContext) -> Decision:
    """Whether a note tool runs, asks first, or is refused. Python rules only."""
    if name != "note_write":
        return Decision("allow")
    if ctx.vault is not None and ctx.read_only and not ctx.may_change((ctx.vault / notes.NOTES).resolve()):
        return Decision("deny", detail="This agent may read the Vault but not change it.")
    if ctx.mode != "ask":
        return Decision("allow")
    try:
        mode = _mode(args)
    except ToolError as exc:
        return Decision("deny", detail=exc.message)
    which = _ref(args.get("note") or args.get("title"))
    if mode == "edit":
        lines = [f"- {str(e.get('find') or '')[:120]} -> {str(e.get('replace') or '')[:120]}" for e in _edits(args)[:6]]
        return Decision("ask", f"Change the note {which}?", "\n".join(lines))
    if mode == "append":
        return Decision("ask", f"Add to the note {which}?", str(args["append"])[:PREVIEW])
    folder = str(args.get("folder") or "").strip()
    where = f" in {folder}" if folder else ""
    return Decision("ask", f"Save a new note{where}, {which or 'Untitled'}?", str(args.get("body") or "")[:PREVIEW])


@tool("notes_search", "Search the person's notes (Vault/Notes) by words in their title or text. Returns each match's title, "
      "folder and a snippet. Read one with note_read.",
      _schema({"query": {"type": "string", "description": "Words to look for, like snag list or Brightline."}}, ["query"]), "read")
async def notes_search(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("Say what to look for.")
    vault = _vault(ctx)
    found = await asyncio.to_thread(notes.search, vault, query, limit=15)
    lines = [f"- {r['title']} (folder: {r['folder'] or 'Notes'}; path: {r['path']})\n  {r['snippet']}" for r in found]
    return Outcome("\n".join(lines) or "No notes match that.", f"Searched notes for \"{query}\", {plural(len(found), 'match')}")


@tool("note_read", "Read one of the person's notes by its title or path. Gives its folder, when it changed, and its markdown text.",
      _schema({"note": NOTE_REF}, ["note"]), "read")
async def note_read(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    vault = _vault(ctx)

    def work() -> dict[str, Any]:
        return notes.read_note(vault, notes.find(vault, _ref(args.get("note") or args.get("title") or args.get("path"))))

    try:
        note = await asyncio.to_thread(work)
    except AthenaError as exc:
        raise ToolError(exc.message) from exc
    head = f"Note: {note['title']}\nFolder: {note['folder'] or 'Notes'}\nPath: {_where(note)}\nPinned: {'yes' if note['pinned'] else 'no'}"
    return Outcome(_cap(f"{head}\n\n{note['body'] or '(empty)'}", 60_000), f"Read the note {note['title']}")


def _apply_edits(body: str, edits: list[dict[str, Any]]) -> tuple[str, int]:
    """Every edit or none: one that does not match stops all of them."""
    count = 0
    for edit in edits:
        find = str(edit.get("find") or "")
        replace = str(edit.get("replace") or "")
        if not find:
            raise ToolError("Each edit needs the exact text to find.")
        if find not in body:
            raise ToolError(f"This text is not in the note: {find[:80]}. Read the note first and copy the exact text. Nothing was changed.")
        every = bool(edit.get("all"))
        count += body.count(find) if every else 1
        body = body.replace(find, replace, -1 if every else 1)
    return body, count


@tool("note_write", "Write in the person's notes (Vault/Notes). For a new note give title, body (markdown) and, if you like, "
      "folder. To add to the end of an existing note give note and append. To change part of one give note and edits, "
      "each {find, replace} with the exact text to find. Use this when they ask to write something down or add to a note.",
      _schema({"title": {"type": "string", "description": "For a new note: its title. It becomes the file name."},
               "folder": {"type": "string", "description": "For a new note: a folder in Notes, like Site visits. Made when it is missing."},
               "body": {"type": "string", "description": "For a new note: its markdown text, without the title."},
               "note": NOTE_REF,
               "append": {"type": "string", "description": "Markdown to add at the end of the note named in note."},
               "edits": {"type": "array", "description": "Changes to the note named in note.",
                         "items": {"type": "object", "properties": {
                             "find": {"type": "string", "description": "Exact text in the note."},
                             "replace": {"type": "string", "description": "Text to put instead."},
                             "all": {"type": "boolean", "description": "Replace every match, not just the first."}},
                             "required": ["find", "replace"]}}}, []), "note")
async def note_write(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    vault = _vault(ctx)
    mode = _mode(args)

    def work() -> tuple[dict[str, Any], str, str, str]:
        if mode == "new":
            title = str(args.get("title") or "").strip()
            if not title:
                raise ToolError("A new note needs a title. To add to a note, give note and append.")
            note = notes.create_note(vault, title, str(args.get("folder") or ""), str(args.get("body") or ""))
            notes.announce(note["path"], "created", mtime=note["mtime"])
            renamed = "" if note["title"].lower() == notes.vaultfs._clean_title(title).lower() else f" (named {note['title']}, since that name was taken)"
            return note, "created", f"Created the note {note['title']}{renamed} in {_where(note)}.", ""
        rel = notes.find(vault, _ref(args.get("note") or args.get("title") or args.get("path")))
        current = notes.read_note(vault, rel)
        if mode == "append":
            addition = str(args["append"]).strip("\n")
            body = current["body"].rstrip("\n")
            body = f"{body}\n\n{addition}\n" if body else f"{addition}\n"
            summary = "Added to the end."
        else:
            body, count = _apply_edits(current["body"], _edits(args))
            summary = f"{count} change{'s' if count != 1 else ''}."
        backup(vault / rel)
        saved = notes.save_note(vault, rel, body, expected_mtime=current["mtime"])
        notes.announce(saved["path"], "saved", mtime=saved["mtime"])
        return saved, "edited", f"Updated the note {saved['title']} ({_where(saved)}). {summary}", summary

    try:
        note, action, text, summary = await asyncio.to_thread(work)
    except ToolError:
        raise
    except AthenaError as exc:  # BadRequest, NotFound and Conflict read the same to the model
        raise ToolError(exc.message) from exc
    path = vault / note["path"]
    verb = "Wrote" if action == "created" else "Updated"
    return Outcome(text, f"{verb} the note {note['title']}", files=[_file_card(ctx, path, action, summary)])
