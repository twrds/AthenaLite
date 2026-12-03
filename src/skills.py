"""Skills: folders in the Agent Skills format, kept in `<data>/skills/<name>/`.

A skill is a folder with a `SKILL.md`: front matter with a `name` (lowercase
letters, digits and hyphens, at most 64) and a `description` (what it does
and when to use it), then the instructions in markdown. Other files beside it
(references, templates, scripts) are kept with it and read on demand.

Installing never trusts what comes in:

- From a GitHub link (a repository, a folder, or a SKILL.md, also on
  raw.githubusercontent.com): the folder's file list is read from GitHub's
  API and the files from its raw host, over https, through the network guard
  with redirects checked hop by hop (src/reader.py), logged as "skill".
- From a folder on this computer, or a zip file.

Every path is checked (no absolute paths, no "..", no links, hidden files
are left out), and there are limits on the number of files, each file's size
and the total. Nothing is installed straight away: `stage()` holds what was
found and the page shows it; `install()` installs exactly what was staged.

Using a skill: the chat's system prompt lists the enabled skills by name and
description; the `skill_read` tool loads a SKILL.md or one of its files. A
skill's scripts run only through `run_python`, in the sandbox, never a shell.
On and off and where a skill came from are kept in preferences.
"""

from __future__ import annotations

import io
import os
import posixpath
import re
import secrets
import shutil
import stat
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from sqlalchemy.orm import Session

from core import config, netlog
from core.database import get_pref, now_ms, set_pref
from core.egress import Guard, policy_from
from core.exceptions import AthenaError, BadRequest, NetworkFailure, NotFound

SKILL_FILE = "SKILL.md"
NAME_MAX = 64
DESCRIPTION_MAX = 1024
MAX_FILES = 60
MAX_FILE_BYTES = 500_000
MAX_TOTAL_BYTES = 3_000_000
MAX_ZIP_BYTES = 20_000_000
READ_LIMIT = 60_000
STAGE_SECONDS = 30 * 60
PROMPT_SKILLS = 50
_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_OFF = "skillsOff"
_INFO = "skillsInfo"


def github_api() -> str:
    """GitHub's API. ATHENA_LITE_GITHUB_API points it at a stand-in, for trying installs offline."""
    return os.environ.get("ATHENA_LITE_GITHUB_API", "").rstrip("/") or "https://api.github.com"


def github_raw() -> str:
    return os.environ.get("ATHENA_LITE_GITHUB_RAW", "").rstrip("/") or "https://raw.githubusercontent.com"


def root() -> Path:
    return config.settings.data_dir / "skills"


# SKILL.md.


def split_front(text: str) -> tuple[dict[str, str], str]:
    """Front matter (simple keys, quoted values and > or | blocks) and the body."""
    text = (text or "").lstrip("﻿")
    match = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", text, re.S)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    lines = match.group(1).splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        found = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not found:
            continue
        key, value = found.group(1).lower(), found.group(2).strip()
        if value in (">", "|", ">-", "|-", ">+", "|+") or (value == "" and i < len(lines) and lines[i].startswith((" ", "\t"))):
            block: list[str] = []
            while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            meta[key] = "\n".join(block).strip() if value.startswith("|") else " ".join(b for b in block if b).strip()
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1].replace("\\\"", '"') if value[0] == '"' else value[1:-1].replace("''", "'")
        meta[key] = value
    return meta, text[match.end():]


def slugify(text: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(name) > NAME_MAX:
        cut = name[: NAME_MAX + 1]
        name = cut[: cut.rfind("-")] if "-" in cut else name[:NAME_MAX]
    return name.strip("-")


def valid_name(name: str) -> bool:
    return bool(name) and len(name) <= NAME_MAX and bool(_NAME.match(name))


def humanize(name: str) -> str:
    words = (name or "").replace("-", " ").strip()
    return words[:1].upper() + words[1:]


# Installed skills.


def _folder(name: str) -> Path:
    if not valid_name(name):
        raise NotFound("That skill does not exist.")
    path = root() / name
    if path.is_symlink() or not (path / SKILL_FILE).is_file():
        raise NotFound("That skill does not exist.")
    return path


def _files_of(folder: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if any(part.startswith(".") for part in rel.parts) or path.is_symlink() or not path.is_file():
            continue
        out.append({"path": rel.as_posix(), "size": path.stat().st_size})
        if len(out) >= MAX_FILES * 2:
            break
    return out


def _meta_of(folder: Path) -> dict[str, str]:
    try:
        text = (folder / SKILL_FILE).read_text(encoding="utf-8", errors="replace")[:200_000]
    except OSError:
        return {}
    meta, _ = split_front(text)
    return meta


def _summary(db: Session, folder: Path) -> dict[str, Any]:
    meta = _meta_of(folder)
    off = set(get_pref(db, _OFF, []) or [])
    info = (get_pref(db, _INFO, {}) or {}).get(folder.name) or {}
    files = _files_of(folder)
    return {
        "name": folder.name, "title": humanize(folder.name), "description": str(meta.get("description") or "")[:DESCRIPTION_MAX],
        "enabled": folder.name not in off, "origin": str(info.get("origin") or ""), "source": str(info.get("source") or ""),
        "installedAt": info.get("installedAt"), "files": len(files),
        "hasScripts": any(f["path"].lower().endswith((".py", ".sh", ".js", ".ts")) for f in files),
    }


def _folders() -> list[Path]:
    base = root()
    if not base.is_dir():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir() and not p.is_symlink() and valid_name(p.name) and (p / SKILL_FILE).is_file())


def listing(db: Session) -> list[dict[str, Any]]:
    return [_summary(db, p) for p in _folders()]


def enabled(db: Session) -> list[dict[str, Any]]:
    return [s for s in listing(db) if s["enabled"]]


def read(db: Session, name: str) -> dict[str, Any]:
    folder = _folder(name)
    text = (folder / SKILL_FILE).read_text(encoding="utf-8", errors="replace")
    return {"skill": _summary(db, folder), "text": text[:READ_LIMIT], "files": _files_of(folder)}


def file_path(name: str, rel: str) -> Path:
    """A file of an installed skill, checked to be inside its folder."""
    folder = _folder(name).resolve()
    clean = _clean_rel(rel)
    if clean is None:
        raise BadRequest("Give a file of the skill, like scripts/run.py.")
    path = folder / clean
    if path.is_symlink() or not path.is_file() or folder not in path.resolve().parents:
        raise NotFound(f"The skill {name} has no file {rel}.")
    return path


def read_file_list(name: str) -> list[dict[str, Any]]:
    return _files_of(_folder(name))


def read_file(name: str, rel: str) -> str:
    path = file_path(name, rel)
    data = path.read_bytes()[: READ_LIMIT * 2]
    if b"\x00" in data[:4096]:
        return f"{rel} is a binary file ({path.stat().st_size} bytes). It can be passed to run_python with skill_files."
    text = data.decode("utf-8", errors="replace")
    return text if len(text) <= READ_LIMIT else text[:READ_LIMIT] + f"\n[cut at {READ_LIMIT} characters]"


def set_enabled(db: Session, name: str, on: bool) -> dict[str, Any]:
    folder = _folder(name)
    off = [n for n in (get_pref(db, _OFF, []) or []) if n != name]
    if not on:
        off.append(name)
    set_pref(db, _OFF, off)
    db.commit()
    _publish(name, "enabled")
    return _summary(db, folder)


def remove(db: Session, name: str) -> None:
    folder = _folder(name)
    shutil.rmtree(folder)
    set_pref(db, _OFF, [n for n in (get_pref(db, _OFF, []) or []) if n != name])
    info = dict(get_pref(db, _INFO, {}) or {})
    info.pop(name, None)
    set_pref(db, _INFO, info)
    db.commit()
    _publish(name, "removed")


def _publish(name: str, change: str) -> None:
    from src import live

    live.publish("skills", {"name": name, "change": change})


def prompt_block(skills: list[dict[str, Any]], *, off: int = 0) -> str:
    """The lines the system prompt gets for the enabled skills, and how many
    more are installed (past PROMPT_SKILLS, or turned off): skill_list shows all."""
    if not skills and not off:
        return ""
    count = len(skills) + off
    head = f"{count} skill{'s' if count != 1 else ''} installed"
    if off:
        head += f", {off} of them turned off (not listed here)"
    more = len(skills) - PROMPT_SKILLS
    if more > 0:
        head += f"; {more} more turned on than listed here"
    head += ". skill_list shows every installed skill: check it before saying a skill is or is not installed."
    if not skills:
        return head
    lines = [f"- {s['name']}: {' '.join(s['description'].split())[:300] or humanize(s['name'])}" for s in skills[:PROMPT_SKILLS]]
    return (f"{head}\nSkills you can use. Each is a set of instructions for a kind of task. When a task matches one, load it with "
            "skill_read first and follow it. A skill's scripts run only with run_python (pass them in skill_files).\n" + "\n".join(lines))


# Checking a set of files.


def _clean_rel(raw: str) -> str | None:
    """A relative path inside a skill, or None when it may not be used."""
    text = str(raw or "")
    if not text or "\x00" in text or "\\" in text or len(text) > 300:
        return None
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    parts = text.split("/")
    if any(p in ("", ".", "..") for p in parts[:-1]) or parts[-1] in ("", ".", ".."):
        return None
    if any(re.search(r"[<>:\"|?*\x00-\x1f]", p) for p in parts):
        return None
    return posixpath.join(*parts)


@dataclass
class Bundle:
    name: str
    description: str
    files: dict[str, bytes]
    origin: str
    source: str
    skipped: list[str] = field(default_factory=list)


def _bundle(files: dict[str, bytes], *, origin: str, source: str, skipped: list[str] | None = None,
            fallback_name: str = "") -> Bundle:
    """Check the files and read the skill's name and description."""
    skipped = list(skipped or [])
    clean: dict[str, bytes] = {}
    for rel, data in files.items():
        good = _clean_rel(rel)
        if good is None:
            raise BadRequest(f"The skill has a file with a path that is not allowed: {rel[:120]}")
        if any(part.startswith(".") for part in good.split("/")):
            skipped.append(good)
            continue
        if len(data) > MAX_FILE_BYTES:
            raise BadRequest(f"{good} is too big ({len(data) // 1000} KB). Each file can be up to {MAX_FILE_BYTES // 1000} KB.")
        clean[good] = data
    if SKILL_FILE not in clean:
        raise BadRequest("There is no SKILL.md in it, so it is not a skill.")
    if len(clean) > MAX_FILES:
        raise BadRequest(f"The skill has {len(clean)} files. Up to {MAX_FILES}.")
    total = sum(len(d) for d in clean.values())
    if total > MAX_TOTAL_BYTES:
        raise BadRequest(f"The skill is too big ({total // 1_000_000} MB). Up to {MAX_TOTAL_BYTES // 1_000_000} MB.")
    meta, body = split_front(clean[SKILL_FILE].decode("utf-8", errors="replace"))
    name = str(meta.get("name") or "").strip()
    if not valid_name(name):
        name = slugify(name or fallback_name)
    if not valid_name(name):
        raise BadRequest("The SKILL.md has no usable name. Its front matter needs name: and description:.")
    description = " ".join(str(meta.get("description") or "").split())[:DESCRIPTION_MAX]
    if not description:
        raise BadRequest("The SKILL.md has no description. Its front matter needs name: and description:.")
    if not body.strip():
        raise BadRequest("The SKILL.md has no instructions after its front matter.")
    return Bundle(name=name, description=description, files=clean, origin=origin, source=source, skipped=skipped)


_staged: dict[str, tuple[Bundle, float]] = {}


def stage(bundle: Bundle) -> dict[str, Any]:
    now = time.monotonic()
    for token, (_, at) in list(_staged.items()):
        if now - at > STAGE_SECONDS:
            _staged.pop(token, None)
    token = secrets.token_hex(12)
    _staged[token] = (bundle, now)
    return {"token": token, "skill": preview(bundle)}


def preview(bundle: Bundle) -> dict[str, Any]:
    return {
        "name": bundle.name, "title": humanize(bundle.name), "description": bundle.description, "origin": bundle.origin,
        "source": bundle.source, "files": [{"path": k, "size": len(v)} for k, v in sorted(bundle.files.items())],
        "total": sum(len(v) for v in bundle.files.values()), "skipped": bundle.skipped[:20],
        "exists": (root() / bundle.name / SKILL_FILE).is_file(),
        "hasScripts": any(k.lower().endswith((".py", ".sh", ".js", ".ts")) for k in bundle.files),
    }


def install(db: Session, token: str, *, replace: bool = False) -> dict[str, Any]:
    entry = _staged.get(str(token or ""))
    if entry is None:
        raise BadRequest("That preview is too old. Look at the skill again.")
    bundle = entry[0]
    base = root()
    base.mkdir(parents=True, exist_ok=True)
    target = base / bundle.name
    if target.exists() and not replace:
        raise BadRequest(f"A skill called {bundle.name} is already here. Replace it, or remove it first.")
    temp = base / f".incoming-{secrets.token_hex(6)}"
    try:
        temp.mkdir()
        for rel, data in bundle.files.items():
            path = temp / rel
            if _clean_rel(rel) is None or temp.resolve() not in path.resolve().parents:
                raise BadRequest("A file of the skill would land outside its folder.")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        if target.exists():
            if target.is_symlink():
                target.unlink()
            else:
                shutil.rmtree(target)
        os.replace(temp, target)
    finally:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
    _staged.pop(str(token), None)
    info = dict(get_pref(db, _INFO, {}) or {})
    info[bundle.name] = {"origin": bundle.origin, "source": bundle.source, "installedAt": now_ms()}
    set_pref(db, _INFO, info)
    set_pref(db, _OFF, [n for n in (get_pref(db, _OFF, []) or []) if n != bundle.name])
    db.commit()
    _publish(bundle.name, "installed")
    return _summary(db, target)


# From a folder on this computer, or a zip file.


def _pick_root(paths: list[str]) -> str:
    """The folder holding the SKILL.md closest to the top: '' or 'some/folder'."""
    found = sorted((p for p in paths if posixpath.basename(p) == SKILL_FILE), key=lambda p: (p.count("/"), p))
    if not found:
        raise BadRequest("There is no SKILL.md in it, so it is not a skill.")
    top = posixpath.dirname(found[0])
    same_depth = [p for p in found if p.count("/") == found[0].count("/")]
    if len(same_depth) > 1:
        names = ", ".join(posixpath.dirname(p) or "." for p in same_depth[:8])
        raise BadRequest(f"It holds more than one skill ({names}). Install them one at a time.")
    return top


def from_folder(raw: str) -> Bundle:
    text = str(raw or "").strip()
    if not text:
        raise BadRequest("Type the folder's full path.")
    folder = Path(text).expanduser()
    if not folder.is_absolute():
        raise BadRequest("Use a full folder path, such as ~/Downloads/my-skill.")
    if not folder.is_dir():
        raise BadRequest("That folder does not exist.")
    folder = folder.resolve()
    if folder == root().resolve() or root().resolve() in folder.parents:
        raise BadRequest("That folder is where installed skills live.")
    listed: dict[str, Path] = {}
    skipped: list[str] = []
    for current, dirs, names in os.walk(folder, followlinks=False):
        here = Path(current)
        for d in list(dirs):
            if d.startswith(".") or d in ("node_modules", "__pycache__") or (here / d).is_symlink():
                skipped.append((here / d).relative_to(folder).as_posix() + "/")
                dirs.remove(d)
        for n in names:
            path = here / n
            rel = path.relative_to(folder).as_posix()
            if path.is_symlink():
                skipped.append(rel)
                continue
            listed[rel] = path
            if len(listed) > MAX_FILES * 4:
                raise BadRequest(f"That folder has too many files for a skill (more than {MAX_FILES}).")
    top = _pick_root(list(listed))
    prefix = f"{top}/" if top else ""
    files: dict[str, bytes] = {}
    for rel, path in listed.items():
        if not rel.startswith(prefix):
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            raise BadRequest(f"{rel} is too big. Each file can be up to {MAX_FILE_BYTES // 1000} KB.")
        files[rel[len(prefix):]] = path.read_bytes()
        if len(files) > MAX_FILES:
            raise BadRequest(f"The skill has more than {MAX_FILES} files.")
    return _bundle(files, origin=str(folder / top) if top else str(folder), source="folder", skipped=skipped,
                   fallback_name=Path(top).name if top else folder.name)


def from_zip(data: bytes, filename: str = "skill.zip") -> Bundle:
    if len(data) > MAX_ZIP_BYTES:
        raise BadRequest(f"That zip file is too big. Up to {MAX_ZIP_BYTES // 1_000_000} MB.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise BadRequest("That is not a zip file.") from exc
    entries: dict[str, zipfile.ZipInfo] = {}
    skipped: list[str] = []
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_FILES * 4:
            raise BadRequest(f"That zip file has too many files for a skill (more than {MAX_FILES}).")
        for info in infos:
            if info.is_dir():
                continue
            name = info.filename
            if name.startswith("__MACOSX/") or posixpath.basename(name) == ".DS_Store":
                continue
            if stat.S_ISLNK(info.external_attr >> 16):
                skipped.append(name)
                continue
            if _clean_rel(name) is None:
                raise BadRequest(f"The zip file has a path that is not allowed: {name[:120]}")
            entries[name] = info
        top = _pick_root(list(entries))
        prefix = f"{top}/" if top else ""
        files: dict[str, bytes] = {}
        total = 0
        for name, info in entries.items():
            if not name.startswith(prefix):
                continue
            if info.file_size > MAX_FILE_BYTES:
                raise BadRequest(f"{name} is too big. Each file can be up to {MAX_FILE_BYTES // 1000} KB.")
            with archive.open(info) as handle:
                body = handle.read(MAX_FILE_BYTES + 1)
            if len(body) > MAX_FILE_BYTES:
                raise BadRequest(f"{name} is too big. Each file can be up to {MAX_FILE_BYTES // 1000} KB.")
            total += len(body)
            if total > MAX_TOTAL_BYTES:
                raise BadRequest(f"The skill is too big. Up to {MAX_TOTAL_BYTES // 1_000_000} MB.")
            files[name[len(prefix):]] = body
    stem = Path(filename or "skill.zip").stem
    return _bundle(files, origin=filename or "a zip file", source="zip", skipped=skipped,
                   fallback_name=Path(top).name if top else stem)


# From GitHub.


@dataclass
class Source:
    owner: str
    repo: str
    ref: str
    path: str


def parse_github(link: str) -> Source | None:
    """github.com/owner/repo[/tree|blob/ref/path] or raw.githubusercontent.com/owner/repo/ref/path."""
    text = (link or "").strip()
    if not re.match(r"^https?://", text, re.I):
        text = "https://" + text
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    segs = [s for s in parts.path.split("/") if s]
    if host in ("github.com", "www.github.com"):
        if len(segs) < 2:
            return None
        owner, repo = segs[0], segs[1].removesuffix(".git")
        if len(segs) >= 4 and segs[2] in ("tree", "blob"):
            ref, path = segs[3], "/".join(segs[4:])
        elif len(segs) == 2:
            ref, path = "", ""
        else:
            return None
    elif host == "raw.githubusercontent.com":
        if len(segs) < 3:
            return None
        owner, repo = segs[0], segs[1]
        if segs[2] == "refs" and len(segs) >= 5 and segs[3] == "heads":
            ref, path = segs[4], "/".join(segs[5:])
        else:
            ref, path = segs[2], "/".join(segs[3:])
    else:
        return None
    name_ok = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
    if not (name_ok.match(owner) and name_ok.match(repo)) or owner in (".", "..") or repo in (".", ".."):
        return None
    if path and posixpath.basename(path).lower() == "skill.md":
        path = posixpath.dirname(path)
    path = path.strip("/")
    if path and _clean_rel(path) is None:
        return None
    return Source(owner=owner, repo=repo, ref=ref, path=path)


def _guard(db: Session) -> Guard:
    # Pasting the link and pressing Learn turns that one place on.
    return Guard(policy_from(get_pref(db, "networkPolicy", "open")), endpoint_enabled=True,
                 allowed_hosts=frozenset(get_pref(db, "allowedHosts", []) or []))


async def _get(client: httpx.AsyncClient, url: str, guard: Guard, *, max_bytes: int, what: str) -> bytes:
    from src import reader

    fetched = await reader.request(client, "GET", url, guard, max_bytes=max_bytes, label=what,
                                   headers={"Accept": "application/vnd.github+json" if "/repos/" in url else "*/*"})
    if fetched.status == 404:
        raise NotFound("GitHub has nothing at that link. Check it; a private repository cannot be read.")
    if fetched.status == 403 and b"rate limit" in fetched.body.lower():
        raise BadRequest("GitHub's limit for requests without an account is used up for now (60 an hour). Try again later.")
    if fetched.status >= 400:
        raise NetworkFailure(f"GitHub answered HTTP {fetched.status}.")
    if fetched.cut:
        raise BadRequest(f"{what[:1].upper() + what[1:]} is too big.")
    return fetched.body


#: For tests: the transport GitHub is reached through when a caller gives none.
TRANSPORT: httpx.AsyncBaseTransport | None = None
#: Skills one browse reads the description of.
BROWSE_MAX = 40


def _client(transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(trust_env=False, transport=transport or TRANSPORT, follow_redirects=False,
                             timeout=httpx.Timeout(30.0, connect=10.0),
                             headers={"User-Agent": f"ProjectAthena/{config.VERSION}", "Accept-Encoding": "identity"})


async def _tree(client: httpx.AsyncClient, guard: Guard, source: Source) -> tuple[str, dict[str, int]]:
    """The branch a link reads, and every file in the repository with its size."""
    import json

    repo_url = f"{github_api()}/repos/{quote(source.owner)}/{quote(source.repo)}"
    ref = source.ref
    if not ref:
        info = json.loads(await _get(client, repo_url, guard, max_bytes=500_000, what="the repository"))
        ref = str(info.get("default_branch") or "main")
    if not re.match(r"^[A-Za-z0-9_./-]{1,200}$", ref) or ".." in ref:
        raise BadRequest("That link names a branch that cannot be read.")
    tree_url = f"{repo_url}/git/trees/{quote(ref, safe='')}?recursive=1"
    tree = json.loads(await _get(client, tree_url, guard, max_bytes=8_000_000, what="the list of files"))
    blobs = {str(e.get("path")): int(e.get("size") or 0) for e in tree.get("tree") or []
             if isinstance(e, dict) and e.get("type") == "blob" and isinstance(e.get("path"), str)}
    return ref, blobs


async def browse(db: Session, link: str, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """Every skill at a GitHub link (one, or a folder or repository of many),
    with its name and description read from its SKILL.md. Nothing is installed."""
    import asyncio

    source = parse_github(link)
    if source is None:
        raise BadRequest("That is not a GitHub link to a skill: a repository, a folder or a SKILL.md.")
    guard = _guard(db)
    raw = github_raw()
    with netlog.purpose("skill"):
        async with _client(transport) as client:
            ref, blobs = await _tree(client, guard, source)
            prefix = f"{source.path}/" if source.path else ""
            folders = sorted({posixpath.dirname(p) for p in blobs if posixpath.basename(p) == SKILL_FILE
                              and (p.startswith(prefix) or p == f"{prefix}{SKILL_FILE}")
                              and not any(part.startswith(".") for part in p.split("/"))},
                             key=lambda d: (d.count("/"), d))
            if not folders:
                raise BadRequest("There is no SKILL.md at that link, so it holds no skills.")
            page = f"https://github.com/{source.owner}/{source.repo}/tree/{ref}"
            shown = folders[:BROWSE_MAX]

            async def one(folder: str) -> dict[str, Any]:
                inner = f"{folder}/" if folder else ""
                files = {p[len(inner):]: size for p, size in blobs.items() if p.startswith(inner)
                         and not any(part.startswith(".") for part in p[len(inner):].split("/"))}
                item: dict[str, Any] = {"path": folder, "link": f"{page}/{folder}" if folder else page,
                                        "files": len(files), "size": sum(files.values()),
                                        "hasScripts": any(k.lower().endswith((".py", ".sh", ".js", ".ts")) for k in files)}
                url = f"{raw}/{quote(source.owner)}/{quote(source.repo)}/{quote(ref, safe='/')}/{quote(inner + SKILL_FILE, safe='/')}"
                try:
                    meta, _body = split_front((await _get(client, url, guard, max_bytes=MAX_FILE_BYTES, what=SKILL_FILE)).decode("utf-8", "replace"))
                except AthenaError as exc:
                    meta = {}
                    item["problem"] = exc.message
                name = str(meta.get("name") or "").strip()
                item["name"] = name if valid_name(name) else slugify(name or posixpath.basename(folder) or source.repo)
                item["description"] = " ".join(str(meta.get("description") or "").split())[:DESCRIPTION_MAX]
                item["installed"] = (root() / item["name"] / SKILL_FILE).is_file()
                if len(files) > MAX_FILES or item["size"] > MAX_TOTAL_BYTES:
                    item["problem"] = "Too big to install."
                return item

            found = list(await asyncio.gather(*(one(f) for f in shown)))
    return {"link": link, "repo": f"{source.owner}/{source.repo}", "skills": found, "more": max(0, len(folders) - len(shown))}


def install_bundle(db: Session, bundle: Bundle, *, replace: bool = False) -> dict[str, Any]:
    """Install a skill that was read and approved, without staging it for a page."""
    return install(db, stage(bundle)["token"], replace=replace)


async def from_github(db: Session, link: str, *, transport: httpx.AsyncBaseTransport | None = None) -> Bundle | dict[str, Any]:
    """The skill at a GitHub link, read but not installed. When the link holds
    several skills, {"choices": [...]} lists them instead."""
    source = parse_github(link)
    if source is None:
        raise BadRequest("Paste a GitHub link to a skill: a repository, a folder or a SKILL.md.")
    guard = _guard(db)
    raw = github_raw()
    with netlog.purpose("skill"):
        async with _client(transport) as client:
            ref, blobs = await _tree(client, guard, source)
            prefix = f"{source.path}/" if source.path else ""
            page = f"https://github.com/{source.owner}/{source.repo}/tree/{ref}"
            folder = source.path
            if f"{prefix}{SKILL_FILE}" not in blobs:
                inside = sorted({posixpath.dirname(p) for p in blobs if posixpath.basename(p) == SKILL_FILE and p.startswith(prefix)})
                if not inside:
                    raise BadRequest("There is no SKILL.md at that link, so it is not a skill.")
                if len(inside) > 1:
                    return {"choices": [{"name": posixpath.basename(d) or source.repo, "path": d, "link": f"{page}/{d}"} for d in inside[:40]],
                            "more": max(0, len(inside) - 40)}
                folder = inside[0]
                prefix = f"{folder}/"
            wanted = {p[len(prefix):]: size for p, size in blobs.items() if p.startswith(prefix)}
            for rel in wanted:
                if _clean_rel(rel) is None:
                    raise BadRequest(f"The skill has a file with a path that is not allowed: {rel[:120]}")
            wanted = {rel: size for rel, size in wanted.items() if not any(part.startswith(".") for part in rel.split("/"))}
            if len(wanted) > MAX_FILES:
                raise BadRequest(f"The skill has {len(wanted)} files. Up to {MAX_FILES}.")
            for rel, size in wanted.items():
                if size > MAX_FILE_BYTES:
                    raise BadRequest(f"{rel} is too big ({size // 1000} KB). Each file can be up to {MAX_FILE_BYTES // 1000} KB.")
            if sum(wanted.values()) > MAX_TOTAL_BYTES:
                raise BadRequest(f"The skill is too big. Up to {MAX_TOTAL_BYTES // 1_000_000} MB.")
            files: dict[str, bytes] = {}
            for rel in sorted(wanted):
                url = f"{raw}/{quote(source.owner)}/{quote(source.repo)}/{quote(ref, safe='/')}/{quote(prefix + rel, safe='/')}"
                files[rel] = await _get(client, url, guard, max_bytes=MAX_FILE_BYTES, what=rel)
    origin = f"{page}/{folder}" if folder else page
    return _bundle(files, origin=origin, source="github", fallback_name=posixpath.basename(folder) or source.repo)
