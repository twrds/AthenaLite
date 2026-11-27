"""The vault's search and link index.

One SQLite file per vault, kept in the app's data folder (the caller passes
its path). It holds every file's name, title and aliases, the text of the
files that have any (notes, text and code, Word, Excel, PowerPoint, PDF),
and every wikilink with the file it leads to.

- `scan` brings it up to date by `(mtime, size)`: new, changed and removed
  files. No file watcher; the caller runs it on a timer or after a change.
- `touch` re-indexes one file now, after the app wrote it.
- `search` uses SQLite FTS5 when this build of SQLite has it, else a plain
  substring search. Words are prefix-matched; a title or name match ranks
  first.
- `backlinks`, `outlinks` and `graph` come from resolved wikilinks.

Every call opens its own connection, and the file is in WAL mode, so a scan
running in a background thread never blocks readers. Writes are short and
serialized by a lock.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from core.exceptions import NotFound
from src import office, vault

SCHEMA = 1
#: Text kept per file for search.
MAX_CHARS = 100_000
#: Files bigger than this are listed but their text is not read.
MAX_FILE_BYTES = 30 * 1024 * 1024
#: Files written per transaction during a scan, so readers see progress.
BATCH = 100
MAX_TOKENS = 12
SNIPPET_CHARS = 200

_TRUNCATED_LINE = re.compile(r"\n*\[Truncated: [^\]]*\]\s*$")
_WORD = re.compile(r"\w+", re.UNICODE)


def _fts5_available() -> bool:
    """Whether this SQLite was built with FTS5."""
    try:
        with contextlib.closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
        return True
    except sqlite3.Error:
        return False


# ─────────────────────────────── Text from files ───────────────────────────────


def _cap(text: str) -> str:
    return text[:MAX_CHARS]


def _read_text_prefix(path: Path) -> str:
    with open(path, "rb") as handle:
        data = handle.read(MAX_CHARS * 4)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start >= len(data) - 4 and len(data) == MAX_CHARS * 4:
            return data[: exc.start].decode("utf-8")
    text, _ = vault._decode(data, path.name)
    return text


def _front_values(meta: dict[str, Any]) -> str:
    bits = []
    for key, value in meta.items():
        if key in {"title", "aliases", "alias"}:
            continue
        values = value if isinstance(value, list) else [value]
        bits.extend(str(v) for v in values if isinstance(v, (str, int, float)) and not isinstance(v, bool))
    return " ".join(bits)


def _extract(rel: str, path: Path, size: int) -> dict[str, Any]:
    """`{title, aliases, body, links}` for one file. Unreadable files get no text."""
    name = path.name
    kind = vault.file_kind(name)
    record: dict[str, Any] = {"kind": kind, "title": vault.title_of(rel), "aliases": [], "body": "", "links": []}
    if size > MAX_FILE_BYTES:
        return record
    try:
        if kind == "markdown":
            text, _ = vault.read_text_file(path)
            meta, body = vault.split_frontmatter(text)
            record["title"] = vault.title_of(rel, meta)
            record["aliases"] = vault.aliases_of(meta)
            record["links"] = vault.links_of(text)
            extra = _front_values(meta)
            record["body"] = _cap(body + ("\n" + extra if extra else ""))
        elif kind == "text":
            record["body"] = _cap(_read_text_prefix(path))
        elif kind in {"office", "pdf"}:
            text = office.read_file(path, max_chars=MAX_CHARS)["text"]
            record["body"] = _TRUNCATED_LINE.sub("", text)
    except Exception:  # noqa: BLE001 - one unreadable or broken file must not stop a scan
        pass
    return record


def _search_name(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1]
    stem, dot, suffix = name.rpartition(".")
    if dot and "." + suffix.lower() in vault.MARKDOWN_SUFFIXES:
        return stem
    return name


# ─────────────────────────────── Snippets ───────────────────────────────

_LINK = re.compile(r"!?\[\[([^\[\]\n]+?)\]\]")


def _shown(match: re.Match) -> str:
    inner = match.group(1).replace("\\|", "|")
    if "|" in inner:
        return inner.split("|", 1)[1]
    return inner.replace("#", " ")


def _plain(text: str) -> str:
    """Body text for a snippet: wikilink brackets gone, light markdown marks gone."""
    text = _LINK.sub(_shown, text or "")
    text = re.sub(r"(?m)^\s{0,3}(#{1,6}|>+)\s*", "", text)
    text = re.sub(r"(\*\*|__|`+)", "", text)
    return " ".join(text.split())


def _snippet(body: str, tokens: list[str]) -> tuple[str, list[list[int]]]:
    """Plain text around the first hit, and where the hits are in it."""
    clean = _plain(body)
    if not clean:
        return "", []
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in tokens) + r")\w*", re.IGNORECASE)
    first = pattern.search(clean)
    start = 0
    if first and first.start() > 60:
        start = clean.find(" ", first.start() - 60) + 1 or first.start()
        start = min(start, first.start())
    end = min(len(clean), start + SNIPPET_CHARS)
    if end < len(clean):
        space = clean.rfind(" ", start, end)
        if space > (first.end() if first else start):
            end = space
    lead = "..." if start > 0 else ""
    tail = "..." if end < len(clean) else ""
    window = clean[start:end]
    hits = [[m.start() + len(lead), m.end() + len(lead)] for m in pattern.finditer(window)]
    return lead + window + tail, hits


def _tokens(query: str) -> list[str]:
    return _WORD.findall(str(query or "").lower())[:MAX_TOKENS]


# ─────────────────────────────── The index ───────────────────────────────


class VaultIndex:
    def __init__(self, vault: Path, db_path: Path) -> None:
        self.vault = Path(vault)
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.fts = _fts5_available()
        self._write_lock = threading.Lock()
        self._scan_lock = threading.Lock()
        self._names_lock = threading.Lock()
        self._names: vault.NamesIndex | None = None
        self._closed = False
        with self._write_lock, self._conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            self._setup(conn)

    # ── connections and schema

    @contextlib.contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        try:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
        finally:
            conn.close()

    def _setup(self, conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        stored = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        mode = "fts" if self.fts else "like"
        if stored.get("schema") != str(SCHEMA) or stored.get("mode") != mode:
            # The index is a cache: a different layout or search mode starts over.
            with conn:
                for table in ("docs", "docs_plain", "links", "files"):
                    conn.execute(f"DROP TABLE IF EXISTS {table}")
                conn.execute("DELETE FROM meta")
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, "
                "kind TEXT, title TEXT, aliases TEXT, mtime REAL, size INTEGER)"
            )
            conn.execute("CREATE TABLE IF NOT EXISTS links (src TEXT NOT NULL, target TEXT NOT NULL, pos INTEGER, dest TEXT)")
            conn.execute("CREATE INDEX IF NOT EXISTS links_src ON links(src)")
            conn.execute("CREATE INDEX IF NOT EXISTS links_dest ON links(dest)")
            if self.fts:
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(title, name, body, "
                    "tokenize='unicode61 remove_diacritics 2', prefix='2 3')"
                )
            else:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS docs_plain (id INTEGER PRIMARY KEY, title TEXT, name TEXT, "
                    "body TEXT, lhead TEXT, lbody TEXT)"
                )
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('mode', ?)", (mode,))

    # ── writing

    def _store(self, conn: sqlite3.Connection, rel: str, st_mtime: float, size: int, rec: dict[str, Any]) -> bool:
        """Write one file's row, text and links. True when its aliases changed."""
        row = conn.execute("SELECT id, aliases FROM files WHERE path = ?", (rel,)).fetchone()
        aliases = json.dumps(rec["aliases"], ensure_ascii=False)
        if row:
            file_id = row[0]
            conn.execute(
                "UPDATE files SET kind = ?, title = ?, aliases = ?, mtime = ?, size = ? WHERE id = ?",
                (rec["kind"], rec["title"], aliases, st_mtime, size, file_id),
            )
            self._drop_text(conn, file_id)
        else:
            file_id = conn.execute(
                "INSERT INTO files (path, kind, title, aliases, mtime, size) VALUES (?, ?, ?, ?, ?, ?)",
                (rel, rec["kind"], rec["title"], aliases, st_mtime, size),
            ).lastrowid
        head = " ".join([rec["title"], *rec["aliases"]])
        name = _search_name(rel)
        if self.fts:
            conn.execute("INSERT INTO docs (rowid, title, name, body) VALUES (?, ?, ?, ?)", (file_id, head, name, rec["body"]))
        else:
            conn.execute(
                "INSERT INTO docs_plain (id, title, name, body, lhead, lbody) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, head, name, rec["body"], (head + " " + name).lower(), rec["body"].lower()),
            )
        conn.execute("DELETE FROM links WHERE src = ?", (rel,))
        conn.executemany(
            "INSERT INTO links (src, target, pos) VALUES (?, ?, ?)",
            [(rel, target, n) for n, target in enumerate(rec["links"])],
        )
        return row is None or (row[1] or "[]") != aliases

    def _drop_text(self, conn: sqlite3.Connection, file_id: int) -> None:
        if self.fts:
            conn.execute("DELETE FROM docs WHERE rowid = ?", (file_id,))
        else:
            conn.execute("DELETE FROM docs_plain WHERE id = ?", (file_id,))

    def _remove(self, conn: sqlite3.Connection, rel: str) -> None:
        row = conn.execute("SELECT id FROM files WHERE path = ?", (rel,)).fetchone()
        if row:
            self._drop_text(conn, row[0])
            conn.execute("DELETE FROM files WHERE id = ?", (row[0],))
        conn.execute("DELETE FROM links WHERE src = ?", (rel,))

    def _names_index(self, conn: sqlite3.Connection, *, fresh: bool = False) -> vault.NamesIndex:
        with self._names_lock:
            if fresh or self._names is None:
                rows = conn.execute("SELECT path, aliases FROM files").fetchall()
                self._names = vault.NamesIndex.from_files((p, json.loads(a or "[]")) for p, a in rows)
            return self._names

    def _resolve(self, conn: sqlite3.Connection, src: str | None = None) -> None:
        """Fill in where each link (all of them, or one file's) leads."""
        names = self._names_index(conn)
        if src is None:
            rows = conn.execute("SELECT rowid, src, target, dest FROM links").fetchall()
        else:
            rows = conn.execute("SELECT rowid, src, target, dest FROM links WHERE src = ?", (src,)).fetchall()
        changes = []
        for rowid, source, target, dest in rows:
            now = vault.resolve_link(self.vault, target, source, names)
            if now != dest:
                changes.append((now, rowid))
        conn.executemany("UPDATE links SET dest = ? WHERE rowid = ?", changes)

    # ── public

    def scan(self) -> dict[str, Any]:
        """Bring the index up to date: `{added, updated, removed, files}`."""
        with self._scan_lock:
            found = {rel: (path, st) for rel, path, st in vault.walk(self.vault)}
            with self._conn() as conn:
                known = {p: (m, s) for p, m, s in conn.execute("SELECT path, mtime, size FROM files")}
            removed = [p for p in known if p not in found]
            added, updated = [], []
            for rel, (_path, st) in found.items():
                old = known.get(rel)
                if old is None:
                    added.append(rel)
                elif old[1] != st.st_size or abs((old[0] or 0) - st.st_mtime) > 1e-6:
                    updated.append(rel)
            todo = added + updated
            with self._conn() as conn:
                if removed:
                    with self._write_lock, conn:
                        for rel in removed:
                            self._remove(conn, rel)
                for start in range(0, len(todo), BATCH):
                    chunk = []
                    for rel in todo[start:start + BATCH]:
                        path, st = found[rel]
                        chunk.append((rel, path, st, _extract(rel, path, st.st_size)))
                    with self._write_lock, conn:
                        for rel, path, st, rec in chunk:
                            try:
                                now = path.stat()
                            except OSError:
                                continue
                            if now.st_mtime != st.st_mtime or now.st_size != st.st_size:
                                continue  # changed while read; the next scan takes it
                            self._store(conn, rel, st.st_mtime, st.st_size, rec)
                with self._write_lock, conn:
                    if todo or removed:
                        self._names_index(conn, fresh=True)
                        self._resolve(conn)
                    conn.execute("INSERT OR REPLACE INTO meta VALUES ('lastScan', ?)", (str(time.time()),))
            return {"added": len(added), "updated": len(updated), "removed": len(removed), "files": len(found)}

    def touch(self, rel: str) -> None:
        """Re-index one file now (or drop it, when it is gone)."""
        root = Path(self.vault).resolve()
        path = vault.safe_path(root, rel)
        rel = path.relative_to(root).as_posix()
        skipped = any(part.startswith(".") or part in vault.SKIP_DIRS for part in rel.split("/"))
        with self._conn() as conn:
            exists = conn.execute("SELECT 1 FROM files WHERE path = ?", (rel,)).fetchone() is not None
            if skipped or not path.is_file():
                if exists:
                    with self._write_lock, conn:
                        self._remove(conn, rel)
                        self._names_index(conn, fresh=True)
                        self._resolve(conn)
                return
            st = path.stat()
            rec = _extract(rel, path, st.st_size)
            with self._write_lock, conn:
                names_changed = self._store(conn, rel, st.st_mtime, st.st_size, rec)
                if names_changed or not exists:
                    self._names_index(conn, fresh=True)
                    self._resolve(conn)
                else:
                    self._resolve(conn, rel)

    def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """`[{path, title, snippet, hits}]`: title and name matches first, then the rest.
        `snippet` is plain text around the first hit; `hits` are `[start, end]` in it."""
        tokens = _tokens(query)
        limit = max(1, min(int(limit or 20), 200))
        if not tokens:
            return []
        with self._conn() as conn:
            rows = self._search_fts(conn, tokens, limit) if self.fts else self._search_like(conn, tokens, limit)
        out = []
        for path, title, body in rows:
            snippet, hits = _snippet(body or "", tokens)
            out.append({"path": path, "title": title, "snippet": snippet, "hits": hits})
        return out

    def _search_fts(self, conn: sqlite3.Connection, tokens: list[str], limit: int) -> list[tuple[str, str, str]]:
        expr = " ".join(f'"{t}"*' for t in tokens)
        sql = (
            "SELECT f.path, f.title, docs.body FROM docs JOIN files f ON f.id = docs.rowid "
            "WHERE docs MATCH ? ORDER BY bm25(docs, 10.0, 10.0, 1.0), f.path LIMIT ?"
        )
        try:
            first = conn.execute(sql, (f"{{title name}} : ({expr})", limit)).fetchall()
            rest = conn.execute(sql, (expr, limit + len(first))).fetchall()
        except sqlite3.OperationalError:
            return []
        seen = {r[0] for r in first}
        return (first + [r for r in rest if r[0] not in seen])[:limit]

    def _search_like(self, conn: sqlite3.Connection, tokens: list[str], limit: int) -> list[tuple[str, str, str]]:
        where = " AND ".join("(instr(d.lhead, ?) > 0 OR instr(d.lbody, ?) > 0)" for _ in tokens)
        params: list[Any] = [x for t in tokens for x in (t, t)]
        rows = conn.execute(
            "SELECT f.path, f.title, d.body, d.lhead, d.lbody FROM docs_plain d JOIN files f ON f.id = d.id "
            f"WHERE {where} LIMIT 2000",
            params,
        ).fetchall()
        words = [re.compile(r"(?<!\w)" + re.escape(t)) for t in tokens]
        scored = []
        for path, title, body, lhead, lbody in rows:
            in_head = [bool(w.search(lhead)) for w in words]
            in_body = [len(w.findall(lbody)) for w in words]
            if not all(h or b for h, b in zip(in_head, in_body, strict=True)):
                continue
            scored.append((not all(in_head), -sum(min(n, 50) for n in in_body), path, title, body))
        scored.sort(key=lambda r: (r[0], r[1], r[2].lower()))
        return [(path, title, body) for _h, _s, path, title, body in scored[:limit]]

    def backlinks(self, rel: str) -> list[dict[str, Any]]:
        """Files that link to `rel`: `[{path, title}]`."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT l.src, f.title FROM links l JOIN files f ON f.path = l.src "
                "WHERE l.dest = ? AND l.src <> ? ORDER BY lower(f.title), l.src",
                (rel, rel),
            ).fetchall()
        return [{"path": p, "title": t} for p, t in rows]

    def outlinks(self, rel: str) -> list[dict[str, Any]]:
        """The links in `rel`, in order: `[{target, path}]`, path None when nothing matches."""
        with self._conn() as conn:
            rows = conn.execute("SELECT target, dest FROM links WHERE src = ? ORDER BY pos", (rel,)).fetchall()
        return [{"target": t, "path": d} for t, d in rows]

    def graph(self, center: str | None = None, depth: int = 1, limit: int = 200) -> dict[str, Any]:
        """`{nodes: [{id, title, kind}], edges: [{source, target}]}` from resolved links.
        With `center`, the files within `depth` links of it; else the best-linked files."""
        limit = max(1, min(int(limit or 200), 5000))
        depth = max(0, min(int(depth or 0), 5))
        with self._conn() as conn:
            files = {p: (t, k) for p, t, k in conn.execute("SELECT path, title, kind FROM files")}
            pairs = conn.execute(
                "SELECT DISTINCT src, dest FROM links WHERE dest IS NOT NULL AND dest <> src"
            ).fetchall()
        pairs = [(s, d) for s, d in pairs if s in files and d in files]
        near: dict[str, set[str]] = {}
        for s, d in pairs:
            near.setdefault(s, set()).add(d)
            near.setdefault(d, set()).add(s)
        if center is not None:
            if center not in files:
                raise NotFound("That file is not in the index.")
            chosen = [center]
            taken = {center}
            queue = deque([(center, 0)])
            while queue and len(chosen) < limit:
                node, level = queue.popleft()
                if level >= depth:
                    continue
                for other in sorted(near.get(node, ())):
                    if other not in taken and len(chosen) < limit:
                        taken.add(other)
                        chosen.append(other)
                        queue.append((other, level + 1))
        else:
            chosen = sorted(files, key=lambda p: (-len(near.get(p, ())), p.lower()))[:limit]
            taken = set(chosen)
        nodes = [{"id": p, "title": files[p][0], "kind": files[p][1]} for p in chosen]
        edges = [{"source": s, "target": d} for s, d in pairs if s in taken and d in taken]
        return {"nodes": nodes, "edges": edges}

    def stats(self) -> dict[str, Any]:
        with self._conn() as conn:
            files = conn.execute("SELECT count(*) FROM files").fetchone()[0]
            notes = conn.execute("SELECT count(*) FROM files WHERE kind = 'markdown'").fetchone()[0]
            links = conn.execute("SELECT count(*) FROM links WHERE dest IS NOT NULL").fetchone()[0]
            last = conn.execute("SELECT value FROM meta WHERE key = 'lastScan'").fetchone()
        return {"files": files, "notes": notes, "links": links, "lastScan": float(last[0]) if last else None}

    def close(self) -> None:
        """Wait for a running scan to finish. Each call opens its own connection, so nothing stays open."""
        with self._scan_lock:
            self._closed = True
