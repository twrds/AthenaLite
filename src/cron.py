"""Cron expressions, read in this computer's local time.

Five fields: minute, hour, day of the month, month, day of the week
(0 or 7 is Sunday). Each field is `*`, a number, a range `a-b`, a step
`*/n` or `a-b/n`, or a list of those; months and days may be written as
`jan` or `mon`. As in cron itself, when both the day of the month and the
day of the week are given, either one is enough.

Times are naive local datetimes: "0 8 * * *" is eight in the morning where
this computer is, also after a change to or from summer time.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
DAY_NAMES = ["Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays"]
#: How far ahead `next_after` looks before it gives up (February 30 never comes).
SEARCH_DAYS = 366 * 5

_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
_FIELD_NAMES = ["minute", "hour", "day of the month", "month", "day of the week"]


@dataclass(frozen=True)
class Cron:
    text: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool

    def day_matches(self, day: dt.date) -> bool:
        if day.month not in self.months:
            return False
        weekday = (day.weekday() + 1) % 7
        in_month = day.day in self.days
        in_week = weekday in self.weekdays
        if self.any_day and self.any_weekday:
            return True
        if self.any_day:
            return in_week
        if self.any_weekday:
            return in_month
        return in_month or in_week


def _value(text: str, index: int) -> int:
    word = text.lower()
    if index == 3 and word in MONTHS:
        return MONTHS.index(word) + 1
    if index == 4 and word in DAYS:
        return DAYS.index(word)
    if not word.isdigit():
        raise ValueError(f"{text} is not a {_FIELD_NAMES[index]}.")
    return int(word)


def _field(text: str, index: int) -> frozenset[int]:
    low, high = _RANGES[index]
    out: set[int] = set()
    for part in text.split(","):
        if not part:
            raise ValueError(f"The {_FIELD_NAMES[index]} has an empty part.")
        base, _, step_text = part.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError(f"{part} has a step that is not a number.")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            a, _, b = base.partition("-")
            start, end = _value(a, index), _value(b, index)
        else:
            start = _value(base, index)
            end = high if step_text else start
        if not (low <= start <= high and low <= end <= high) or start > end:
            raise ValueError(f"{part} is outside the {_FIELD_NAMES[index]} ({low} to {high}).")
        out.update(range(start, end + 1, step))
    if index == 4 and 7 in out:
        out.discard(7)
        out.add(0)
    return frozenset(out)


def parse(text: str) -> Cron:
    """Read an expression, or raise ValueError with a sentence saying why not."""
    cleaned = " ".join(str(text or "").split())
    parts = cleaned.split(" ") if cleaned else []
    if len(parts) != 5:
        raise ValueError("A cron has five parts: minute, hour, day of the month, month and day of the week.")
    fields = [_field(part, i) for i, part in enumerate(parts)]
    return Cron(text=cleaned, minutes=fields[0], hours=fields[1], days=fields[2], months=fields[3], weekdays=fields[4],
                any_day=parts[2].startswith("*"), any_weekday=parts[4].startswith("*"))


def is_valid(text: str) -> bool:
    try:
        parse(text)
    except ValueError:
        return False
    return True


def next_after(expression: str | Cron, after: dt.datetime) -> dt.datetime | None:
    """The first time strictly after `after` (a naive local datetime), or None
    when the expression never comes true within SEARCH_DAYS."""
    cron = expression if isinstance(expression, Cron) else parse(expression)
    t = after.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    limit = after + dt.timedelta(days=SEARCH_DAYS)
    hours = sorted(cron.hours)
    minutes = sorted(cron.minutes)
    while t <= limit:
        if not cron.day_matches(t.date()):
            t = dt.datetime.combine(t.date() + dt.timedelta(days=1), dt.time())
            continue
        hour = next((h for h in hours if h >= t.hour), None)
        if hour is None:
            t = dt.datetime.combine(t.date() + dt.timedelta(days=1), dt.time())
            continue
        if hour > t.hour:
            t = t.replace(hour=hour, minute=0)
        minute = next((m for m in minutes if m >= t.minute), None)
        if minute is None:
            t = t.replace(minute=0) + dt.timedelta(hours=1)
            continue
        return t.replace(minute=minute)
    return None


def to_ms(when: dt.datetime) -> int:
    return int(when.timestamp() * 1000)


def from_ms(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000)


def next_ms(expression: str | Cron, after_ms: int) -> int | None:
    found = next_after(expression, from_ms(after_ms))
    return to_ms(found) if found is not None else None


# Words, for the schedule card and the run's notes.

_SIMPLE = re.compile(r"^(\d{1,2}) (\d{1,2}) (\*|\d{1,2}) \* (\*|1-5|\d)$")


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def words(expression: str) -> str:
    """"Every day at 08:00", "Weekdays at 09:00", "Mondays at 08:00",
    "On the 1st of each month at 08:00", or "Cron: 0 */2 * * *"."""
    cleaned = " ".join(str(expression or "").split())
    m = _SIMPLE.match(cleaned)
    if m and is_valid(cleaned):
        minute, hour, day, weekday = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
        at = f"{hour:02d}:{minute:02d}"
        if day == "*" and weekday == "*":
            return f"Every day at {at}"
        if day == "*" and weekday == "1-5":
            return f"Weekdays at {at}"
        if day == "*" and weekday.isdigit():
            return f"{DAY_NAMES[int(weekday) % 7]} at {at}"
        if weekday == "*" and day.isdigit():
            return f"On the {ordinal(int(day))} of each month at {at}"
    return f"Cron: {cleaned}"
