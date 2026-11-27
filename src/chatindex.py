"""Search over every chat: an FTS5 index of what was said.

`chat_fts` holds the text of each person's message and each answer (never
tool results), keyed by the message row's rowid, with the message id beside
it. Triggers on `chat_messages` keep it current, so a saved message, an
answer that grows, the rows Retry deletes and a deleted chat all reach the
index in the same transaction, whichever code path wrote them.

`ensure()` runs on every start: it creates the table and triggers when they
are missing and fills the index for messages saved before it existed (or
rebuilds it when it no longer matches). Nothing is ever dropped from
`chat_messages`; the index can always be rebuilt from it.

A SQLite without FTS5 gets no table and no triggers, and `search()` falls
back to LIKE over the messages.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy import text

log = logging.getLogger("athena.chatindex")

TABLE = "chat_fts"
ROLES = ("user", "assistant")
#: Chats in one answer, at most.
MAX_CHATS = 30
#: Matching messages kept per chat.
PER_CHAT = 3
#: Rows read from the index for one search, before grouping.
MAX_ROWS = 2_000
MAX_WORDS = 12

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_WANTED = "role IN ('user', 'assistant') AND coalesce(content, '') <> ''"

_STATE: dict[str, Any] = {"fts": None}

_TRIGGERS = (
    f"""CREATE TRIGGER IF NOT EXISTS chat_fts_insert AFTER INSERT ON chat_messages
    WHEN new.role IN ('user', 'assistant') AND coalesce(new.content, '') <> ''
    BEGIN
        INSERT INTO {TABLE}(rowid, message_id, body) VALUES (new.rowid, new.id, new.content);
    END""",
    f"""CREATE TRIGGER IF NOT EXISTS chat_fts_delete AFTER DELETE ON chat_messages
    BEGIN
        DELETE FROM {TABLE} WHERE rowid = old.rowid;
    END""",
    f"""CREATE TRIGGER IF NOT EXISTS chat_fts_update AFTER UPDATE OF content, role ON chat_messages
    BEGIN
        DELETE FROM {TABLE} WHERE rowid = old.rowid;
        INSERT INTO {TABLE}(rowid, message_id, body)
            SELECT new.rowid, new.id, new.content
            WHERE new.role IN ('user', 'assistant') AND coalesce(new.content, '') <> '';
    END""",
)


def words(q: str) -> list[str]:
    """The words of a search. Punctuation and quotes are dropped rather than
    passed to the FTS parser, where they mean things."""
    return [w.lower() for w in _WORD.findall(q or "")][:MAX_WORDS]


def fts_query(q: str) -> str:
    """Every word must appear, each as a prefix: "foundat" finds "foundation"."""
    return " ".join(f'"{w}"*' for w in words(q))


def _has_table(conn: Any) -> bool:
    return conn.execute(text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :n"), {"n": TABLE}).first() is not None


def ensure(bind: Any) -> dict[str, Any]:
    """Create the index and its triggers when missing, and fill it for the
    messages it does not hold. Returns what it did, for the tests."""
    with bind.begin() as conn:
        created = False
        if not _has_table(conn):
            try:
                conn.execute(text(
                    f"CREATE VIRTUAL TABLE {TABLE} USING fts5("
                    "message_id UNINDEXED, body, tokenize='unicode61 remove_diacritics 2')"
                ))
                created = True
            except Exception as exc:  # noqa: BLE001  no FTS5 in this SQLite: search uses LIKE
                log.warning("chat search index unavailable: %s", exc)
                _STATE["fts"] = False
                return {"available": False, "filled": 0}
        _STATE["fts"] = True
        for statement in _TRIGGERS:
            conn.execute(text(statement))
        filled = 0 if not created else _fill(conn)
        if not created and not _matches(conn):
            conn.execute(text(f"DELETE FROM {TABLE}"))
            filled = _fill(conn)
    return {"available": True, "created": created, "filled": filled}


def _fill(conn: Any) -> int:
    result = conn.execute(text(
        f"INSERT INTO {TABLE}(rowid, message_id, body) SELECT rowid, id, content FROM chat_messages WHERE {_WANTED}"
    ))
    return int(result.rowcount or 0)


def _matches(conn: Any) -> bool:
    """Whether the index holds exactly the messages it should, by rowid and
    id (a VACUUM may renumber rowids; then the index is rebuilt)."""
    have = set(conn.execute(text(f"SELECT rowid, message_id FROM {TABLE}")).all())
    want = set(conn.execute(text(f"SELECT rowid, id FROM chat_messages WHERE {_WANTED}")).all())
    return have == want


def available() -> bool:
    return bool(_STATE["fts"])


def shown() -> Any:
    """The chats a person made. The chats behind agent runs (kind "agent")
    are left out of Recent chats, chat search and @ mentions."""
    from sqlalchemy import or_

    from core.database import ChatSession

    return or_(ChatSession.kind.is_(None), ChatSession.kind == "chat")


#: The matching line: this many characters at most, starting a little before the first hit.
LINE_CHARS = 160
LEAD_CHARS = 28


def line(content: str, tokens: list[str]) -> tuple[str, list[list[int]]]:
    """The part of a message around its first match, as plain text, and the
    `[start, end]` of each matching word in it. It starts close to the match,
    so the marked words show in a narrow list."""
    plain = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", content or "")  # [text](link) is its text
    plain = re.sub(r"==(?:[a-z]+:)?|\*\*|__|~~|`+|^#{1,6}\s*|^>\s*|^\s*(?:[-*+]|\d+[.)])\s+", "", plain, flags=re.M)
    plain = " ".join(plain.split())
    if not plain:
        return "", []
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in tokens) + r")\w*", re.IGNORECASE)
    first = pattern.search(plain)
    start = 0
    if first and first.start() > LEAD_CHARS:
        space = plain.find(" ", first.start() - LEAD_CHARS)
        start = space + 1 if 0 <= space < first.start() else first.start()
    end = min(len(plain), start + LINE_CHARS)
    if end < len(plain):
        space = plain.rfind(" ", start, end)
        if space > (first.end() if first else start):
            end = space
    lead = "..." if start > 0 else ""
    window = plain[start:end]
    hits = [[m.start() + len(lead), m.end() + len(lead)] for m in pattern.finditer(window)]
    return lead + window + ("..." if end < len(plain) else ""), hits


# Searching.


def _hits(db: Any, q: str) -> list[tuple[str, str, str, str, int, int]]:
    """(message id, session id, role, content, created_at, seq) for each
    matching message, newest first."""
    tokens = words(q)
    if not tokens:
        return []
    if available():
        try:
            return [tuple(r) for r in db.execute(text(
                f"SELECT m.id, m.session_id, m.role, m.content, m.created_at, m.seq FROM {TABLE} f "
                "JOIN chat_messages m ON m.rowid = f.rowid AND m.id = f.message_id "
                f"WHERE {TABLE} MATCH :q ORDER BY m.created_at DESC, m.seq DESC LIMIT :n"
            ), {"q": fts_query(q), "n": MAX_ROWS})]
        except Exception as exc:  # noqa: BLE001  a query FTS cannot parse finds nothing
            log.debug("chat fts query failed: %s", exc)
            return []
    where = " AND ".join(f"instr(lower(content), :w{i}) > 0" for i in range(len(tokens)))
    params: dict[str, Any] = {f"w{i}": t for i, t in enumerate(tokens)}
    return [tuple(r) for r in db.execute(text(
        f"SELECT id, session_id, role, content, created_at, seq FROM chat_messages WHERE {_WANTED} AND {where} "
        "ORDER BY created_at DESC, seq DESC LIMIT :n"
    ), {**params, "n": MAX_ROWS})]


def _turn_id(db: Any, session_id: str, seq: int) -> str:
    """The id the transcript gives the answer an assistant row belongs to:
    its first assistant row after the person's message."""
    after = db.execute(text(
        "SELECT max(seq) FROM chat_messages WHERE session_id = :s AND role = 'user' AND seq < :q"
    ), {"s": session_id, "q": seq}).scalar()
    row = db.execute(text(
        "SELECT id FROM chat_messages WHERE session_id = :s AND role = 'assistant' AND seq > :a ORDER BY seq LIMIT 1"
    ), {"s": session_id, "a": int(after) if after is not None else -1}).first()
    return str(row[0]) if row else ""


def search(db: Any, q: str, *, limit: int = MAX_CHATS, per_chat: int = PER_CHAT,
           exclude: str | None = None) -> list[dict[str, Any]]:
    """Chats whose messages match `q`, newest match first:
    `[{sessionId, title, at, matches: [{messageId, role, snippet, hits, at}]}]`.
    `hits` are `[start, end]` ranges in `snippet`. An empty query finds nothing."""
    from core.database import ChatSession

    tokens = words(q)
    if not tokens:
        return []
    groups: dict[str, dict[str, Any]] = {}
    for message_id, session_id, role, content, created_at, seq in _hits(db, q):
        if session_id == exclude:
            continue
        group = groups.get(session_id)
        if group is None:
            if len(groups) >= limit:
                continue
            group = groups[session_id] = {"sessionId": session_id, "at": created_at, "matches": []}
        if len(group["matches"]) >= per_chat:
            continue
        snippet, hits = line(content or "", tokens)
        turn = message_id if role == "user" else (_turn_id(db, session_id, seq) or message_id)
        if any(m["messageId"] == turn for m in group["matches"]):
            continue
        group["matches"].append({"messageId": turn, "role": role, "snippet": snippet, "hits": hits, "at": created_at})
    titles = {s.id: s.title for s in db.query(ChatSession).filter(ChatSession.id.in_(list(groups)), shown())} if groups else {}
    out = []
    for session_id, group in groups.items():
        if session_id not in titles:
            continue
        out.append({**group, "title": titles[session_id]})
    return out
