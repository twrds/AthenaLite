"""Notes: markdown files in `<Vault>/Notes/`, one file per note.

A note is a plain `.md` file, so Obsidian, Finder and the Vault screen see the
same thing the Notes screen does. Folders are the subfolders of `Notes/`
(nested ones work too). A note's own facts live in its front matter:

    created: 2026-11-29T10:41   when it was made (else the file's own time)
    pinned: true                only while it is pinned

Every other front matter line is kept exactly as it was, and the editor never
sees the front matter: `read_note` gives the body alone and `save_note` puts
the old block back in front of the new body.

Every path goes through `src/vault.py` (`safe_path` and friends), so nothing
here can reach outside the Vault, and every path must lie inside `Notes/`.
Paths in and out are Vault paths (`Notes/Site visits/Linden Street.md`); a
path without the `Notes/` part is read as one inside it.

After a change, `announce` re-indexes the file for the Vault screen
(`vaultservice.touch`) and publishes `notes` on the live stream.
"""

from __future__ import annotations

import datetime as dt
import os
import posixpath
import re
import time
from pathlib import Path
from typing import Any

from core.exceptions import BadRequest, Conflict, NotFound
from src import vault as vaultfs

NOTES = "Notes"
#: Files larger than this are listed from their first part only.
LIST_READ_BYTES = 512 * 1024
HEAD_BYTES = 64 * 1024
LINE_CHARS = 140
SNIPPET_CHARS = 160
SEARCH_LIMIT = 50
#: Files a folder may still hold and count as empty.
JUNK = frozenset({".ds_store", "thumbs.db", "desktop.ini"})


# ─────────────────────────────── The Vault and the Notes folder ───────────────────────────────


def vault_root(raw: str | None) -> Path:
    if not raw or not Path(raw).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    return Path(raw).resolve()


def notes_dir(root: Path, *, create: bool = False) -> Path:
    """`<Vault>/Notes`, refused when it is a link that leads out of the Vault."""
    root = Path(root).resolve()
    folder = root / NOTES
    if os.path.lexists(folder) and not vaultfs._inside(root, folder):
        raise BadRequest("The Notes folder points outside the Vault.")
    if create and not folder.exists():
        folder.mkdir()
    return folder


def _parts(rel: str) -> list[str]:
    return [p for p in str(rel or "").replace("\\", "/").split("/") if p not in ("", ".")]


def note_rel(rel: str) -> str:
    """A Vault path for a note: `Notes/` in front when it was left off, `.md` at the end."""
    parts = _parts(rel)
    if not parts:
        raise BadRequest("That needs a note.")
    if parts[0].lower() != NOTES.lower():
        parts = [NOTES, *parts]
    else:
        parts[0] = NOTES
    if len(parts) < 2:
        raise BadRequest("That is the Notes folder, not a note.")
    if posixpath.splitext(parts[-1])[1].lower() not in vaultfs.MARKDOWN_SUFFIXES:
        parts[-1] += ".md"
    return "/".join(parts)


def folder_rel(folder: str) -> str:
    """The Vault path of a folder of notes (`""` is Notes itself)."""
    parts = _parts(folder)
    if parts and parts[0].lower() == NOTES.lower():
        parts = parts[1:]
    return "/".join([NOTES, *parts])


def _inside_notes(root: Path, path: Path) -> bool:
    base = notes_dir(root).resolve()
    try:
        real = path.resolve()
    except (OSError, RuntimeError):
        return False
    return real == base or base in real.parents


def _real_case(root: Path, rel: str) -> str:
    """`rel` with each name spelled as it is on disk (macOS and Windows find
    `notes/linden.md` for `Notes/Linden.md`; the list and the page must agree)."""
    current = root
    out = []
    for part in rel.split("/"):
        try:
            names = os.listdir(current)
        except OSError:
            return rel
        if part not in names:
            part = next((n for n in names if n.lower() == part.lower()), part)
        out.append(part)
        current = current / part
    return "/".join(out)


def _note_path(root: Path, rel: str, *, exists: bool = True) -> tuple[Path, str]:
    root = Path(root).resolve()
    rel = note_rel(rel)
    path = vaultfs.safe_path(root, rel)
    if not _inside_notes(root, path):
        raise BadRequest("That note is outside the Notes folder.")
    if exists and not path.is_file():
        raise NotFound("That note is not in the Notes folder.")
    if exists:
        rel = _real_case(root, path.relative_to(root).as_posix())
        path = root / rel
    return path, path.relative_to(root).as_posix()


def _folder_path(root: Path, folder: str, *, exists: bool = True) -> tuple[Path, str]:
    root = Path(root).resolve()
    notes_dir(root, create=True)
    rel = folder_rel(folder)
    path = vaultfs.safe_path(root, rel)
    if not _inside_notes(root, path):
        raise BadRequest("That folder is outside the Notes folder.")
    if exists and not path.is_dir():
        raise NotFound("That folder is not in Notes.")
    return path, rel


def folder_of(rel: str) -> str:
    """`Notes/Site visits/Linden.md` gives `Site visits`; a note in Notes itself gives `""`."""
    parts = _parts(rel)
    return "/".join(parts[1:-1])


# ─────────────────────────────── Reading ───────────────────────────────


_MARKERS = re.compile(r"^\s{0,3}(?:#{1,6}\s+|>\s*|[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+(?:\[[ xX]\]\s+)?)")
_WIKI = re.compile(r"!?\[\[([^\]|\n]+)(?:\|([^\]\n]+))?\]\]")
_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)")
_EMPHASIS = re.compile(r"(\*\*|__|~~|`)")
_ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")


def plain_line(line: str) -> str:
    """One line of markdown as plain words: no list or heading marks, links as their text."""
    text = _MARKERS.sub("", line)
    text = _WIKI.sub(lambda m: (m.group(2) or m.group(1)).strip(), text)
    text = _LINK.sub(lambda m: m.group(1), text)
    text = _EMPHASIS.sub("", text)
    text = _ESCAPED.sub(r"\1", text)
    return " ".join(text.split())


def first_line(body: str, title: str = "") -> str:
    """The first line with words in it, for the list. A first heading that only
    repeats the title is skipped, and so is code."""
    fence = False
    skipped_title = False
    for raw in (body or "").splitlines():
        stripped = raw.strip()
        if stripped.startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence or not stripped or re.fullmatch(r"[-*_=\s]{3,}", stripped):
            continue
        text = plain_line(raw)
        if not text:
            continue
        if not skipped_title and title and text.lower() == title.strip().lower():
            skipped_title = True
            continue
        return text[:LINE_CHARS]
    return ""


def _ms(seconds: float) -> int:
    return int(seconds * 1000)


def _parse_created(value: Any) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value if value > 10**11 else value * 1000)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return int(stamp.timestamp() * 1000)


def _created(meta: dict[str, Any], st: os.stat_result) -> int:
    found = _parse_created(meta.get("created"))
    if found is not None:
        return found
    birth = getattr(st, "st_birthtime", None)
    return _ms(birth if birth else st.st_mtime)


def now_stamp() -> str:
    """Local time to the minute, the way a person would write it: 2026-11-29T10:41."""
    return dt.datetime.now().strftime("%Y-%m-%dT%H:%M")


def _read_for_list(path: Path, st: os.stat_result) -> str:
    if st.st_size <= LIST_READ_BYTES:
        try:
            return vaultfs.read_text_file(path)[0]
        except BadRequest:
            return ""
    with open(path, "rb") as handle:
        return handle.read(HEAD_BYTES).decode("utf-8", errors="replace")


def _pinned(meta: dict[str, Any]) -> bool:
    value = meta.get("pinned")
    return value is True or (isinstance(value, str) and value.strip().lower() in {"true", "yes"})


def _summary(root: Path, path: Path, st: os.stat_result, text: str) -> dict[str, Any]:
    rel = path.relative_to(root).as_posix()
    meta, body = vaultfs.split_frontmatter(text)
    title = vaultfs.title_of(rel, meta)
    return {
        "path": rel, "title": title, "folder": folder_of(rel), "line": first_line(body, title),
        "pinned": _pinned(meta), "created": _created(meta, st), "updatedAt": _ms(st.st_mtime), "mtime": st.st_mtime,
    }


def _walk_notes(root: Path) -> tuple[list[tuple[Path, os.stat_result]], list[str]]:
    """Every note under Notes, and every folder (as paths inside Notes)."""
    base = notes_dir(root)
    notes: list[tuple[Path, os.stat_result]] = []
    folders: list[str] = []
    if not base.is_dir():
        return notes, folders
    seen: set[str] = set()
    stack = [base]
    while stack:
        folder = stack.pop()
        real = os.path.realpath(folder)
        if real in seen:
            continue
        seen.add(real)
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for item in entries:
            if item.name.startswith(".") or item.name in vaultfs.SKIP_DIRS:
                continue
            path = Path(folder) / item.name
            try:
                if item.is_symlink() and not vaultfs._inside(root, path):
                    continue
                if item.is_dir():
                    folders.append(path.relative_to(base).as_posix())
                    stack.append(path)
                elif item.is_file() and posixpath.splitext(item.name)[1].lower() in vaultfs.MARKDOWN_SUFFIXES:
                    notes.append((path, item.stat()))
            except OSError:
                continue
    return notes, folders


def _in_folder(note_folder: str, folder: str) -> bool:
    return note_folder == folder or note_folder.startswith(folder + "/")


def list_notes(root: Path) -> dict[str, Any]:
    """Every note, newest change first (no bodies), the folders with how many
    notes each holds (its subfolders included), and the totals."""
    root = Path(root).resolve()
    found, folder_names = _walk_notes(root)
    notes = []
    for path, st in found:
        try:
            notes.append(_summary(root, path, st, _read_for_list(path, st)))
        except OSError:
            continue
    notes.sort(key=lambda n: (-n["updatedAt"], n["title"].lower()))
    folders = [{"path": f, "name": posixpath.basename(f), "count": sum(1 for n in notes if _in_folder(n["folder"], f))}
               for f in sorted(folder_names, key=str.lower)]
    return {"notes": notes, "folders": folders, "total": len(notes), "pinned": sum(1 for n in notes if n["pinned"])}


def read_note(root: Path, rel: str) -> dict[str, Any]:
    """One note with its body (front matter left out)."""
    root = Path(root).resolve()
    path, rel = _note_path(root, rel)
    text, _ = vaultfs.read_text_file(path)
    out = _summary(root, path, path.stat(), text)
    _, body = vaultfs.split_frontmatter(text)
    out["body"] = body.lstrip("\r\n")
    return out


# ─────────────────────────────── Writing ───────────────────────────────


def _clean_body(body: Any) -> str:
    if body is None:
        return ""
    if not isinstance(body, str):
        raise BadRequest("The note's text must be text.")
    text = body.replace("\r\n", "\n").lstrip("\n")
    return text.rstrip("\n") + "\n" if text.strip() else ""


def _clean_folder_name(name: Any) -> str:
    cleaned = vaultfs._clean_title(str(name or "")).lstrip(".").strip()
    if not cleaned:
        raise BadRequest("A folder needs a name.")
    return cleaned


def _ensure_folder(root: Path, folder: str) -> tuple[Path, str]:
    """The folder of notes, made when it is missing (each part cleaned like a name)."""
    base = notes_dir(root, create=True)
    parts = [_clean_folder_name(p) for p in _parts(folder_rel(folder))[1:]]
    current = base
    for part in parts:
        current = current / part
        if not current.exists():
            vaultfs._check_writable(root, current)
            current.mkdir()
        elif not current.is_dir():
            raise BadRequest(f"{part} is a file, not a folder.")
    path, rel = _folder_path(root, "/".join(parts))
    return path, rel


def create_note(root: Path, title: str = "", folder: str = "", body: str = "", *, pinned: bool = False) -> dict[str, Any]:
    """A new note under a free name (`Title 1.md` when `Title.md` is taken)."""
    root = Path(root).resolve()
    directory, _ = _ensure_folder(root, folder)
    name = vaultfs._unique_name(directory, vaultfs._clean_title(title) or "Untitled", ".md")
    target = directory / name
    meta: dict[str, Any] = {"created": now_stamp()}
    if pinned:
        meta["pinned"] = True
    text = vaultfs.dump_frontmatter(meta) + _clean_body(body)
    with open(target, "x", encoding="utf-8"):
        pass
    vaultfs._atomic_write(target, text.encode("utf-8"))
    return read_note(root, target.relative_to(root).as_posix())


def _split_raw(text: str) -> tuple[str, str]:
    """`(front matter block as written, body)`."""
    _, body = vaultfs.split_frontmatter(text)
    return text[: len(text) - len(body)], body


def save_note(root: Path, rel: str, body: str, *, expected_mtime: float | None = None) -> dict[str, Any]:
    """New text for a note, under its old front matter. With `expected_mtime`,
    refuse (Conflict) when the file changed since it was read."""
    root = Path(root).resolve()
    path, rel = _note_path(root, rel)
    old, _ = vaultfs.read_text_file(path)
    front, old_body = _split_raw(old)
    new_body = _clean_body(body)
    # The blank line people (and Obsidian) leave under the front matter stays.
    gap = old_body[: len(old_body) - len(old_body.lstrip("\r\n"))] if front else ""
    text = front + (gap + new_body if new_body else "")
    if text == old:
        # Nothing to write, but a note that changed elsewhere still says so.
        if expected_mtime is not None and abs(path.stat().st_mtime - float(expected_mtime)) > 1e-4:
            raise Conflict("This note changed since it was opened. Reload it first.")
        out = _summary(root, path, path.stat(), old)
        return {**out, "changed": False}
    vaultfs.write(root, rel, text, expected_mtime=expected_mtime)
    out = _summary(root, path, path.stat(), text)
    return {**out, "changed": True}


def set_pinned(root: Path, rel: str, pinned: bool) -> dict[str, Any]:
    root = Path(root).resolve()
    path, rel = _note_path(root, rel)
    text, _ = vaultfs.read_text_file(path)
    changed = vaultfs.update_frontmatter(text, {"pinned": True if pinned else ...})
    if changed != text:
        vaultfs.write(root, rel, changed)
    return _summary(root, path, path.stat(), changed)


def rename_note(root: Path, rel: str, title: str) -> dict[str, Any]:
    """A new file name from a new title. Links to it in other notes follow
    (`vault.rename`). Returns the note's summary and the notes whose links changed."""
    root = Path(root).resolve()
    path, rel = _note_path(root, rel)
    cleaned = vaultfs._clean_title(title).lstrip(".").strip() or "Untitled"
    stem, suffix = os.path.splitext(path.name)
    updated: list[str] = []
    if cleaned != stem:
        if cleaned.lower() == stem.lower():
            name = cleaned + suffix
        else:
            name = vaultfs._unique_name(path.parent, cleaned, suffix)
        moved = vaultfs.rename(root, rel, name)
        rel, updated = moved["path"], moved["updated"]
        path = root / rel
    text, _ = vaultfs.read_text_file(path)
    meta, _ = vaultfs.split_frontmatter(text)
    if isinstance(meta.get("title"), str) and meta["title"].strip() != cleaned:
        text = vaultfs.update_frontmatter(text, {"title": cleaned})
        vaultfs.write(root, rel, text)
    return {**_summary(root, path, path.stat(), text), "updated": updated}


def move_note(root: Path, rel: str, folder: str) -> dict[str, Any]:
    root = Path(root).resolve()
    path, rel = _note_path(root, rel)
    _, dest = _folder_path(root, folder)
    moved = vaultfs.move(root, rel, dest)
    new_path = root / moved["path"]
    text, _ = vaultfs.read_text_file(new_path)
    return {**_summary(root, new_path, new_path.stat(), text), "updated": moved["updated"]}


def trash_note(root: Path, rel: str) -> dict[str, Any]:
    """Into the Vault's trash (`.trash/`, as Obsidian does)."""
    root = Path(root).resolve()
    _, rel = _note_path(root, rel)
    done = vaultfs.trash(root, rel)
    return {"path": rel, "trashedAs": done["trashed_as"]}


# ─────────────────────────────── Folders ───────────────────────────────


def create_folder(root: Path, name: str, parent: str = "") -> dict[str, Any]:
    root = Path(root).resolve()
    _, parent_rel = _folder_path(root, parent)
    made = vaultfs.create_folder(root, parent_rel, _clean_folder_name(name))
    inside = made[len(NOTES) + 1:]
    return {"path": inside, "name": posixpath.basename(inside), "count": 0}


def rename_folder(root: Path, folder: str, name: str) -> dict[str, Any]:
    root = Path(root).resolve()
    path, rel = _folder_path(root, folder)
    if rel == NOTES:
        raise BadRequest("The Notes folder itself keeps its name.")
    cleaned = _clean_folder_name(name)
    if cleaned != path.name and cleaned.lower() != path.name.lower() and cleaned.lower() in vaultfs._taken(path.parent):
        raise BadRequest(f"There is already a folder named {cleaned}.")
    done = vaultfs.rename(root, rel, cleaned)
    inside = done["path"][len(NOTES) + 1:]
    return {"path": inside, "name": posixpath.basename(inside), "updated": done["updated"]}


def delete_folder(root: Path, folder: str) -> dict[str, Any]:
    """Only an empty folder goes (system files like .DS_Store don't count)."""
    root = Path(root).resolve()
    path, rel = _folder_path(root, folder)
    if rel == NOTES:
        raise BadRequest("The Notes folder itself can't be deleted here.")
    entries = list(os.scandir(path))
    if any(e.name.lower() not in JUNK for e in entries):
        raise BadRequest("Only an empty folder can be deleted. Move or delete its notes first.")
    for entry in entries:
        os.unlink(entry.path)
    path.rmdir()
    return {"path": rel[len(NOTES) + 1:]}


# ─────────────────────────────── Search and finding ───────────────────────────────


def _words(query: str) -> list[str]:
    return [w for w in re.split(r"[\s,.;:!?\"']+", str(query or "").lower()) if w]


def _snippet(body: str, words: list[str]) -> tuple[str, list[list[int]]]:
    flat = " ".join(plain_line(line) for line in body.splitlines() if line.strip())
    low = flat.lower()
    at = min((low.find(w) for w in words if w in low), default=-1)
    if at < 0:
        return flat[:SNIPPET_CHARS], []
    start = max(0, at - 50)
    while start > 0 and not flat[start - 1].isspace():
        start -= 1
    piece = flat[start:start + SNIPPET_CHARS]
    prefix = "..." if start > 0 else ""
    hits = []
    piece_low = piece.lower()
    for word in words:
        i = piece_low.find(word)
        while i >= 0 and len(hits) < 20:
            hits.append([len(prefix) + i, len(prefix) + i + len(word)])
            i = piece_low.find(word, i + len(word))
    return prefix + piece, sorted(hits)


def search(root: Path, query: str, *, limit: int = SEARCH_LIMIT) -> list[dict[str, Any]]:
    """Notes whose title or text holds every word: title matches first, then
    the newest. Each has a `snippet` around the first hit and the `hits` in it."""
    root = Path(root).resolve()
    words = _words(query)
    if not words:
        return []
    found, _ = _walk_notes(root)
    results = []
    for path, st in found:
        try:
            text = _read_for_list(path, st)
        except OSError:
            continue
        summary = _summary(root, path, st, text)
        _, body = vaultfs.split_frontmatter(text)
        title_low = summary["title"].lower()
        body_low = body.lower()
        if not all(w in title_low or w in body_low for w in words):
            continue
        snippet, hits = _snippet(body, words)
        in_title = all(w in title_low for w in words)
        results.append({**summary, "snippet": snippet, "hits": hits, "_title": in_title})
    results.sort(key=lambda r: (not r["_title"], -r["updatedAt"]))
    for r in results:
        r.pop("_title")
    return results[: max(1, int(limit))]


def find(root: Path, ref: str) -> str:
    """The Vault path of the note `ref` names: a path (with or without
    `Notes/` and `.md`), else a title (exact, then the only one that holds it)."""
    root = Path(root).resolve()
    text = str(ref or "").strip()
    if not text:
        raise BadRequest("Say which note.")
    if "/" in text.replace("\\", "/") or text.lower().endswith(".md"):
        try:
            return _note_path(root, text)[1]
        except (BadRequest, NotFound):
            pass
    found, _ = _walk_notes(root)
    wanted = vaultfs._clean_title(posixpath.splitext(posixpath.basename(text.replace("\\", "/")))[0]
                                  if text.lower().endswith(".md") else text).lower()
    summaries = []
    for path, st in found:
        try:
            summaries.append(_summary(root, path, st, _read_for_list(path, st)))
        except OSError:
            continue
    exact = [s for s in summaries if s["title"].lower() in (text.lower(), wanted)
             or posixpath.splitext(posixpath.basename(s["path"]))[0].lower() in (text.lower(), wanted)]
    if exact:
        return min(exact, key=lambda s: (len(s["path"]), s["path"]))["path"]
    partial = [s for s in summaries if wanted and wanted in s["title"].lower()]
    if len(partial) == 1:
        return partial[0]["path"]
    if partial:
        names = ", ".join(s["title"] for s in partial[:6])
        raise NotFound(f"Several notes match {text}: {names}. Say which one.")
    raise NotFound(f"There is no note called {text}.")


def resolve_link(root: Path, target: str, source: str = "") -> dict[str, Any]:
    """Where a `[[link]]` in a note leads: a note in Notes, another Vault file, or nothing."""
    root = Path(root).resolve()
    rel = vaultfs.resolve_link(root, target, source or None)
    if rel is None:
        return {"path": None, "note": False}
    path = vaultfs.safe_path(root, rel)
    is_note = path.suffix.lower() in vaultfs.MARKDOWN_SUFFIXES and _inside_notes(root, path) and path != notes_dir(root)
    return {"path": rel, "note": bool(is_note)}


# ─────────────────────────────── Telling the rest of the app ───────────────────────────────


def announce(paths: list[str] | str, change: str, **extra: Any) -> None:
    """A note changed: index it for the Vault screen, and tell open pages."""
    from src import live, vaultservice

    items = [paths] if isinstance(paths, str) else [p for p in paths if p]
    for rel in items:
        try:
            vaultservice.touch(rel)
        except Exception:  # noqa: BLE001  the index catches up on its next scan
            pass
    payload: dict[str, Any] = {"change": change, "at_ms": int(time.time() * 1000)}
    if items:
        payload["path"] = items[0]
        payload["paths"] = items[:20]
    payload.update({k: v for k, v in extra.items() if v is not None})
    live.publish("notes", payload)
