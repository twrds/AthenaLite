"""Full-text search over cached mail, built quietly in the background.

The Email page's search used to be a LIKE over every stored body, which is
fine for a few thousand messages and a second or two for twenty thousand.
This is the FTS5 index behind it: `mail_fts` holds the subject, sender and
text of the newest `mailIndexLimit` messages (5,000 by default; 0 means
every message) and answers a search in milliseconds.

Two rules from the person who asked for it. The index is built in batches
by a background loop, never at startup and never while a page waits, because
indexing twenty thousand bodies takes a minute and the app must not. And
the index is for the page's search box: chat's `mail_search` still reads
every cached message with LIKE, so "find my oldest email" reaches mail the
index never saw.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy import text

log = logging.getLogger("athena.mailindex")

TABLE = "mail_fts"
BATCH = 200
DEFAULT_LIMIT = 5_000
#: Per query, before the page's own filters.
MAX_HITS = 500

_READY: dict[str, bool] = {"available": True}
#: Database files whose index table exists, so it is created once per file.
_TABLES: set[str] = set()


def available(db: Any) -> bool:
    """Whether this SQLite has FTS5 at all (every build Athena ships does;
    a stripped system library might not)."""
    if not _READY["available"]:
        return False
    try:
        ensure_table(db)
        return True
    except Exception as exc:  # noqa: BLE001, one warning, then LIKE for the session
        log.warning("mail search index unavailable: %s", exc)
        _READY["available"] = False
        return False


def _key(db: Any) -> str:
    try:
        return str(db.get_bind().url)
    except Exception:  # noqa: BLE001  an unbound session: always check
        return ""


def ensure_table(db: Any) -> None:
    key = _key(db)
    if key and key in _TABLES:
        return
    db.execute(text(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {TABLE} USING fts5("
        "id UNINDEXED, subject, sender, body, tokenize='unicode61 remove_diacritics 2')"
    ))
    db.commit()
    if key:
        _TABLES.add(key)


def limit_from(prefs: dict[str, Any]) -> int:
    try:
        value = int(prefs.get("mailIndexLimit", DEFAULT_LIMIT))
    except (TypeError, ValueError):
        value = DEFAULT_LIMIT
    return max(0, value)


def _wanted_ids(db: Any, limit: int) -> list[str]:
    from sqlalchemy import select

    from core.database import MailMessage

    statement = select(MailMessage.id).order_by(MailMessage.date_at.desc().nullslast())
    if limit > 0:
        statement = statement.limit(limit)
    return [str(row) for row in db.scalars(statement)]


def _indexed_ids(db: Any) -> set[str]:
    return {str(row[0]) for row in db.execute(text(f"SELECT id FROM {TABLE}"))}


def status(db: Any, prefs: dict[str, Any]) -> dict[str, Any]:
    """How much of the mail the index covers, for the settings sheet."""
    from sqlalchemy import func, select

    from core.database import MailMessage

    total = int(db.scalar(select(func.count()).select_from(MailMessage)) or 0)
    if not available(db):
        return {"available": False, "indexed": 0, "total": total, "limit": limit_from(prefs)}
    indexed = int(db.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar() or 0)
    limit = limit_from(prefs)
    wanted = total if limit == 0 else min(limit, total)
    return {"available": True, "indexed": indexed, "total": total, "limit": limit, "wanted": wanted, "done": indexed >= wanted}


def index_batch(db: Any, prefs: dict[str, Any], batch: int = BATCH) -> int:
    """Index up to `batch` of the newest messages not yet indexed, and drop
    from the index what fell outside the newest `limit` (or was deleted).
    Returns how many rows changed, so the loop knows when it is done."""
    from core.database import MailMessage

    if not available(db):
        return 0
    limit = limit_from(prefs)
    wanted = _wanted_ids(db, limit)
    wanted_set = set(wanted)
    have = _indexed_ids(db)

    changed = 0
    stale = [mid for mid in have if mid not in wanted_set]
    if stale:
        for mid in stale[: batch * 5]:
            db.execute(text(f"DELETE FROM {TABLE} WHERE id = :id"), {"id": mid})
            changed += 1

    missing = [mid for mid in wanted if mid not in have][:batch]
    # A message whose text changed since it was indexed (a body that was a
    # snippet and is now whole, an edit) is re-indexed rather than trusted
    # by id alone. Lengths are compared, one query each side, so the check
    # costs nothing like reading every body.
    if len(missing) < batch:
        for mid in _changed_ids(db, wanted_set)[: batch - len(missing)]:
            db.execute(text(f"DELETE FROM {TABLE} WHERE id = :id"), {"id": mid})
            missing.append(mid)
    for mid in missing:
        row = db.get(MailMessage, mid)
        if row is None:
            continue
        sender = " ".join(part for part in (row.from_name or "", row.from_address or "") if part)
        db.execute(
            text(f"INSERT INTO {TABLE}(id, subject, sender, body) VALUES (:id, :subject, :sender, :body)"),
            {"id": mid, "subject": row.subject or "", "sender": sender, "body": _indexed_text(row)},
        )
        changed += 1
    db.commit()
    return changed


BODY_CAP = 200_000


def _indexed_text(row: Any) -> str:
    return (row.body or row.snippet or "")[:BODY_CAP]


def _changed_ids(db: Any, wanted: set[str]) -> list[str]:
    """Indexed messages whose stored text is a different length from what
    the index holds for them."""
    from sqlalchemy import func, select

    from core.database import MailMessage

    held = {str(r[0]): int(r[1] or 0) for r in db.execute(text(f"SELECT id, length(body) FROM {TABLE}"))}
    if not held:
        return []
    out: list[str] = []
    for mid, body_len, snippet_len in db.execute(
        select(MailMessage.id, func.length(MailMessage.body), func.length(MailMessage.snippet))
        .where(MailMessage.id.in_(list(held)))
    ):
        now = min(int(body_len or 0) or int(snippet_len or 0), BODY_CAP)
        if str(mid) in wanted and now != held[str(mid)]:
            out.append(str(mid))
    return out


def coverage_floor(db: Any) -> int | None:
    """The date of the oldest indexed message, when the index stops short of
    the cache; None when it covers everything (or holds nothing, in which
    case the caller is on LIKE anyway).

    An index over the newest 5,000 answers a search in milliseconds and
    says nothing about the 6,000th. For a while a search the index could
    answer at all was answered by the index alone, and a match older than
    its reach was missed unless *nothing* newer matched. The page and Find
    now ask LIKE for the part below this floor and merge.
    """
    from sqlalchemy import func, select

    from core.database import MailMessage

    if not available(db):
        return None
    indexed = int(db.execute(text(f"SELECT count(*) FROM {TABLE}")).scalar() or 0)
    if not indexed:
        return None
    total = int(db.scalar(select(func.count()).select_from(MailMessage)) or 0)
    if indexed >= total:
        return None
    oldest = db.execute(
        text(f"SELECT min(m.date_at) FROM {MailMessage.__tablename__} m JOIN {TABLE} f ON f.id = m.id")
    ).scalar()
    return int(oldest) if oldest is not None else None


def forget(db: Any, message_ids: list[str]) -> None:
    """Messages deleted from the cache leave the index at once."""
    if not message_ids or not available(db):
        return
    for mid in message_ids:
        db.execute(text(f"DELETE FROM {TABLE} WHERE id = :id"), {"id": mid})
    db.commit()


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def fts_query(q: str) -> str:
    """A search box's words as an FTS5 query: every word must appear, as a
    prefix, so "kbd fan" finds KBDfans. Punctuation is dropped rather than
    passed to the FTS parser, where it means things."""
    words = _TOKEN.findall(q or "")
    if not words:
        return ""
    return " ".join(f'"{w}"*' for w in words[:12])


def search(db: Any, q: str, *, limit: int = MAX_HITS) -> list[str]:
    """Message ids matching `q`, best first. Empty when the index has no
    answer, which the caller treats as "ask LIKE", not as "no mail"."""
    if not available(db):
        return []
    query = fts_query(q)
    if not query:
        return []
    try:
        rows = db.execute(
            text(f"SELECT id FROM {TABLE} WHERE {TABLE} MATCH :q ORDER BY rank LIMIT :n"),
            {"q": query, "n": limit},
        )
        return [str(r[0]) for r in rows]
    except Exception as exc:  # noqa: BLE001, a query FTS cannot parse is not an error page
        log.debug("mail fts query failed: %s", exc)
        return []


def rebuild(db: Any) -> None:
    """Throw the index away; the loop rebuilds it. For a changed limit or
    a suspect index."""
    if not available(db):
        return
    db.execute(text(f"DELETE FROM {TABLE}"))
    db.commit()
