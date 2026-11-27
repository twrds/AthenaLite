"""The vault: a plain Obsidian folder of markdown files.

Everything here takes the vault root as an absolute `Path` and paths inside
it as posix-style strings relative to it (`""` is the root). Every function
goes through `safe_path`, which refuses paths that leave the root (`..`,
absolute paths, symlinks that point outside). Obsidian's own folders
(`.obsidian/`, `.trash/`) are never written to, except that `trash` moves
things into `.trash/` the way Obsidian does. Hidden entries are never
listed.

- Files: `tree`, `read`, `write` (atomic, with a stale-write check),
  `create_note`, `create_folder`, `rename`, `move`, `trash`.
- Front matter: `split_frontmatter`, `dump_frontmatter` and
  `update_frontmatter`, which changes only the keys it is given and keeps
  every other line as it was.
- Links: `links_of` finds `[[wikilinks]]` and `![[embeds]]` outside code,
  `resolve_link` follows Obsidian's rules, and `rename` / `move` rewrite the
  links in other notes so they still point where they did.
"""

from __future__ import annotations

import bisect
import os
import posixpath
import re
import tempfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from core.exceptions import BadRequest, Conflict, NotFound
from src import office

# ─────────────────────────────── Limits and kinds ───────────────────────────────

#: Folders Obsidian owns. Nothing is written into them, except the trash move.
PROTECTED = frozenset({".obsidian", ".trash"})
TRASH = ".trash"
#: Folders never walked (hidden ones are skipped anyway).
SKIP_DIRS = frozenset({".obsidian", ".trash", ".git", "node_modules"})
#: The largest text file opened or saved as text.
MAX_TEXT_BYTES = 8 * 1024 * 1024
#: Office files read as text for a preview are cut here.
MAX_OFFICE_CHARS = 200_000
MAX_NAME = 120

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
IMAGE_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".avif", ".heic", ".heif", ".tif", ".tiff", ".ico",
})
OFFICE_SUFFIXES = frozenset({".docx", ".xlsx", ".xlsm", ".pptx"})
#: Characters no file name may hold (Windows and macOS both).
_BAD_NAME_CHARS = set('\\/:*?"<>|')
#: Characters a note's name may not hold, because they break `[[links]]`.
_BAD_NOTE_CHARS = set("#^[]")


def file_kind(name: str) -> str:
    """markdown | text | office | pdf | image | other, from the file name."""
    lower = name.lower()
    suffix = posixpath.splitext(lower)[1]
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix == ".pdf":
        return "pdf"
    if suffix in OFFICE_SUFFIXES:
        return "office"
    if suffix in office.TEXT_SUFFIXES or lower in office.TEXT_NAMES:
        return "text"
    return "other"


# ─────────────────────────────── Paths ───────────────────────────────


def _root(vault: Path) -> Path:
    root = Path(vault).resolve()
    if not root.is_dir():
        raise NotFound("The vault folder is missing.")
    return root


def _parts(rel: str) -> list[str]:
    if not isinstance(rel, str):
        raise BadRequest("That needs a path.")
    if "\x00" in rel:
        raise BadRequest("That path is not valid.")
    text = rel.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or os.path.isabs(rel):
        raise BadRequest("That path is outside the vault.")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise BadRequest("That path is outside the vault.")
    return parts


def safe_path(vault: Path, rel: str) -> Path:
    """The absolute path for `rel`, or BadRequest when it would leave the vault."""
    root = _root(vault)
    target = root.joinpath(*_parts(rel))
    try:
        real = target.resolve()
    except (OSError, RuntimeError) as exc:
        raise BadRequest("That path is not valid.") from exc
    if real != root and root not in real.parents:
        raise BadRequest("That path is outside the vault.")
    return target


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _check_writable(root: Path, path: Path) -> None:
    """Refuse a write into `.obsidian/` or `.trash/`, by its name or where it really is."""
    for candidate in (path, path.resolve()):
        try:
            parts = candidate.relative_to(root).parts
        except ValueError:
            continue
        if parts and parts[0].lower() in PROTECTED:
            raise BadRequest("Files in .obsidian and .trash can't be changed here.")


def _writable(vault: Path, rel: str) -> tuple[Path, Path]:
    root = _root(vault)
    path = safe_path(root, rel)
    _check_writable(root, path)
    return root, path


def _inside(root: Path, path: Path) -> bool:
    try:
        real = path.resolve()
    except (OSError, RuntimeError):
        return False
    return real == root or root in real.parents


# ─────────────────────────────── Listing and walking ───────────────────────────────


def _entry(root: Path, path: Path, st: os.stat_result, is_dir: bool) -> dict[str, Any]:
    return {
        "name": path.name,
        "path": _rel(root, path),
        "kind": "dir" if is_dir else "file",
        "ext": "" if is_dir else path.suffix.lower().lstrip("."),
        "size": 0 if is_dir else st.st_size,
        "mtime": st.st_mtime,
    }


def tree(vault: Path, rel: str = "") -> list[dict[str, Any]]:
    """One folder level: folders first, then files, by name without regard to case."""
    root = _root(vault)
    folder = safe_path(root, rel)
    if not folder.is_dir():
        raise NotFound("That folder is not in the vault.")
    dirs, files = [], []
    with os.scandir(folder) as entries:
        for item in entries:
            if item.name.startswith("."):
                continue
            path = folder / item.name
            if item.is_symlink() and not _inside(root, path):
                continue
            try:
                st = item.stat()
                is_dir = item.is_dir()
            except OSError:
                continue
            (dirs if is_dir else files).append(_entry(root, path, st, is_dir))
    key = lambda e: (e["name"].lower(), e["name"])  # noqa: E731
    return sorted(dirs, key=key) + sorted(files, key=key)


def walk(vault: Path) -> Iterator[tuple[str, Path, os.stat_result]]:
    """Every file in the vault as `(rel, path, stat)`, skipping hidden entries,
    Obsidian's folders, `.git` and `node_modules`. Symlinks are followed only
    when they stay inside the vault, and each real folder is walked once."""
    root = _root(vault)
    seen: set[str] = set()
    stack = [root]
    while stack:
        folder = stack.pop()
        real = os.path.realpath(folder)
        if real in seen:
            continue
        seen.add(real)
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            continue
        for item in entries:
            name = item.name
            if name.startswith(".") or name in SKIP_DIRS:
                continue
            path = Path(folder) / name
            try:
                if item.is_symlink() and not _inside(root, path):
                    continue
                if item.is_dir():
                    stack.append(path)
                elif item.is_file():
                    yield _rel(root, path), path, item.stat()
            except OSError:
                continue


# ─────────────────────────────── Front matter ───────────────────────────────

_FRONT = re.compile(r"\A---[ \t]*\r?\n(.*?)(?:\r?\n)?^---[ \t]*(?:\r?\n|\Z)", re.S | re.M)
_KEY_LINE = re.compile(r"^([^\s:#\-][^:]*?)\s*:(?:\s+(.*)|\s*)$")
MAX_FRONT = 16_000


def _scalar(text: str) -> Any:
    value = text.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        return inner.replace("\\\"", '"').replace("\\\\", "\\") if value[0] == '"' else inner.replace("''", "'")
    lower = value.lower()
    if lower in {"true", "false"}:
        return lower == "true"
    if lower in {"null", "~"}:
        return None
    return value


def _split_inline_list(inner: str) -> list[str]:
    items, buf, quote_char = [], "", ""
    for ch in inner:
        if quote_char:
            buf += ch
            if ch == quote_char:
                quote_char = ""
        elif ch in "'\"":
            quote_char = ch
            buf += ch
        elif ch == ",":
            items.append(buf)
            buf = ""
        else:
            buf += ch
    items.append(buf)
    return [i for i in items if i.strip()]


def parse_frontmatter(block: str) -> dict[str, Any]:
    """The small YAML front matter is: `key: value`, inline lists `[a, b]` and
    dashed lists below a key. Anything nested deeper is skipped here; the raw
    lines stay in the file and `update_frontmatter` keeps them."""
    out: dict[str, Any] = {}
    key = None
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        dashed = re.match(r"^\s*-\s+(.*)$", line) or re.match(r"^\s*-$", line)
        if dashed and key is not None and isinstance(out.get(key), list):
            if dashed.groups():
                out[key].append(_scalar(dashed.group(1)))
            continue
        match = _KEY_LINE.match(line)
        if not match:
            continue
        key, raw = match.group(1).strip(), (match.group(2) or "").strip()
        if raw == "":
            out[key] = []
        elif raw.startswith("[") and raw.endswith("]") and not raw.startswith("[["):
            out[key] = [_scalar(p) for p in _split_inline_list(raw[1:-1])]
        else:
            out[key] = _scalar(raw)
    return out


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """`(front matter, body)`. A note without front matter is all body."""
    match = _FRONT.match(text or "")
    if not match or len(match.group(1)) > MAX_FRONT:
        return {}, text or ""
    return parse_frontmatter(match.group(1)), text[match.end():]


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if (
        text == ""
        or re.search(r"[:#\[\]{},&*!|>'\"%@`]|^\s|\s$|^[-?]", text)
        or text.lower() in {"true", "false", "null", "yes", "no", "~"}
        or "\n" in text
    ):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    return text


def _dump_key(key: str, value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        if not value:
            return [f"{key}: []"]
        return [f"{key}:"] + [f"  - {_yaml_scalar(v)}" for v in value]
    scalar = _yaml_scalar(value)
    return [f"{key}: {scalar}" if scalar else f"{key}:"]


def dump_frontmatter(meta: dict[str, Any]) -> str:
    """`---` block for `meta` (lists as dashed lists, the way Obsidian writes them)."""
    lines: list[str] = []
    for key, value in meta.items():
        lines.extend(_dump_key(str(key), value))
    if not lines:
        return ""
    return "---\n" + "\n".join(lines) + "\n---\n"


def update_frontmatter(text: str, changes: dict[str, Any]) -> str:
    """`text` with the keys in `changes` set (a value of `...` removes the key).
    Every other front matter line, even one this module can't parse, stays as it was."""
    match = _FRONT.match(text or "")
    if not match:
        kept = {k: v for k, v in changes.items() if v is not ...}
        return dump_frontmatter(kept) + (text or "") if kept else (text or "")
    groups: list[tuple[str | None, list[str]]] = []
    for line in match.group(1).splitlines():
        key_match = _KEY_LINE.match(line)
        if key_match and not line[:1].isspace():
            groups.append((key_match.group(1).strip(), [line]))
        elif groups:
            groups[-1][1].append(line)
        else:
            groups.append((None, [line]))
    pending = dict(changes)
    lines: list[str] = []
    for key, group in groups:
        if key is not None and key in pending:
            value = pending.pop(key)
            if value is not ...:
                lines.extend(_dump_key(key, value))
            continue
        lines.extend(group)
    for key, value in pending.items():
        if value is not ...:
            lines.extend(_dump_key(key, value))
    body = text[match.end():]
    if not lines:
        return body
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def aliases_of(meta: dict[str, Any]) -> list[str]:
    """A note's `aliases` (or `alias`), as a list of strings."""
    raw = meta.get("aliases", meta.get("alias"))
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(a).strip() for a in raw if isinstance(a, (str, int, float)) and str(a).strip()]


def title_of(rel: str, meta: dict[str, Any] | None = None) -> str:
    """A note's `title` from its front matter, else its file name without `.md`."""
    title = (meta or {}).get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    name = posixpath.basename(rel)
    if posixpath.splitext(name)[1].lower() in MARKDOWN_SUFFIXES:
        return posixpath.splitext(name)[0]
    return name


# ─────────────────────────────── Reading and writing ───────────────────────────────


#: Guesses that mean "some Western single-byte code page". Among those, Windows-1252
#: is by far the most common for notes, so it wins when it reads about as cleanly.
_LATIN_GUESSES = frozenset({
    "cp1250", "cp1252", "cp1257", "latin_1", "iso8859_2", "iso8859_3", "iso8859_4", "iso8859_9",
    "iso8859_10", "iso8859_13", "iso8859_14", "iso8859_15", "iso8859_16", "mac_latin2", "mac_roman",
    "mac_iceland", "cp775", "cp850", "cp852", "hp_roman8",
})


def _decode(data: bytes, name: str) -> tuple[str, str]:
    """Bytes to `(text, encoding)`: a BOM, then UTF-8, then the best guess."""
    for bom, encoding in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(encoding, errors="replace"), encoding.replace("-sig", "")
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    from charset_normalizer import from_bytes

    matches = from_bytes(data)
    best = matches.best()
    if best is None:
        raise BadRequest(f"{name} looks like a binary file, not text.")
    if best.encoding in _LATIN_GUESSES:
        for match in matches:
            if match.encoding == "cp1252" and match.percent_chaos <= best.percent_chaos + 10:
                return str(match), "cp1252"
    return str(best), best.encoding


def read_text_file(path: Path) -> tuple[str, str]:
    """`(text, encoding)` of a text file of at most 8 MB."""
    size = path.stat().st_size
    if size > MAX_TEXT_BYTES:
        raise BadRequest(f"{path.name} is over 8 MB, too large to open as text.")
    return _decode(path.read_bytes(), path.name)


def read(vault: Path, rel: str) -> dict[str, Any]:
    """A file with its text when it has any. Markdown also gets its front matter and body."""
    root = _root(vault)
    path = safe_path(root, rel)
    if not path.is_file():
        raise NotFound("That file is not in the vault.")
    st = path.stat()
    kind = file_kind(path.name)
    rel = _rel(root, path)
    out: dict[str, Any] = {
        "path": rel, "name": path.name, "ext": path.suffix.lower().lstrip("."), "kind": kind,
        "size": st.st_size, "mtime": st.st_mtime, "title": title_of(rel),
    }
    if kind in {"markdown", "text"}:
        text, encoding = read_text_file(path)
        out["text"] = text
        out["encoding"] = encoding
        if kind == "markdown":
            meta, body = split_frontmatter(text)
            out["frontmatter"] = meta
            out["body"] = body
            out["title"] = title_of(rel, meta)
    elif kind == "office":
        out["text"] = office.read_file(path, max_chars=MAX_OFFICE_CHARS)["text"]
    return out


def _atomic_write(path: Path, data: bytes) -> None:
    """Write beside the target, then swap it in, so a crash leaves the old file."""
    old_mode = path.stat().st_mode & 0o777 if path.exists() else None
    fd, temp = tempfile.mkstemp(prefix=f".{path.stem[:40]}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, old_mode if old_mode is not None else 0o644)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def write(vault: Path, rel: str, text: str, *, expected_mtime: float | None = None) -> dict[str, Any]:
    """Save a note or text file as UTF-8. With `expected_mtime`, refuse with
    Conflict when the file changed (or went away) since it was read."""
    root, path = _writable(vault, rel)
    if not isinstance(text, str):
        raise BadRequest("The text must be a string.")
    if file_kind(path.name) not in {"markdown", "text"}:
        raise BadRequest("Only notes and text files can be saved here.")
    if path == root or path.is_dir():
        raise BadRequest("That is a folder, not a file.")
    target = path.resolve()
    _check_writable(root, target)
    if not target.parent.is_dir():
        raise NotFound("That folder is not in the vault.")
    data = text.encode("utf-8")
    if len(data) > MAX_TEXT_BYTES:
        raise BadRequest("That text is over 8 MB, too large to save as a note.")
    if expected_mtime is not None:
        if not target.exists():
            raise Conflict("This file was moved or deleted since it was opened.")
        if abs(target.stat().st_mtime - float(expected_mtime)) > 1e-4:
            raise Conflict("This file changed since it was opened. Reload it first.")
    _atomic_write(target, data)
    return {"path": _rel(root, path), "mtime": target.stat().st_mtime}


# ─────────────────────────────── Names ───────────────────────────────


def _clean_title(title: str) -> str:
    """A note or folder name from free text: no characters that break files or links."""
    text = "".join(" " if ch in _BAD_NAME_CHARS or ch in _BAD_NOTE_CHARS or ord(ch) < 32 else ch for ch in str(title or ""))
    text = " ".join(text.split()).strip(" .")
    return text[:MAX_NAME].rstrip(" .")


def _taken(folder: Path) -> set[str]:
    try:
        return {n.lower() for n in os.listdir(folder)}
    except OSError:
        return set()


def _unique_name(folder: Path, stem: str, suffix: str) -> str:
    """`stem.suffix`, or `stem 1.suffix`, `stem 2.suffix`... whichever is free (any case)."""
    taken = _taken(folder)
    candidate = f"{stem}{suffix}"
    n = 1
    while candidate.lower() in taken:
        candidate = f"{stem} {n}{suffix}"
        n += 1
        if n > 10_000:
            raise BadRequest("There are too many files with that name.")
    return candidate


def _check_name(name: str, *, note: bool) -> str:
    cleaned = str(name or "").strip()
    if not cleaned or cleaned in {".", ".."}:
        raise BadRequest("A name is needed.")
    if cleaned.startswith("."):
        raise BadRequest("A name can't start with a dot.")
    bad = _BAD_NAME_CHARS | (_BAD_NOTE_CHARS if note else set())
    if any(ch in bad or ord(ch) < 32 for ch in cleaned):
        shown = " ".join(sorted(bad))
        raise BadRequest(f"A name can't contain any of these: {shown}")
    if len(cleaned) > MAX_NAME + 10:
        raise BadRequest("That name is too long.")
    return cleaned


def _folder(vault: Path, rel: str) -> tuple[Path, Path]:
    root, folder = _writable(vault, rel)
    if not folder.is_dir():
        raise NotFound("That folder is not in the vault.")
    return root, folder


def create_note(vault: Path, folder_rel: str, title: str) -> str:
    """An empty `<title>.md` in the folder (a free name), as a vault path."""
    root, folder = _folder(vault, folder_rel)
    name = _unique_name(folder, _clean_title(title) or "Untitled", ".md")
    target = folder / name
    with open(target, "x", encoding="utf-8"):
        pass
    return _rel(root, target)


def create_folder(vault: Path, parent_rel: str, name: str) -> str:
    """A new folder (a free name), as a vault path."""
    root, parent = _folder(vault, parent_rel)
    cleaned = _clean_title(name)
    if not cleaned:
        raise BadRequest("A folder needs a name.")
    target = parent / _unique_name(parent, cleaned, "")
    target.mkdir()
    return _rel(root, target)


# ─────────────────────────────── Links ───────────────────────────────

_WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_TICKS = re.compile(r"`+")


def _code_ranges(text: str) -> list[tuple[int, int]]:
    """Spans of fenced code blocks and inline code, as `(start, end)` offsets."""
    ranges: list[tuple[int, int]] = []
    fence = ""
    fence_start = 0
    pos = 0
    prose_start = 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if fence:
            close = re.match(r"^ {0,3}(`{3,}|~{3,})\s*$", stripped)
            if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence):
                ranges.append((fence_start, pos + len(line)))
                fence = ""
                prose_start = pos + len(line)
        else:
            opened = _FENCE_OPEN.match(stripped)
            if opened and not (opened.group(1)[0] == "`" and "`" in opened.group(2)):
                ranges.extend(_inline_code(text, prose_start, pos))
                fence = opened.group(1)
                fence_start = pos
        pos += len(line)
    if fence:
        ranges.append((fence_start, len(text)))
    else:
        ranges.extend(_inline_code(text, prose_start, len(text)))
    return sorted(ranges)


def _inline_code(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Backtick code spans between two offsets: a run of n backticks up to the next run of exactly n."""
    out = []
    pos = start
    while True:
        opening = _TICKS.search(text, pos, end)
        if not opening:
            return out
        width = len(opening.group(0))
        scan = opening.end()
        while True:
            closing = _TICKS.search(text, scan, end)
            if not closing:
                pos = opening.end()
                break
            if len(closing.group(0)) == width:
                out.append((opening.start(), closing.end()))
                pos = closing.end()
                break
            scan = closing.end()


@dataclass
class Wikilink:
    start: int          # offset of the whole `[[...]]` (or `![[...]]`) in the text
    end: int
    embed: bool
    inner: str          # what is between the brackets
    target: str         # the file part: no heading, block or shown text
    target_start: int   # offset of `target` in the text
    target_end: int


def _split_inner(inner: str) -> tuple[int, int]:
    """Where the file part of `target#heading|shown` is inside `inner`."""
    cut = len(inner)
    for sep in ("\\|", "|", "#"):
        at = inner.find(sep)
        if 0 <= at < cut:
            cut = at
    head = inner[:cut]
    lead = len(head) - len(head.lstrip())
    return lead, len(head.rstrip())


def wikilinks(text: str) -> list[Wikilink]:
    """Every `[[link]]` and `![[embed]]` outside code, in order."""
    text = text or ""
    if "[[" not in text:
        return []
    ranges = _code_ranges(text)
    starts = [r[0] for r in ranges]
    found = []
    for match in _WIKILINK.finditer(text):
        at = bisect.bisect_right(starts, match.start()) - 1
        if at >= 0 and ranges[at][0] <= match.start() < ranges[at][1]:
            continue
        inner = match.group(2)
        begin, finish = _split_inner(inner)
        inner_start = match.start(2)
        found.append(Wikilink(
            start=match.start(), end=match.end(), embed=bool(match.group(1)), inner=inner,
            target=inner[begin:finish], target_start=inner_start + begin, target_end=inner_start + finish,
        ))
    return found


def links_of(text: str) -> list[str]:
    """The targets of the wikilinks and embeds in a markdown text, outside code; each once."""
    seen: set[str] = set()
    out = []
    for link in wikilinks(text):
        if link.target and link.target not in seen:
            seen.add(link.target)
            out.append(link.target)
    return out


def _shortest(paths: Iterable[str]) -> str | None:
    return min(paths, key=lambda p: (p.count("/"), len(p), p.lower(), p), default=None)


@dataclass
class NamesIndex:
    """Every file in a vault by its path, its name and (for notes) its aliases,
    all lowercased. `resolve_link` uses it so a scan can resolve many links
    without touching the disk."""

    paths: dict[str, str] = field(default_factory=dict)
    names: dict[str, list[str]] = field(default_factory=dict)
    aliases: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def from_files(cls, files: Iterable[tuple[str, Iterable[str]]]) -> NamesIndex:
        """From `(rel, aliases)` pairs."""
        index = cls()
        for rel, aliases in files:
            index.add(rel, aliases)
        return index

    @classmethod
    def build(cls, vault: Path) -> NamesIndex:
        """By walking the vault and reading each note's front matter."""
        return cls.from_files((rel, _file_aliases(path)) for rel, path, _st in walk(vault))

    def add(self, rel: str, aliases: Iterable[str] = ()) -> None:
        self.paths[rel.lower()] = rel
        name = posixpath.basename(rel).lower()
        keys = {name}
        stem, suffix = posixpath.splitext(name)
        if suffix in MARKDOWN_SUFFIXES:
            keys.add(stem)
        for key in keys:
            self.names.setdefault(key, []).append(rel)
        for alias in aliases:
            self.aliases.setdefault(alias.lower(), []).append(rel)


def _file_aliases(path: Path) -> list[str]:
    if path.suffix.lower() not in MARKDOWN_SUFFIXES:
        return []
    try:
        with open(path, "rb") as handle:
            head = handle.read(MAX_FRONT + 64)
    except OSError:
        return []
    if not head.startswith(b"---"):
        return []
    meta, _ = split_frontmatter(head.decode("utf-8", errors="replace"))
    return aliases_of(meta)


def _clean_target(target: str) -> str:
    begin, finish = _split_inner(target or "")
    return target[begin:finish].replace("\\", "/")


def resolve_link(vault: Path, target: str, from_rel: str | None = None, names_index: NamesIndex | None = None) -> str | None:
    """The vault path a wikilink target leads to, or None.

    Obsidian's order, without regard to case: the exact path from the vault
    root (with or without `.md`; `./` and `../` from the linking note), then a
    file name match (`Name` for `Name.md`, or `photo.png`; a `Folder/Name`
    path matches any file whose path ends with it), then a note's front
    matter aliases. When several files match, the shortest path wins.
    """
    wanted = _clean_target(target).strip()
    if not wanted:
        return None
    index = names_index if names_index is not None else NamesIndex.build(vault)
    if wanted.startswith(("./", "../")):
        base = posixpath.dirname(from_rel or "")
        joined = posixpath.normpath(posixpath.join(base, wanted))
        if joined.startswith("../") or joined in {".", ".."}:
            return None
        low = joined.lower()
        return index.paths.get(low) or index.paths.get(low + ".md")
    wanted = wanted.lstrip("/")
    low = wanted.lower()
    exact = index.paths.get(low) or index.paths.get(low + ".md")
    if exact:
        return exact
    base = posixpath.basename(low)
    if "/" in low:
        hits = [p for p in index.names.get(base, []) if _ends_with(p, low)]
        return _shortest(hits)
    hits = index.names.get(low)
    if hits:
        return _shortest(hits)
    return _shortest(index.aliases.get(low, []))


def _ends_with(path: str, wanted: str) -> bool:
    low = path.lower()
    if posixpath.splitext(low)[1] in MARKDOWN_SUFFIXES and not wanted.endswith(posixpath.splitext(low)[1]):
        low = posixpath.splitext(low)[0]
    return low == wanted or low.endswith("/" + wanted)


def _link_text(index: NamesIndex, want: str, old_target: str, from_rel: str) -> str:
    """The shortest link text that leads to `want`, in the old link's style:
    a name stays a name when it is still clear, a path stays a full path."""
    keep_ext = posixpath.splitext(old_target.lower())[1] in MARKDOWN_SUFFIXES
    stem, suffix = posixpath.splitext(want)
    full = want if (keep_ext or suffix.lower() not in MARKDOWN_SUFFIXES) else stem
    name = posixpath.basename(full)
    if "/" not in old_target.strip().strip("/") and resolve_link(Path("."), name, from_rel, index) == want:
        return name
    return full


def _notes_for_relink(
    root: Path, needles: list[str] | None, moving: str,
) -> tuple[list[tuple[str, list[str]]], dict[str, str]]:
    """All files with their aliases, and the text of each note that may hold a
    link to change: the note being moved, and each note with a link that
    contains one of `needles` (lowercased words; None for every note)."""
    files: list[tuple[str, list[str]]] = []
    texts: dict[str, str] = {}
    for rel, path, st in walk(root):
        if path.suffix.lower() not in MARKDOWN_SUFFIXES:
            files.append((rel, []))
            continue
        try:
            if st.st_size > MAX_TEXT_BYTES:
                files.append((rel, _file_aliases(path)))
                continue
            text, _ = read_text_file(path)
        except (OSError, BadRequest):
            files.append((rel, []))
            continue
        meta, _ = split_frontmatter(text)
        files.append((rel, aliases_of(meta)))
        if "[[" in text:
            low = text.lower()
            if needles is None or rel == moving or any(n in low for n in needles):
                texts[rel] = text
    return files, texts


def _relink(root: Path, old_rel: str, new_rel: str, is_dir: bool, act: Callable[[], None]) -> list[str]:
    """Run `act` (the rename or move of `old_rel` to `new_rel`), then rewrite
    links in other notes so each one leads where it led before. Returns the
    vault paths of the notes that changed."""
    if is_dir:
        needles = None
    else:
        needles = sorted({
            posixpath.splitext(posixpath.basename(old_rel))[0].lower(),
            posixpath.splitext(posixpath.basename(new_rel))[0].lower(),
        })
    files, texts = _notes_for_relink(root, needles, old_rel)
    before = NamesIndex.from_files(files)
    old_low = old_rel.lower()

    def moved(path: str) -> str:
        low = path.lower()
        if low == old_low:
            return new_rel
        if is_dir and low.startswith(old_low + "/"):
            return new_rel + path[len(old_rel):]
        return path

    act()
    after = NamesIndex.from_files((moved(rel), aliases) for rel, aliases in files)
    updated = []
    for rel, text in texts.items():
        now = moved(rel)
        pieces = []
        last = 0
        for link in wikilinks(text):
            if not link.target:
                continue
            was = resolve_link(root, link.target, rel, before)
            if was is None:
                continue
            want = moved(was)
            if resolve_link(root, link.target, now, after) == want:
                continue
            pieces.append(text[last:link.target_start])
            pieces.append(_link_text(after, want, link.target, now))
            last = link.target_end
        if not pieces:
            continue
        pieces.append(text[last:])
        try:
            _atomic_write(root / now, "".join(pieces).encode("utf-8"))
        except OSError:
            continue
        updated.append(now)
    return sorted(updated)


# ─────────────────────────────── Rename, move, trash ───────────────────────────────


def _existing(vault: Path, rel: str) -> tuple[Path, Path]:
    root, path = _writable(vault, rel)
    if path == root:
        raise BadRequest("The vault folder itself can't be changed here.")
    if not os.path.lexists(path):
        raise NotFound("That file is not in the vault.")
    return root, path


def rename(vault: Path, rel: str, new_name: str) -> dict[str, Any]:
    """A new name in the same folder. A file keeps its type (`.md` is added
    back when left off). Links in other notes are rewritten to match."""
    root, path = _existing(vault, rel)
    is_dir = path.is_dir() and not path.is_symlink()
    name = _check_name(new_name, note=not is_dir and path.suffix.lower() in MARKDOWN_SUFFIXES)
    if not is_dir and path.suffix and not name.lower().endswith(path.suffix.lower()):
        name += path.suffix
    destination = path.parent / name
    if destination.name == path.name:
        return {"path": _rel(root, path), "updated": []}
    if name.lower() != path.name.lower() and name.lower() in _taken(path.parent):
        raise BadRequest(f"There is already something named {name} here.")
    old_rel, new_rel = _rel(root, path), _rel(root, destination)
    updated = _relink(root, old_rel, new_rel, is_dir, lambda: os.rename(path, destination))
    return {"path": new_rel, "updated": updated}


def move(vault: Path, rel: str, dest_folder_rel: str) -> dict[str, Any]:
    """Into another folder, same name. Links that used a path are rewritten,
    and so is a name link that would now lead somewhere else."""
    root, path = _existing(vault, rel)
    _, folder = _folder(root, dest_folder_rel)
    is_dir = path.is_dir() and not path.is_symlink()
    if is_dir:
        real_folder, real_path = folder.resolve(), path.resolve()
        if real_folder == real_path or real_path in real_folder.parents:
            raise BadRequest("A folder can't be moved into itself.")
    destination = folder / path.name
    if folder.resolve() == path.parent.resolve():
        return {"path": _rel(root, path), "updated": []}
    if path.name.lower() in _taken(folder):
        raise BadRequest(f"There is already something named {path.name} there.")
    old_rel, new_rel = _rel(root, path), _rel(root, destination)
    updated = _relink(root, old_rel, new_rel, is_dir, lambda: os.rename(path, destination))
    return {"path": new_rel, "updated": updated}


def trash(vault: Path, rel: str) -> dict[str, Any]:
    """Into `<vault>/.trash/`, Obsidian's own trash, under a free name."""
    root, path = _existing(vault, rel)
    bin_dir = root / TRASH
    bin_dir.mkdir(exist_ok=True)
    if path.is_dir() and not path.is_symlink():
        name = _unique_name(bin_dir, path.name, "")
    else:
        stem, suffix = os.path.splitext(path.name)
        name = _unique_name(bin_dir, stem, suffix)
    os.rename(path, bin_dir / name)
    return {"trashed_as": f"{TRASH}/{name}"}


def obsidian_uri(vault: Path, rel: str) -> str:
    """The `obsidian://` link that opens this file in Obsidian."""
    path = safe_path(vault, rel)
    return "obsidian://open?path=" + quote(str(path), safe="")
