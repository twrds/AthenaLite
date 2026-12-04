"""Apps: small pages that live as files in the Vault.

Each app is a folder `Vault/Apps/<name>/`:

    app.html            the page (a body fragment that uses the kit)
    app.json            the manifest: name, kind, description, times, data source
    <collection>/       the app's records, one file each:
        <id>.md         markdown with front matter (a record with text)
        <id>.json       the record's fields as JSON
    _data/              data files the page reads with athena.data(name):
        <name>.json     rows a model worked out (totals, a summary of a big file)
        <name>.csv
    .versions/          earlier pages, for Undo (hidden, so the Vault skips it)

Everything here takes the Vault root and an app id (the folder name). Every
path goes through `_app_dir` and `_record_path`, which refuse names that
could leave the app's folder, and resolve the result to check it really
stays inside: an app only ever touches its own folder.

Records are what a page saves with `athena:save`: `{id, data, body}` where
`data` is a small object of fields and `body` optional markdown text.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from core.exceptions import BadRequest, NotFound
from src import apppage
from src import vault as vaultfs

APPS = "Apps"
PAGE = "app.html"
MANIFEST = "app.json"
VERSIONS = ".versions"
#: Data files: not a collection, since a collection name starts with a letter or digit.
DATA = "_data"

KINDS = ("dashboard", "tasks", "notes", "tracker", "docs", "custom")
KIND_LABELS = {"dashboard": "Dashboard", "tasks": "Tasks", "notes": "Notes", "tracker": "Tracker", "docs": "Docs", "custom": "Made with AI"}

#: Earlier pages kept per app; the oldest go first.
KEEP_VERSIONS = 30
MAX_NAME = 60
MAX_DESCRIPTION = 400
MAX_PAGE_BYTES = 600_000
#: One record, its fields and its text together.
MAX_RECORD_BYTES = 256_000
MAX_FIELDS = 60
MAX_LIST_ITEMS = 200
#: Records read per collection, and collections read per app.
MAX_RECORDS = 2000
MAX_COLLECTIONS = 30
#: Rows read from a data source file.
MAX_SOURCE_ROWS = 5000
MAX_SOURCE_BYTES = 20 * 1024 * 1024
#: Data files per app, and the size of each.
MAX_DATA_FILES = 20
MAX_DATA_BYTES = 2_000_000
DATA_SUFFIXES = (".json", ".csv")

_COLLECTION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_RECORD_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}$")
_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_ -]{0,39}$")
_NUMBER = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")
_WINDOWS_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def now_ms() -> int:
    return int(time.time() * 1000)


# ─────────────────────────────── Folders ───────────────────────────────


def vault_root(raw: str | None) -> Path:
    if not raw or not Path(raw).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    return Path(raw).resolve()


def apps_root(vault: Path, *, create: bool = False) -> Path:
    root = vault.resolve() / APPS
    if root.is_symlink() and not vaultfs._inside(vault.resolve(), root):
        raise BadRequest("The Apps folder points outside the Vault.")
    if create:
        root.mkdir(exist_ok=True)
    return root


def clean_name(name: Any) -> str:
    """An app's folder name from what the person typed."""
    text = vaultfs._clean_title(str(name or ""))
    text = text.lstrip(".")[:MAX_NAME].rstrip(" .")
    if not text:
        raise BadRequest("Name the app.")
    if text.lower() in _WINDOWS_NAMES:
        raise BadRequest("Pick another name.")
    return text


def _check_id(app_id: Any) -> str:
    text = str(app_id or "")
    if (not text or text != text.strip() or text.startswith(".") or "/" in text or "\\" in text or "\x00" in text
            or text in {".", ".."} or len(text) > MAX_NAME + 10):
        raise NotFound("That app does not exist.")
    return text


def _app_dir(vault: Path, app_id: Any) -> Path:
    """The app's folder, which must exist and stay inside `Vault/Apps/`."""
    name = _check_id(app_id)
    root = apps_root(vault)
    folder = root / name
    if not folder.exists() and root.is_dir():
        # App names match without regard to case on every system, as on macOS and Windows disks.
        folder = root / next((n for n in os.listdir(root) if n.lower() == name.lower()), name)
    try:
        real = folder.resolve()
    except (OSError, RuntimeError) as exc:
        raise NotFound("That app does not exist.") from exc
    if real.parent != root.resolve() or not real.is_dir():
        raise NotFound("That app does not exist.")
    if not (real / PAGE).is_file() and not (real / MANIFEST).is_file():
        raise NotFound("That app does not exist.")
    if real.name not in os.listdir(real.parent):
        # A case-insensitive disk found "sales" for "Sales": use the folder's own name.
        real = real.parent / next((n for n in os.listdir(real.parent) if n.lower() == real.name.lower()), real.name)
    return real


def _inside(folder: Path, path: Path) -> bool:
    try:
        real = path.resolve()
    except (OSError, RuntimeError):
        return False
    return folder in real.parents


def check_collection(name: Any) -> str:
    text = str(name or "")
    if not _COLLECTION.match(text):
        raise BadRequest("A collection name is 1 to 40 letters, digits, - or _.")
    return text


def check_record_id(record_id: Any) -> str:
    text = str(record_id or "")
    if not _RECORD_ID.match(text) or text.endswith((".", " ")) or ".." in text or text.lower() in _WINDOWS_NAMES:
        raise BadRequest("A record id is 1 to 80 letters, digits, spaces, dots, - or _.")
    return text


def _collection_dir(folder: Path, collection: str, *, create: bool = False) -> Path:
    path = folder / check_collection(collection)
    if path.exists() and (not path.is_dir() or path.resolve().parent != folder):
        raise BadRequest("That collection is not a folder of this app.")
    if create:
        path.mkdir(exist_ok=True)
    return path


def _record_files(directory: Path, record_id: str) -> list[Path]:
    return [p for p in (directory / f"{record_id}.md", directory / f"{record_id}.json") if p.is_file()]


def rel_of(vault: Path, path: Path) -> str:
    return path.resolve().relative_to(vault.resolve()).as_posix()


# ─────────────────────────────── The manifest ───────────────────────────────


def _read_manifest(folder: Path) -> dict[str, Any]:
    path = folder / MANIFEST
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            data = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            data = {}
    kind = data.get("kind") if data.get("kind") in KINDS else "custom"
    page = folder / PAGE
    changed = page.stat().st_mtime if page.is_file() else (path.stat().st_mtime if path.is_file() else time.time())
    return {
        "name": str(data.get("name") or folder.name)[:MAX_NAME + 20],
        "kind": kind,
        "description": str(data.get("description") or "")[:MAX_DESCRIPTION],
        "createdAt": int(data.get("createdAt") or changed * 1000),
        "updatedAt": int(data.get("updatedAt") or changed * 1000),
        "source": str(data.get("source") or ""),
    }


def _write_manifest(folder: Path, manifest: dict[str, Any]) -> None:
    keep = {k: manifest[k] for k in ("name", "kind", "description", "createdAt", "updatedAt", "source") if manifest.get(k) not in (None, "")}
    vaultfs._atomic_write(folder / MANIFEST, (json.dumps(keep, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def _fits(folder: Path) -> dict[str, Any]:
    """Where the page fits (apppage.phone_fit, apppage.fits_computer): the fit icons in Apps.
    `fitsPhone` stays for pages and clients from before `fits`."""
    page = folder / PAGE
    try:
        html = page.read_text(encoding="utf-8", errors="replace") if page.is_file() else ""
    except OSError:
        html = ""
    fits = {"computer": apppage.fits_computer(html), "phone": apppage.phone_fit(html)}
    return {"fits": fits, "fitsPhone": fits["phone"] == "fits"}


def _summary(vault: Path, folder: Path) -> dict[str, Any]:
    manifest = _read_manifest(folder)
    return {
        "id": folder.name,
        **manifest,
        "kindLabel": KIND_LABELS[manifest["kind"]],
        "folder": f"{APPS}/{folder.name}",
        "display": f"Vault/{APPS}/{folder.name}",
        **_fits(folder),
    }


# ─────────────────────────────── Apps ───────────────────────────────


def list_apps(vault: Path) -> list[dict[str, Any]]:
    root = apps_root(vault)
    if not root.is_dir():
        return []
    out = []
    for entry in sorted(os.scandir(root), key=lambda e: e.name.lower()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        try:
            folder = _app_dir(vault, entry.name)
        except NotFound:
            continue
        out.append(_summary(vault, folder))
    out.sort(key=lambda a: a["updatedAt"], reverse=True)
    return out


def get_app(vault: Path, app_id: str) -> dict[str, Any]:
    folder = _app_dir(vault, app_id)
    page = folder / PAGE
    html = page.read_text(encoding="utf-8", errors="replace") if page.is_file() else ""
    return {**_summary(vault, folder), "html": html, "versions": versions(vault, app_id)}


def _free_name(root: Path, name: str) -> str:
    taken = {n.lower() for n in os.listdir(root)} if root.is_dir() else set()
    candidate, n = name, 2
    while candidate.lower() in taken:
        candidate = f"{name} {n}"
        n += 1
        if n > 500:
            raise BadRequest("There are too many apps with that name.")
    return candidate


def create_app(vault: Path, name: Any, kind: str, html: str, *, description: str = "", source: str = "") -> dict[str, Any]:
    """A new app folder under a free name, with its page and manifest."""
    if kind not in KINDS:
        raise BadRequest("That kind of app is not known.")
    root = apps_root(vault, create=True)
    folder_name = _free_name(root, clean_name(name))
    folder = root / folder_name
    folder.mkdir()
    stamp = now_ms()
    _write_page_file(folder, html)
    _write_manifest(folder, {"name": str(name).strip()[:MAX_NAME] or folder_name, "kind": kind,
                             "description": str(description or "").strip()[:MAX_DESCRIPTION],
                             "createdAt": stamp, "updatedAt": stamp, "source": check_source(vault, source) if source else ""})
    return _summary(vault, folder)


def update_app(vault: Path, app_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Rename (the folder too), describe, or point a dashboard at a Vault file."""
    folder = _app_dir(vault, app_id)
    manifest = _read_manifest(folder)
    if "description" in changes:
        manifest["description"] = str(changes.get("description") or "").strip()[:MAX_DESCRIPTION]
    if "source" in changes:
        raw = str(changes.get("source") or "").strip()
        manifest["source"] = check_source(vault, raw) if raw else ""
    if "name" in changes:
        wanted = clean_name(changes.get("name"))
        manifest["name"] = str(changes.get("name")).strip()[:MAX_NAME]
        if wanted != folder.name:
            root = apps_root(vault)
            target = root / _free_name(root, wanted) if wanted.lower() != folder.name.lower() else root / wanted
            os.rename(folder, target)
            folder = target
    manifest["updatedAt"] = now_ms()
    _write_manifest(folder, manifest)
    return _summary(vault, folder)


def delete_app(vault: Path, app_id: str) -> dict[str, Any]:
    """The whole folder into the Vault's trash, where Obsidian keeps deleted files."""
    folder = _app_dir(vault, app_id)
    return vaultfs.trash(vault, f"{APPS}/{folder.name}")


# ─────────────────────────────── The page and its versions ───────────────────────────────


def _write_page_file(folder: Path, html: str) -> None:
    data = str(html or "").encode("utf-8")
    if len(data) > MAX_PAGE_BYTES:
        raise BadRequest("That page is too large (over 600 KB).")
    vaultfs._atomic_write(folder / PAGE, data)


def _versions_dir(folder: Path) -> Path:
    return folder / VERSIONS


def _version_index(folder: Path) -> list[dict[str, Any]]:
    path = _versions_dir(folder) / "index.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and re.fullmatch(r"\d{10,16}(-\d+)?", str(item.get("id") or "")):
            out.append({"id": str(item["id"]), "at": int(item.get("at") or 0), "note": str(item.get("note") or "")[:200],
                        **({"key": str(item["key"])[:80]} if item.get("key") else {})})
    return [v for v in out if (_versions_dir(folder) / f"{v['id']}.html").is_file()]


def _save_index(folder: Path, items: list[dict[str, Any]]) -> None:
    directory = _versions_dir(folder)
    directory.mkdir(exist_ok=True)
    vaultfs._atomic_write(directory / "index.json", (json.dumps(items, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))


def versions(vault: Path, app_id: str) -> list[dict[str, Any]]:
    """Earlier pages, newest first: `{id, at, note, key?}`."""
    return list(reversed(_version_index(_app_dir(vault, app_id))))


def _keep_version(folder: Path, note: str, key: str = "") -> dict[str, Any] | None:
    page = folder / PAGE
    if not page.is_file():
        return None
    items = _version_index(folder)
    if key and items and items[-1].get("key") == key:
        # The same change goes on (one chat answer, several edits): its version
        # already holds the page from before it, so one Undo takes it all back.
        return items[-1]
    stamp = now_ms()
    vid = str(stamp)
    taken = {v["id"] for v in items}
    n = 1
    while vid in taken:
        vid = f"{stamp}-{n}"
        n += 1
    directory = _versions_dir(folder)
    directory.mkdir(exist_ok=True)
    shutil.copyfile(page, directory / f"{vid}.html")
    entry = {"id": vid, "at": stamp, "note": str(note or "")[:200], **({"key": key[:80]} if key else {})}
    items.append(entry)
    for old in items[:-KEEP_VERSIONS]:
        (directory / f"{old['id']}.html").unlink(missing_ok=True)
    _save_index(folder, items[-KEEP_VERSIONS:])
    return entry


def set_page(vault: Path, app_id: str, html: str, *, note: str = "", keep: bool = True, key: str = "") -> dict[str, Any]:
    """Write a new page. With `keep`, the page it replaces becomes a version
    first; changes with the same `key` (one chat answer) share one version."""
    folder = _app_dir(vault, app_id)
    if keep:
        _keep_version(folder, note, key)
    _write_page_file(folder, html)
    manifest = _read_manifest(folder)
    manifest["updatedAt"] = now_ms()
    _write_manifest(folder, manifest)
    return get_app(vault, app_id)


def _version_html(folder: Path, version_id: str) -> str:
    if not re.fullmatch(r"\d{10,16}(-\d+)?", str(version_id or "")):
        raise NotFound("That version does not exist.")
    path = _versions_dir(folder) / f"{version_id}.html"
    if not path.is_file():
        raise NotFound("That version does not exist.")
    return path.read_text(encoding="utf-8", errors="replace")


def undo(vault: Path, app_id: str) -> dict[str, Any]:
    """Put back the page from before the last change, and drop that version."""
    folder = _app_dir(vault, app_id)
    items = _version_index(folder)
    if not items:
        raise BadRequest("There is nothing to undo.")
    last = items[-1]
    html = _version_html(folder, last["id"])
    _write_page_file(folder, html)
    (_versions_dir(folder) / f"{last['id']}.html").unlink(missing_ok=True)
    _save_index(folder, items[:-1])
    manifest = _read_manifest(folder)
    manifest["updatedAt"] = now_ms()
    _write_manifest(folder, manifest)
    return get_app(vault, app_id)


def undo_change(vault: Path, app_id: str, key: str) -> dict[str, Any]:
    """Take back the change with this key (one chat answer): Undo when it is the
    latest, else go back to the page from before it (which can be undone)."""
    folder = _app_dir(vault, app_id)
    items = _version_index(folder)
    found = next((v for v in reversed(items) if key and v.get("key") == key), None)
    if found is None:
        raise BadRequest("That change can't be undone any more.")
    if found is items[-1]:
        return undo(vault, app_id)
    return restore(vault, app_id, found["id"])


def restore(vault: Path, app_id: str, version_id: str) -> dict[str, Any]:
    """Go back to any earlier page. The page it replaces is kept, so this can be undone."""
    folder = _app_dir(vault, app_id)
    html = _version_html(folder, version_id)
    when = next((v["at"] for v in _version_index(folder) if v["id"] == version_id), 0)
    label = dt.datetime.fromtimestamp(when / 1000).strftime("%b %d, %H:%M") if when else "an earlier version"
    return set_page(vault, app_id, html, note=f"Before going back to {label}")


# ─────────────────────────────── Records ───────────────────────────────


def _plain(value: Any) -> bool:
    return value is None or isinstance(value, (str, bool, int, float))


def _front_safe(data: dict[str, Any]) -> bool:
    """Whether every field can be a line of front matter Obsidian reads as a property."""
    for key, value in data.items():
        if not _FIELD.match(key) or key.strip() != key:
            return False
        if isinstance(value, list):
            if not all(_plain(v) and not (isinstance(v, str) and "\n" in v) for v in value):
                return False
        elif not _plain(value) or (isinstance(value, str) and "\n" in value):
            return False
    return True


def _clean_value(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        raise BadRequest("A record's fields are nested too deeply.")
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if len(value) > MAX_LIST_ITEMS:
            raise BadRequest(f"A list in a record can hold at most {MAX_LIST_ITEMS} items.")
        return [_clean_value(v, depth + 1) for v in value]
    if isinstance(value, dict):
        if len(value) > MAX_FIELDS:
            raise BadRequest(f"A record can have at most {MAX_FIELDS} fields.")
        return {str(k)[:60]: _clean_value(v, depth + 1) for k, v in value.items()}
    raise BadRequest("A record's fields must be text, numbers, yes or no, lists or objects.")


def clean_record(record: Any) -> tuple[str | None, dict[str, Any], str | None]:
    """`(id or None, data, body or None)` from what a page sent, or BadRequest."""
    if not isinstance(record, dict):
        raise BadRequest("A record must be an object with its fields in data.")
    unknown = set(record) - {"id", "data", "body"}
    if unknown:
        raise BadRequest("A record has only id, data and body.")
    rid = record.get("id")
    rid = check_record_id(rid) if rid not in (None, "") else None
    data = record.get("data", {})
    if not isinstance(data, dict):
        raise BadRequest("A record's data must be an object.")
    if len(data) > MAX_FIELDS:
        raise BadRequest(f"A record can have at most {MAX_FIELDS} fields.")
    data = {str(k): _clean_value(v) for k, v in data.items()}
    if any(not k or len(k) > 60 for k in data):
        raise BadRequest("A field name is 1 to 60 characters.")
    body = record.get("body")
    if body is not None and not isinstance(body, str):
        raise BadRequest("A record's body must be text.")
    size = len(json.dumps(data, ensure_ascii=False).encode("utf-8")) + len((body or "").encode("utf-8"))
    if size > MAX_RECORD_BYTES:
        raise BadRequest("That record is too large (over 250 KB).")
    if body is not None and not _front_safe(data):
        raise BadRequest("A record with text keeps plain fields only (text, numbers, yes or no, or lists of them).")
    return rid, data, body


def _yaml_value(value: Any) -> str:
    if isinstance(value, str) and (re.fullmatch(r"[-+]?(?:\d[\d_]*\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|0[xXoO][0-9a-fA-F]+", value)
                                   or value.lower() in {"true", "false", "null", "~", "yes", "no", "on", "off"}):
        return json.dumps(value, ensure_ascii=False)
    return vaultfs._yaml_scalar(value)


def dump_markdown(data: dict[str, Any], body: str) -> str:
    lines = []
    for key, value in data.items():
        if isinstance(value, list):
            lines.append(f"{key}: []" if not value else f"{key}:")
            lines.extend(f"  - {_yaml_value(v)}" for v in value)
        else:
            text = _yaml_value(value)
            lines.append(f"{key}: {text}" if text else f"{key}:")
    head = "---\n" + "\n".join(lines) + "\n---\n" if lines else ""
    return head + (body or "")


def _read_value(raw: str) -> Any:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    lower = value.lower()
    if lower in {"true", "false"}:
        return lower == "true"
    if lower in {"null", "~", ""}:
        return None
    if _NUMBER.match(value):
        return float(value) if "." in value else int(value)
    return value


def parse_markdown(text: str) -> tuple[dict[str, Any], str]:
    """Front matter as typed values (numbers, yes or no, lists), and the body."""
    match = vaultfs._FRONT.match(text or "")
    if not match:
        return {}, text or ""
    data: dict[str, Any] = {}
    bare: set[str] = set()
    key = None
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        dashed = re.match(r"^\s+-\s+(.*)$", line) or re.match(r"^-\s+(.*)$", line)
        if dashed and key is not None and isinstance(data.get(key), list):
            data[key].append(_read_value(dashed.group(1)))
            continue
        found = vaultfs._KEY_LINE.match(line)
        if not found or line[:1].isspace():
            continue
        key, raw = found.group(1).strip(), (found.group(2) or "").strip()
        if raw == "":
            data[key] = []
            bare.add(key)
        elif raw.startswith("[") and raw.endswith("]") and not raw.startswith("[["):
            data[key] = [_read_value(p) for p in vaultfs._split_inline_list(raw[1:-1])]
        else:
            data[key] = _read_value(raw)
    # `key:` with no items under it is an empty field; an empty list is written `key: []`.
    for name in bare:
        if data.get(name) == []:
            data[name] = None
    return data, text[match.end():]


def _read_record(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > MAX_RECORD_BYTES * 2:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    stamp = int(path.stat().st_mtime * 1000)
    if path.suffix == ".md":
        data, body = parse_markdown(text)
        return {"id": path.stem, "data": data, "body": body.lstrip("\n"), "updatedAt": stamp}
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        data = {"value": data}
    return {"id": path.stem, "data": data, "updatedAt": stamp}


def _collections(folder: Path) -> list[str]:
    out = []
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        if entry.is_dir(follow_symlinks=False) and _COLLECTION.match(entry.name):
            out.append(entry.name)
        if len(out) >= MAX_COLLECTIONS:
            break
    return out


def list_records(vault: Path, app_id: str, collection: str) -> list[dict[str, Any]]:
    folder = _app_dir(vault, app_id)
    directory = _collection_dir(folder, collection)
    if not directory.is_dir():
        return []
    out = []
    for entry in sorted(os.scandir(directory), key=lambda e: e.name):
        if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
            continue
        path = Path(entry.path)
        if path.suffix not in (".md", ".json") or not _RECORD_ID.match(path.stem):
            continue
        record = _read_record(path)
        if record is not None:
            out.append(record)
        if len(out) >= MAX_RECORDS:
            break
    return out


def all_records(vault: Path, app_id: str) -> dict[str, list[dict[str, Any]]]:
    folder = _app_dir(vault, app_id)
    return {name: list_records(vault, app_id, name) for name in _collections(folder)}


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9 _-]+", " ", text)
    cleaned = " ".join(cleaned.split())[:60].strip(" .-_")
    return cleaned


def _new_id(directory: Path, data: dict[str, Any]) -> str:
    title = next((str(data[k]) for k in ("title", "name") if isinstance(data.get(k), str) and data[k].strip()), "")
    base = _slug(title)
    if not base or not _RECORD_ID.match(base) or base.lower() in _WINDOWS_NAMES:
        base = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    taken = {p.stem.lower() for p in directory.iterdir()} if directory.is_dir() else set()
    candidate, n = base, 2
    while candidate.lower() in taken:
        candidate = f"{base} {n}"
        n += 1
    return candidate


def save_record(vault: Path, app_id: str, collection: str, record: Any) -> dict[str, Any]:
    """Create or replace one record. A record with `body` is markdown, else JSON."""
    folder = _app_dir(vault, app_id)
    rid, data, body = clean_record(record)
    directory = _collection_dir(folder, collection, create=True)
    if not directory.resolve().parent == folder:
        raise BadRequest("That collection is not a folder of this app.")
    rid = rid or _new_id(directory, data)
    if body is not None:
        target = directory / f"{rid}.md"
        payload = dump_markdown(data, body)
    else:
        target = directory / f"{rid}.json"
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if target.exists() and not _inside(folder, target):
        raise BadRequest("That record is outside the app's folder.")
    if target.is_symlink():
        raise BadRequest("That record is a link; it can't be changed here.")
    vaultfs._atomic_write(target, payload.encode("utf-8"))
    for other in _record_files(directory, rid):
        if other != target:
            other.unlink()
    saved = _read_record(target) or {"id": rid, "data": data}
    return {**saved, "path": rel_of(vault, target)}


def rename_record(vault: Path, app_id: str, collection: str, record_id: str, new_id: str | None = None) -> dict[str, Any]:
    """Give a record's file a new name: `new_id`, or one made from its title,
    so a note named "Untitled" that became "Supplier call" is that file in the Vault."""
    folder = _app_dir(vault, app_id)
    rid = check_record_id(record_id)
    directory = _collection_dir(folder, collection)
    files = [p for p in _record_files(directory, rid) if _inside(folder, p) and not p.is_symlink()] if directory.is_dir() else []
    if not files:
        raise NotFound("That record does not exist.")
    current = _read_record(files[0]) or {"data": {}}
    data = current.get("data") or {}
    if new_id:
        wanted = check_record_id(new_id)
        if wanted.lower() != rid.lower() and _record_files(directory, wanted):
            raise BadRequest("There is already a record with that name.")
    else:
        slug = _slug(str(data.get("title") or data.get("name") or ""))
        if not slug or not _RECORD_ID.match(slug) or slug.lower() in _WINDOWS_NAMES or slug.lower() == rid.lower():
            return {**current, "path": rel_of(vault, files[0]), "from": rid}
        wanted = _new_id(directory, data)
    if wanted == rid:
        return {**current, "path": rel_of(vault, files[0]), "from": rid}
    for path in files:
        os.rename(path, directory / f"{wanted}{path.suffix}")
    moved = directory / f"{wanted}{files[0].suffix}"
    return {**(_read_record(moved) or {"id": wanted}), "path": rel_of(vault, moved), "from": rid,
            "oldPath": rel_of(vault, directory) + "/" + files[0].name}


def delete_record(vault: Path, app_id: str, collection: str, record_id: str) -> dict[str, Any]:
    """Into the Vault's trash, as deleting a note does."""
    folder = _app_dir(vault, app_id)
    rid = check_record_id(record_id)
    directory = _collection_dir(folder, collection)
    files = [p for p in _record_files(directory, rid) if _inside(folder, p)] if directory.is_dir() else []
    if not files:
        raise NotFound("That record does not exist.")
    trashed = [vaultfs.trash(vault, rel_of(vault, p))["trashed_as"] for p in files]
    return {"id": rid, "trashed": trashed, "paths": [rel_of(vault, directory) + "/" + p.name for p in files]}


# ─────────────────────────────── A data source ───────────────────────────────

SOURCE_SUFFIXES = (".csv", ".tsv", ".xlsx", ".xlsm", ".json")


def check_source(vault: Path, rel: str) -> str:
    """A Vault file a dashboard reads its rows from, as a Vault path."""
    text = str(rel or "").strip().removeprefix("Vault/").strip("/")
    path = vaultfs.safe_path(vault, text)
    if path.suffix.lower() not in SOURCE_SUFFIXES:
        raise BadRequest("A data file is a CSV, Excel or JSON file.")
    if not path.is_file():
        raise BadRequest(f"There is no file at Vault/{text}.")
    return rel_of(vault, path)


def _number(cell: Any) -> Any:
    if isinstance(cell, (int, float)) and not isinstance(cell, bool):
        return cell
    if isinstance(cell, (dt.date, dt.datetime)):
        return cell.isoformat()
    text = "" if cell is None else str(cell).strip()
    plain = text.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text) else text
    if _NUMBER.match(plain) or re.fullmatch(r"-?\d+\.\d+", plain) or re.fullmatch(r"-?\d+", plain):
        return float(plain) if "." in plain else int(plain)
    return text


def _table(rows: list[list[Any]]) -> tuple[list[str], list[dict[str, Any]], int]:
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        return [], [], 0
    head = [str(c).strip() if c not in (None, "") else f"Column {i + 1}" for i, c in enumerate(rows[0])]
    seen: dict[str, int] = {}
    columns = []
    for name in head:
        seen[name] = seen.get(name, 0) + 1
        columns.append(name if seen[name] == 1 else f"{name} {seen[name]}")
    body = rows[1:]
    out = [{columns[i]: _number(row[i]) if i < len(row) else "" for i in range(len(columns))} for row in body[:MAX_SOURCE_ROWS]]
    return columns, out, len(body)


def read_source(vault: Path, rel: str) -> dict[str, Any]:
    """`{name, path, columns, rows, total}` from a CSV, Excel or JSON file in the Vault."""
    from src import office

    path = vaultfs.safe_path(vault, rel)
    if not path.is_file():
        return {"name": Path(rel).name, "path": rel, "columns": [], "rows": [], "total": 0, "error": f"Vault/{rel} is missing."}
    if path.stat().st_size > MAX_SOURCE_BYTES:
        return {"name": path.name, "path": rel, "columns": [], "rows": [], "total": 0, "error": f"{path.name} is over 20 MB."}
    suffix = path.suffix.lower()
    try:
        if suffix in (".csv", ".tsv"):
            text, _ = office._decode(path.read_bytes(), path.name)
            delimiter = "\t" if suffix == ".tsv" else (csv.Sniffer().sniff(text[:4000], ",;\t").delimiter if text.strip() else ",")
            columns, rows, total = _table([list(r) for r in csv.reader(io.StringIO(text), delimiter=delimiter)])
        elif suffix in (".xlsx", ".xlsm"):
            book, _ = office._load_xlsx(path, read_only=True, data_only=True)
            try:
                sheet = book.worksheets[0]
                grid = []
                for row in sheet.iter_rows(values_only=True):
                    grid.append(list(row))
                    if len(grid) > MAX_SOURCE_ROWS + 1:
                        break
            finally:
                book.close()
            columns, rows, total = _table(grid)
        else:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            items = loaded if isinstance(loaded, list) else next((v for v in loaded.values() if isinstance(v, list)), []) if isinstance(loaded, dict) else []
            rows = [r for r in items if isinstance(r, dict)][:MAX_SOURCE_ROWS]
            columns = list(dict.fromkeys(k for r in rows for k in r))
            total = len(items)
    except (csv.Error, ValueError, OSError, KeyError, IndexError) as exc:
        return {"name": path.name, "path": rel, "columns": [], "rows": [], "total": 0, "error": f"{path.name} could not be read: {exc.__class__.__name__}."}
    except Exception as exc:  # noqa: BLE001  openpyxl raises its own kinds for a broken file
        return {"name": path.name, "path": rel, "columns": [], "rows": [], "total": 0, "error": f"{path.name} could not be read: {exc.__class__.__name__}."}
    return {"name": path.name, "path": rel, "columns": columns, "rows": rows, "total": total}


# ─────────────────────────────── Data files ───────────────────────────────

_DATA_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")


def check_data_name(name: Any) -> str:
    text = str(name or "").strip()
    stem = text[: -len(Path(text).suffix)] if Path(text).suffix.lower() in DATA_SUFFIXES else text
    if not _DATA_NAME.match(stem) or stem.lower() in _WINDOWS_NAMES:
        raise BadRequest("A data file's name is 1 to 40 letters, digits, - or _, like monthly or by_country.")
    return stem


def _data_dir(folder: Path, *, create: bool = False) -> Path:
    path = folder / DATA
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise BadRequest("The app's _data folder is not a plain folder.")
    if create:
        path.mkdir(exist_ok=True)
    return path


def _data_files(folder: Path) -> list[Path]:
    directory = folder / DATA
    if not directory.is_dir() or directory.is_symlink():
        return []
    out = [p for p in sorted(directory.iterdir(), key=lambda p: p.name.lower())
           if p.is_file() and not p.is_symlink() and p.suffix.lower() in DATA_SUFFIXES and _DATA_NAME.match(p.stem)]
    return out[:MAX_DATA_FILES]


def data_files(vault: Path, app_id: str) -> list[dict[str, Any]]:
    """`[{name, file, path, bytes}]`: the app's data files."""
    folder = _app_dir(vault, app_id)
    return [{"name": p.stem, "file": p.name, "path": rel_of(vault, p), "bytes": p.stat().st_size} for p in _data_files(folder)]


def read_data(vault: Path, app_id: str) -> dict[str, dict[str, Any]]:
    """Every data file's rows, by name: `{name: {name, path, columns, rows, total}}`."""
    folder = _app_dir(vault, app_id)
    out: dict[str, dict[str, Any]] = {}
    for path in _data_files(folder):
        if path.stem in out:
            continue
        found = read_source(vault, rel_of(vault, path))
        out[path.stem] = {**found, "name": path.stem}
    return out


def _rows(rows: Any) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or not rows:
        raise BadRequest("Give the rows as a list of objects, like [{\"month\": \"2010-11\", \"revenue\": 1161817}].")
    clean = []
    for row in rows[:MAX_SOURCE_ROWS]:
        if not isinstance(row, dict):
            raise BadRequest("Each row is an object of column names and values.")
        clean.append({str(k)[:80]: (v if _plain(v) else json.dumps(v, ensure_ascii=False)) for k, v in row.items()})
    if len(rows) > MAX_SOURCE_ROWS:
        raise BadRequest(f"A data file holds at most {MAX_SOURCE_ROWS:,} rows. Work out totals first.")
    return clean


def write_data(vault: Path, app_id: str, name: Any, *, rows: Any = None, source: str = "") -> dict[str, Any]:
    """Save a data file: `rows` as JSON, or a copy of a CSV or JSON file from the
    Vault. It replaces a data file of the same name."""
    folder = _app_dir(vault, app_id)
    stem = check_data_name(name)
    directory = _data_dir(folder, create=True)
    if source:
        rel = check_source(vault, source)
        origin = vaultfs.safe_path(vault, rel)
        suffix = origin.suffix.lower()
        if suffix not in DATA_SUFFIXES:
            raise BadRequest("Copy a CSV or JSON file, or give the rows. An Excel file is read with run_python first.")
        data = origin.read_bytes()
    else:
        suffix = ".json"
        data = (json.dumps(_rows(rows), ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > MAX_DATA_BYTES:
        raise BadRequest("That data file is over 2 MB. Work out totals first, so the page stays quick.")
    existing = [p for p in _data_files(folder) if p.stem == stem]
    if not existing and len(_data_files(folder)) >= MAX_DATA_FILES:
        raise BadRequest(f"An app holds at most {MAX_DATA_FILES} data files.")
    target = directory / f"{stem}{suffix}"
    vaultfs._atomic_write(target, data)
    for other in existing:
        if other != target:
            other.unlink()
    found = read_source(vault, rel_of(vault, target))
    if found.get("error"):
        target.unlink(missing_ok=True)
        raise BadRequest(found["error"])
    return {"name": stem, "file": target.name, "path": rel_of(vault, target), "columns": found["columns"], "total": found["total"]}


def delete_data(vault: Path, app_id: str, name: Any) -> dict[str, Any]:
    folder = _app_dir(vault, app_id)
    stem = check_data_name(name)
    found = [p for p in _data_files(folder) if p.stem == stem]
    if not found:
        raise NotFound(f"This app has no data file named {stem}.")
    return vaultfs.trash(vault, rel_of(vault, found[0]))


def data_for(vault: Path, app_id: str) -> dict[str, Any]:
    """What the page is given: its records by collection, its data files, and
    its data source's rows."""
    app = get_app(vault, app_id)
    source = read_source(vault, app["source"]) if app["source"] else None
    return {"app": {"id": app["id"], "name": app["name"], "kind": app["kind"]}, "records": all_records(vault, app_id),
            "data": read_data(vault, app_id), "source": source}
