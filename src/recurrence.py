"""Expanding an RRULE into the occurrences inside a window.

Expanded on read, not written out as rows: "every Monday, forever" stays
one row, and editing the series changes one row. The work is bounded by
the window and by `MAX_OCCURRENCES`, so a malformed rule cannot spin.

Supported: FREQ=DAILY, WEEKLY, MONTHLY, YEARLY with INTERVAL, COUNT, UNTIL,
BYDAY (with `2FR` or `-1MO` ordinals for monthly), BYMONTHDAY and BYMONTH.
BYSETPOS, BYYEARDAY, BYWEEKNO and WKST are ignored: an unsupported part
can add occurrences but never hides the event.

All-day events are dates and are expanded in UTC. A timed event with a
zone (`tz`) is expanded on its wall-clock time in that zone, so a 9:00
meeting stays at 9:00 after a daylight saving change.
"""

from __future__ import annotations

import datetime as dt

_UTC = dt.UTC

MAX_OCCURRENCES = 2000

DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
DAY_NAMES = {"MO": "Monday", "TU": "Tuesday", "WE": "Wednesday", "TH": "Thursday", "FR": "Friday", "SA": "Saturday", "SU": "Sunday"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def parse_rrule(text: str) -> dict[str, str]:
    """`FREQ=WEEKLY;BYDAY=MO,WE` to a dict. Case and prefix tolerant."""
    rule: dict[str, str] = {}
    body = (text or "").strip()
    if body.upper().startswith("RRULE:"):
        body = body[6:]
    for part in body.split(";"):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        rule[key.strip().upper()] = value.strip()
    return rule


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return 31
    return (dt.date(year, month + 1, 1) - dt.timedelta(days=1)).day


def _add_months(moment: dt.datetime, months: int) -> dt.datetime:
    """Clamped: the 31st plus a month is the last day of the shorter month."""
    total = moment.month - 1 + months
    year = moment.year + total // 12
    month = total % 12 + 1
    return moment.replace(year=year, month=month, day=min(moment.day, _days_in_month(year, month)))


def _byday(rule: dict[str, str]) -> list[tuple[int, int]]:
    """BYDAY to (ordinal, weekday) pairs. `2FR` is (2, 4), `MO` is (0, 0)."""
    out: list[tuple[int, int]] = []
    for token in rule.get("BYDAY", "").split(","):
        token = token.strip().upper()
        if not token:
            continue
        ordinal = 0
        code = token
        if len(token) > 2:
            head, code = token[:-2], token[-2:]
            try:
                ordinal = int(head)
            except ValueError:
                continue
        if code in DAYS:
            out.append((ordinal, DAYS.index(code)))
    return out


def _until(rule: dict[str, str]) -> int | None:
    raw = rule.get("UNTIL", "").strip()
    if not raw:
        return None
    from src.ical import parse_datetime

    try:
        stamp, all_day, _zone = parse_datetime(raw)
    except ValueError:
        return None
    # UNTIL as a date includes that whole day.
    return stamp + 86_399_999 if all_day else stamp


def _filter(rule: dict[str, str], key: str) -> set[int]:
    out: set[int] = set()
    for piece in rule.get(key, "").split(","):
        piece = piece.strip()
        if piece.isdigit() and int(piece) > 0:
            out.add(int(piece))
    return out


def occurrences(start_at: int, rrule: str, *, window_start: int, window_end: int, exdates: list[int] | None = None,
                tz: str = "", all_day: bool = False) -> list[int]:
    """Every start of this series inside [window_start, window_end), as UTC ms.
    Without a rule: [start_at] when it falls in the window."""
    excluded = set(exdates or [])
    if not (rrule or "").strip():
        return [start_at] if window_start <= start_at < window_end and start_at not in excluded else []
    rule = parse_rrule(rrule)
    freq = rule.get("FREQ", "").upper()
    if freq not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        return [start_at] if window_start <= start_at < window_end else []
    try:
        interval = max(1, int(rule.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    try:
        count = int(rule["COUNT"]) if "COUNT" in rule else None
    except ValueError:
        count = None
    until = _until(rule)
    days = _byday(rule)
    months = _filter(rule, "BYMONTH")
    month_days = _filter(rule, "BYMONTHDAY")

    zone = None
    if tz and not all_day:
        from src.ical import zone as find_zone

        zone = find_zone(tz)
    if zone is not None:
        origin = dt.datetime.fromtimestamp(start_at / 1000, zone).replace(tzinfo=None)
    else:
        origin = dt.datetime.fromtimestamp(start_at / 1000, _UTC).replace(tzinfo=None)

    def to_ms(moment: dt.datetime) -> int:
        return int(moment.replace(tzinfo=zone or _UTC).timestamp() * 1000)

    found: list[int] = []
    emitted = 0
    for moment in _candidates(origin, freq, interval, days, month_days):
        stamp = to_ms(moment)
        if moment < origin:
            continue
        if until is not None and stamp > until:
            break
        if months and moment.month not in months:
            continue
        if month_days and moment.day not in month_days:
            continue
        # COUNT means the first N of the series, not of the window.
        emitted += 1
        if count is not None and emitted > count:
            break
        if emitted >= MAX_OCCURRENCES or stamp >= window_end:
            break
        if stamp >= window_start and stamp not in excluded:
            found.append(stamp)
    return found


def _candidates(origin, freq, interval, days, month_days=frozenset()):  # type: ignore[no-untyped-def]
    """Candidate starts in ascending order. `occurrences` stops at the window."""
    if freq == "DAILY":
        step = dt.timedelta(days=interval)
        moment = origin
        for _ in range(MAX_OCCURRENCES * 2):
            yield moment
            moment += step
        return
    if freq == "WEEKLY":
        weekdays = sorted({day for _, day in days}) or [origin.weekday()]
        week_start = origin - dt.timedelta(days=origin.weekday())
        for index in range(MAX_OCCURRENCES * 2):
            base = week_start + dt.timedelta(weeks=index * interval)
            for weekday in weekdays:
                yield base + dt.timedelta(days=weekday)
        return
    if freq == "MONTHLY":
        for index in range(MAX_OCCURRENCES):
            base = _add_months(origin.replace(day=1), index * interval).replace(day=1)
            if not days:
                last = _days_in_month(base.year, base.month)
                if month_days:
                    yield from (base.replace(day=d) for d in sorted(month_days) if d <= last)
                else:
                    yield base.replace(day=min(origin.day, last))
                continue
            month = [c for ordinal, weekday in days for c in _nth_weekday(base, ordinal, weekday)]
            yield from sorted(set(month))
        return
    for index in range(MAX_OCCURRENCES):
        try:
            yield origin.replace(year=origin.year + index * interval)
        except ValueError:
            continue  # 29 February in a common year


def _nth_weekday(base: dt.datetime, ordinal: int, weekday: int):  # type: ignore[no-untyped-def]
    first = base.replace(day=1)
    day = 1 + (weekday - first.weekday()) % 7
    matches = []
    while day <= _days_in_month(base.year, base.month):
        matches.append(first.replace(day=day))
        day += 7
    if ordinal == 0:
        yield from matches
        return
    index = ordinal - 1 if ordinal > 0 else len(matches) + ordinal
    if 0 <= index < len(matches):
        yield matches[index]


def describe(rrule: str) -> str:
    """The rule as words for the page. An unknown rule is shown as it is."""
    rule = parse_rrule(rrule)
    freq = rule.get("FREQ", "").upper()
    if not freq:
        return ""
    names = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}
    if freq not in names:
        return rrule
    try:
        interval = max(1, int(rule.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    unit = names[freq]
    phrase = f"Every {unit}" if interval == 1 else f"Every {interval} {unit}s"
    days = [DAYS[day] for _, day in _byday(rule)]
    if days and freq == "WEEKLY":
        phrase += " on " + ", ".join(DAY_NAMES[day] for day in days)
    if "COUNT" in rule:
        phrase += f", {rule['COUNT']} times"
    elif "UNTIL" in rule:
        stamp = _until(rule)
        if stamp:
            moment = dt.datetime.fromtimestamp(stamp / 1000, _UTC)
            phrase += f", until {MONTHS[moment.month - 1]} {moment.day}, {moment.year}"
    return phrase
