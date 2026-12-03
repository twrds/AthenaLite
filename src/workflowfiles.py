"""What a workflow file carries besides the graph: the Vault folders it uses
and its scripts (plan docs/PLAN-workflow-import.md).

Export (`bundle`) lists every Vault folder the workflow names (a Python step's
`vaultFiles`, the folder of a file it names, an agent's results folder) and the
scripts: each file a step names on its own, and the `.py` files inside each
folder it names. Text only, within `FILE_LIMIT`, `TOTAL_LIMIT` and
`COUNT_LIMIT`; anything else is left out and named. Other files in a named
folder are the person's data and stay out; only their folder travels.

Import is two calls. `check` reads the file and the Vault and says what an
import would do: the agents it makes or uses, the folders and scripts it adds,
and each folder that already holds some of its scripts with other text (a
conflict). `apply` does it, with the person's choice per conflict:

    both     a copy of their folder ("Scripts 2") with the imported scripts in
             it; the workflow's steps are pointed at the copy (their Vault
             files, and `vault/Scripts` in their code)
    replace  the imported scripts overwrite theirs; other files stay
    mine     nothing is written there; the workflow uses their scripts

Nothing is written before every path and size is checked. Paths never leave
the Vault and never touch Obsidian's folders.
"""

from __future__ import annotations

import posixpath
import re
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import Agent, get_pref
from core.exceptions import BadRequest
from src import vault as vaultfs

#: One script, all of them, and how many.
FILE_LIMIT = 1_000_000
TOTAL_LIMIT = 5_000_000
COUNT_LIMIT = 50
#: What export takes from inside a named folder.
CODE_SUFFIXES = (".py",)
#: A folder bigger than this is not copied for Keep both.
COPY_LIMIT = 100 * 1024 * 1024
CHOICES = ("both", "replace", "mine")
PATH_LIMIT = 300


def vault_root(db: Session) -> Path | None:
    raw = get_pref(db, "vaultPath")
    path = Path(raw) if raw else None
    return path.resolve() if path and path.is_dir() else None


def clean_path(raw: Any, what: str = "A path") -> str:
    """A path inside the Vault with forward slashes, or BadRequest."""
    text = str(raw or "").strip().replace("\\", "/").strip("/")
    if text.lower().startswith("vault/"):
        text = text[6:]
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts:
        raise BadRequest(f"{what} is empty.")
    if text.startswith("~") or ":" in parts[0] or ".." in parts or "\x00" in text:
        raise BadRequest(f"{what} '{raw}' is not a path inside the Vault.")
    if parts[0].lower() in vaultfs.PROTECTED:
        raise BadRequest(f"{what} '{raw}' is in Obsidian's own folders.")
    path = "/".join(parts)
    if len(path) > PATH_LIMIT:
        raise BadRequest(f"{what} '{path[:60]}...' is too long.")
    return path


def _parent(rel: str) -> str:
    return posixpath.dirname(rel)


def _hidden(rel: str) -> bool:
    return any(part.startswith(".") for part in rel.split("/"))


def _looks_like_file(rel: str) -> bool:
    return bool(posixpath.splitext(rel.rsplit("/", 1)[-1])[1])


def _add(items: list[str], rel: str) -> None:
    if rel and rel not in items:
        items.append(rel)


# Export.


def bundle(graph: dict[str, Any], agent_folders: list[str], root: Path | None) -> tuple[dict[str, Any], list[str]]:
    """`{"folders", "files"}` for the file, and what was left out (a line each)."""
    folders: list[str] = []
    wanted: list[str] = []
    left_out: list[str] = []
    for node in graph.get("nodes") or []:
        if node.get("kind") != "python":
            continue
        for rel in node.get("vaultFiles") or []:
            path = (root / rel) if root is not None else None
            if path is not None and path.is_dir() and vaultfs._inside(root, path):
                _add(folders, rel)
                for found in sorted(path.rglob("*")):
                    sub = found.relative_to(root).as_posix()
                    if found.is_file() and found.suffix.lower() in CODE_SUFFIXES and not _hidden(sub):
                        _add(wanted, sub)
            elif path is not None and path.is_file() and vaultfs._inside(root, path):
                _add(folders, _parent(rel))
                _add(wanted, rel)
            else:
                # Not in this Vault: its folder still travels, so the import makes it.
                _add(folders, _parent(rel) if _looks_like_file(rel) else rel)
    for rel in agent_folders:
        _add(folders, rel)
    files: list[dict[str, str]] = []
    total = 0
    for rel in wanted:
        path = root / rel  # type: ignore[operator]
        size = path.stat().st_size
        if size > FILE_LIMIT:
            left_out.append(f"{rel} (over 1 MB)")
            continue
        if total + size > TOTAL_LIMIT or len(files) >= COUNT_LIMIT:
            left_out.append(f"{rel} (the file is full)")
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            left_out.append(f"{rel} (not a text file)")
            continue
        files.append({"path": rel, "text": text})
        total += size
    return {"folders": [f for f in folders if f], "files": files}, left_out


# Reading a file.


def read_vault_part(data: dict[str, Any]) -> tuple[list[str], list[dict[str, str]]]:
    """The folders and scripts a file carries, checked: paths, sizes, counts."""
    part = data.get("vault") if isinstance(data.get("vault"), dict) else {}
    raw_folders = part.get("folders") or []
    raw_files = part.get("files") or []
    if not isinstance(raw_folders, list) or not isinstance(raw_files, list):
        raise BadRequest("The file's vault part is not a list of folders and files.")
    folders: list[str] = []
    for raw in raw_folders:
        _add(folders, clean_path(raw, "A folder"))
    if len(raw_files) > COUNT_LIMIT:
        raise BadRequest(f"The file carries more than {COUNT_LIMIT} scripts.")
    files: list[dict[str, str]] = []
    total = 0
    seen: set[str] = set()
    for raw in raw_files:
        if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
            raise BadRequest("Each script in the file needs a path and its text.")
        rel = clean_path(raw.get("path"), "A script")
        if rel.lower() in seen:
            raise BadRequest(f"The file carries {rel} twice.")
        seen.add(rel.lower())
        size = len(raw["text"].encode("utf-8"))
        if size > FILE_LIMIT:
            raise BadRequest(f"{rel} is over 1 MB.")
        total += size
        if total > TOTAL_LIMIT:
            raise BadRequest("The file's scripts are over 5 MB in all.")
        files.append({"path": rel, "text": raw["text"]})
        _add(folders, _parent(rel))
    return [f for f in folders if f], files


def _owner(rel: str, named: list[str]) -> str:
    """The folder a script belongs to: the deepest folder a step names that holds it, else its own folder."""
    holders = [f for f in named if rel.startswith(f + "/")]
    return max(holders, key=len) if holders else _parent(rel)


def named_folders(graph: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for node in graph.get("nodes") or []:
        if node.get("kind") == "python":
            for rel in node.get("vaultFiles") or []:
                if not _looks_like_file(rel):
                    _add(out, rel)
    return out


# Check.


def _state(root: Path, rel: str, text: str) -> str:
    path = root / rel
    if not path.exists():
        return "new"
    if path.is_dir():
        return "blocked"
    try:
        return "same" if path.read_bytes() == text.encode("utf-8") else "differs"
    except OSError:
        return "differs"


def copy_name(root: Path, rel: str) -> str:
    """The free sibling for Keep both: "Scripts 2", "Scripts 3"..."""
    parent, name = _parent(rel), rel.rsplit("/", 1)[-1]
    taken = vaultfs._taken(root / parent if parent else root)
    n = 2
    while f"{name} {n}".lower() in taken:
        n += 1
    return posixpath.join(parent, f"{name} {n}") if parent else f"{name} {n}"


def _size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def plan(db: Session, graph: dict[str, Any], folders: list[str], files: list[dict[str, str]]) -> dict[str, Any]:
    """What an import would do in this Vault."""
    root = vault_root(db)
    if root is None:
        return {"vault": False, "folders": [], "files": {"new": [], "same": []}, "conflicts": [],
                "skipped": len(folders) + len(files)}
    named = named_folders(graph)
    new, same = [], []
    conflicts: dict[str, dict[str, Any]] = {}
    for item in files:
        rel = item["path"]
        state = _state(root, rel, item["text"])
        if state == "blocked":
            raise BadRequest(f"Vault/{rel} is a folder in your Vault, so the script cannot go there.")
        if state == "new":
            new.append(rel)
        elif state == "same":
            same.append(rel)
        else:
            owner = _owner(rel, named)
            group = conflicts.setdefault(owner, {"folder": owner, "files": [], "copy": "", "canCopy": bool(owner)})
            group["files"].append(rel)
    for group in conflicts.values():
        if group["canCopy"]:
            group["copy"] = copy_name(root, group["folder"])
            if _size(root / group["folder"]) > COPY_LIMIT:
                group["canCopy"] = False
                group["why"] = "Over 100 MB, too big to copy."
    missing = [f for f in folders if not (root / f).is_dir()]
    for rel in missing:
        if (root / rel).exists():
            raise BadRequest(f"Vault/{rel} is a file in your Vault, so the folder cannot be made.")
    return {"vault": True, "folders": missing, "files": {"new": new, "same": same}, "conflicts": list(conflicts.values()),
            "skipped": 0}


def agents_plan(db: Session, graph: dict[str, Any], shipped: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    here = {a.name.lower(): a.name for a in db.scalars(select(Agent))}
    out: dict[str, list[str]] = {"used": [], "made": [], "plain": []}
    for node in graph.get("nodes") or []:
        name = str(node.get("agentName") or "").strip()
        if node.get("kind", "agent") != "agent" or not name:
            continue
        key = name.lower()
        bucket = "used" if key in here else "made" if key in shipped else "plain"
        shown = here.get(key, name)
        if shown not in out[bucket]:
            out[bucket].append(shown)
    return out


# Apply.


def _write(root: Path, rel: str, text: str) -> None:
    path = vaultfs.safe_path(root, rel)
    vaultfs._check_writable(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    vaultfs._check_writable(root, path.resolve())
    vaultfs._atomic_write(path, text.encode("utf-8"))


def _make_folder(root: Path, rel: str) -> None:
    path = vaultfs.safe_path(root, rel)
    vaultfs._check_writable(root, path)
    path.mkdir(parents=True, exist_ok=True)


def _moved(rel: str, renames: dict[str, str]) -> str:
    for old, new in renames.items():
        if rel == old:
            return new
        if rel.startswith(old + "/"):
            return new + rel[len(old):]
    return rel


def rewrite(graph: dict[str, Any], renames: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    """The graph with its Python steps pointed at the copies: Vault files and `vault/<old>` in their code."""
    if not renames:
        return graph, []
    changed: list[str] = []
    nodes = []
    for node in graph.get("nodes") or []:
        node = dict(node)
        if node.get("kind") == "python":
            before = (list(node.get("vaultFiles") or []), node.get("code") or "")
            node["vaultFiles"] = [_moved(rel, renames) for rel in node.get("vaultFiles") or []]
            code = node.get("code") or ""
            # Only a whole path: `vault/Scripts` then a slash, a quote or the end, never `vault/Scripts 2`.
            for old, new in sorted(renames.items(), key=lambda kv: -len(kv[0])):
                code = re.sub(r"vault/" + re.escape(old) + r"(?=[/\"'`]|$)", lambda _m, new=new: "vault/" + new, code)
            node["code"] = code
            if (node["vaultFiles"], code) != before:
                changed.append(str(node.get("label") or node.get("id")))
        nodes.append(node)
    return {**graph, "nodes": nodes}, changed


def apply(db: Session, graph: dict[str, Any], folders: list[str], files: list[dict[str, str]],
          choices: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Make the folders and scripts with the person's choices. The graph to save, and what was done."""
    found = plan(db, graph, folders, files)
    done: dict[str, Any] = {"vault": found["vault"], "folders": [], "files": [], "replaced": [], "kept": [], "copies": [],
                            "steps": [], "skipped": found["skipped"]}
    if not found["vault"]:
        return graph, done
    root = vault_root(db)
    assert root is not None
    renames: dict[str, str] = {}
    skip: set[str] = set()
    for group in found["conflicts"]:
        choice = choices.get(group["folder"], "both")
        if choice not in CHOICES:
            raise BadRequest("Choose Keep both, Replace or Use mine for each folder.")
        if choice == "both" and not group["canCopy"]:
            raise BadRequest(f"Vault/{group['folder'] or '(the top)'} cannot be copied. Choose Replace or Use mine.")
        if choice == "both":
            renames[group["folder"]] = group["copy"]
        elif choice == "mine":
            skip.update(group["files"])
            done["kept"].append(group["folder"])
        else:
            done["replaced"].append(group["folder"])
    # Keep both: a copy of their folder first, then the imported scripts on top.
    for old, new in renames.items():
        source, target = vaultfs.safe_path(root, old), vaultfs.safe_path(root, new)
        vaultfs._check_writable(root, target)
        shutil.copytree(source, target, ignore=shutil.ignore_patterns(".*"))
        done["copies"].append({"folder": old, "copy": new})
    for rel in folders:
        moved = _moved(rel, renames)
        if not (root / moved).is_dir():
            _make_folder(root, moved)
            done["folders"].append(moved)
    for item in files:
        rel = item["path"]
        if rel in skip:
            continue
        moved = _moved(rel, renames)
        if (root / moved).is_file() and (root / moved).read_bytes() == item["text"].encode("utf-8"):
            continue
        _write(root, moved, item["text"])
        done["files"].append(moved)
    graph, done["steps"] = rewrite(graph, renames)
    return graph, done
