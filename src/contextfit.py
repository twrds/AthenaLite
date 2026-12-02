"""Fitting a chat into the model's room: its context, in tokens.

A chat sends its recent messages with every turn. When they no longer fit in
the context the model has where it runs, with room kept for the answer:

1. Older turns shrink. Long tool call arguments (a whole app page written
   earlier), long tool results, and the files and pages sent with an earlier
   message become a short line. The model can read them again with its tools.
   Earlier rounds of the turn being answered shrink the same way; the newest
   round is sent whole.
2. If that is not enough, the model summarizes the oldest turns, and the
   summary stands in for them. src/chat.py saves it with the chat
   (`ChatSession.summary`, `summary_upto`), so it is written once and
   extended later rather than redone every turn.

The person's newest message is always sent whole. A chat that fits is sent as
it is, and a short one never asks the server anything.

Tokens are estimated from characters, on the safe side (CHARS_PER_TOKEN). The
room comes from the server (providers.context_size), or from what a server
said when it refused a request or cut an answer off (`learn`), or a default.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from src import providers

#: Characters per token, on the safe side: code, HTML and JSON run near 3.
CHARS_PER_TOKEN = 3
#: What one picture costs, roughly.
IMAGE_TOKENS = 1_500
#: Below this estimate a request is sent as it is, without asking the server.
FLOOR = 12_000
#: The share of the room kept for the answer (a quarter), and its most.
ANSWER_SHARE = 4
MAX_ANSWER_RESERVE = 32_000
#: When the server does not say.
DEFAULT_LOCAL = 32_768
DEFAULT_CLOUD = 128_000
#: How long what a server said is trusted (a model can be loaded again with another size).
CACHE_SECONDS = 300
#: After summarizing, the turns kept fill at most this share of the room the
#: instructions, the tools and the turn being answered leave.
KEEP_SHARE = 0.6
#: Room set aside for the summary itself.
SUMMARY_TOKENS = 1_500
#: A model on the person's own server re-reads the whole request whenever its
#: start changes, at a few hundred tokens a second, so a long chat there is
#: kept small: past COMPACT_AT of the room it is made smaller, down to
#: COMPACT_TO, and then grows again untouched (the server's cache stays good
#: between the two). Cloud models use the room up to the answer's share.
COMPACT_AT = 0.6
COMPACT_TO = 0.35
#: What the server counted against the estimate, per model: the estimate is
#: corrected by it (`calibrate`), within these bounds.
RATIO_LOW, RATIO_HIGH = 0.7, 3.0

#: Shrinking: what is kept of an older message.
OLD_USER_KEEP = 2_000
OLD_ANSWER_KEEP = 2_500
OLD_RESULT_KEEP = 800
ROUND_RESULT_KEEP = 2_000
ARG_KEEP = 200
#: An answer that took many steps: its newest TURN_KEEP_ROUNDS rounds stay as
#: they are, older ones keep STEP_KEEP characters of each result, and when
#: that is still too much the oldest are summarized into one note (`fold`).
TURN_KEEP_ROUNDS = 3
STEP_KEEP = 400
WORK_PROMPT = (
    "You keep notes on an assistant's work on one request, so it can go on after its earlier steps are left out. "
    "Write the new notes from the notes so far and the steps to add: what the person asked for, what was done, what "
    "was found (facts, names, numbers, file paths, links), the files and pages made or changed, what failed, and what "
    "is left to do. Short plain sentences or bullets, at most 400 words, in the language of the request. Answer with "
    "the notes only."
)
WORK_HEAD = "Notes on the work so far on this message (the earlier steps are left out to make room):"

SUMMARY_PROMPT = (
    "You keep a running summary of a chat between a person and an assistant, so the chat can go on after its older "
    "messages are left out. Write the new summary from the summary so far and the messages to add: what the person "
    "asked for and decided, facts, names, numbers, file paths, the apps and pages made or changed, and what is still "
    "open. Short plain sentences or bullets, at most 300 words, in the language of the chat. Answer with the summary only."
)
SUMMARY_HEAD = "Earlier in this chat, summarized to make room (the messages themselves are left out):"

_told: dict[str, tuple[float, int | None]] = {}
_learned: dict[str, int] = {}
_ratios: dict[str, float] = {}


def _key(target: providers.Target) -> str:
    return f"{target.provider}|{target.base_url}|{target.model}"


def _args(arguments: Any) -> str:
    return arguments if isinstance(arguments, str) else json.dumps(arguments or {}, ensure_ascii=False)


def tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    """About how many tokens a request takes, on the safe side."""
    total = text_cost(json.dumps(tools, ensure_ascii=False)) if tools else 0
    images = 0
    for m in messages:
        content = m.get("content")
        total += 4 + text_cost(content if isinstance(content, str) else json.dumps(content or "", ensure_ascii=False))
        for call in m.get("tool_calls") or []:
            total += 8 + text_cost(call.get("name") or "") + text_cost(_args(call.get("arguments")))
        images += len(m.get("images") or [])
    return total + images * IMAGE_TOKENS


_DIGIT = re.compile(r"\d")


def text_cost(text: str) -> int:
    """About how many tokens a text takes: every digit one (Qwen, Llama and
    DeepSeek tokenizers split numbers into single digits, so a sheet of
    numbers costs about a token a character), the rest CHARS_PER_TOKEN a token."""
    digits = len(_DIGIT.findall(text))
    return digits + (len(text) - digits) // CHARS_PER_TOKEN


def calibrate(target: providers.Target, estimate: int, counted: int) -> None:
    """The server said how many tokens a request took (`counted`): keep how
    far the estimate was off for this model, so the next estimates are right."""
    if estimate < 2_000 or counted <= 0:
        return
    seen = counted / estimate
    if not RATIO_LOW / 1.4 <= seen <= RATIO_HIGH * 1.4:
        # Far off either way is a count of something else (a cache, a summary of the prompt): not used.
        return
    seen = min(RATIO_HIGH, max(RATIO_LOW, seen))
    key = _key(target)
    held = _ratios.get(key)
    _ratios[key] = seen if held is None else round((held + seen) / 2, 4)


def ratio(target: providers.Target) -> float:
    """How much to scale an estimate for this model (1.0 until its server has counted one)."""
    return _ratios.get(_key(target), 1.0)


def text_tokens(chars: int) -> int:
    return max(0, chars) // CHARS_PER_TOKEN


# The room.


@dataclass
class Room:
    size: int
    #: True when the size came from the server or from what it said, not a default.
    known: bool


async def room(target: providers.Target, *, guard: Any = None, transport: Any = None) -> Room:
    key = _key(target)
    held = _told.get(key)
    if held and time.monotonic() - held[0] < CACHE_SECONDS:
        told = held[1]
    else:
        told = await providers.context_size(target, guard=guard, transport=transport)
        _told[key] = (time.monotonic(), told)
    learned = _learned.get(key)
    size = told or (DEFAULT_CLOUD if target.kind == "cloud" else DEFAULT_LOCAL)
    if learned:
        size = min(size, learned)
    return Room(size, bool(told or learned))


def learn(target: providers.Target, size: int) -> None:
    """The server showed the model has about this much room."""
    if size > 0:
        key = _key(target)
        _learned[key] = min(_learned.get(key, size), size)


def reset() -> None:
    """For tests."""
    _told.clear()
    _learned.clear()
    _ratios.clear()
    providers._slots.clear()


def budget(size: int, *, tight: bool = False) -> int:
    """Tokens the request may take: the room less what is kept for the answer.
    `tight` (an answer that was cut off, asked again) keeps half."""
    if tight:
        return size // 2
    return size - min(size // ANSWER_SHARE, MAX_ANSWER_RESERVE)


def filled(room_: Room, request: int, answer_chars: int, *, tokens: int | None = None) -> bool:
    """Whether an answer cut off at a length limit ran into the end of the
    context, rather than the most the model writes at a time. `tokens` is
    what the model wrote (text, thinking and the step it was writing), when
    known; otherwise it is guessed from `answer_chars`."""
    if not room_.known:
        return True
    return request + (tokens if tokens is not None else text_tokens(answer_chars)) >= room_.size * 0.6


# Shrinking.


def _left_out(count: int) -> str:
    return f"(... {count:,} characters left out to make room)"


def _cut(text: str, keep: int, note: str | None = None) -> str:
    if len(text) <= keep + 200:
        return text
    return f"{text[:keep]}\n\n{note or _left_out(len(text) - keep)}"


def _shrink_args(arguments: Any) -> Any:
    raw = _args(arguments)
    if len(raw) <= ARG_KEEP * 3:
        return arguments
    if not isinstance(arguments, dict):
        return {"note": _left_out(len(raw))}
    out: dict[str, Any] = {}
    for name, value in arguments.items():
        size = len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))
        out[name] = _left_out(size) if size > ARG_KEEP else value
    return out


def shrink(message: dict[str, Any], *, old: bool) -> dict[str, Any]:
    """A shorter copy. `old`: a message from an earlier turn; otherwise one
    from an earlier round of the turn being answered."""
    role = message.get("role")
    content = message.get("content") if isinstance(message.get("content"), str) else ""
    out = dict(message)
    if role == "user" and old:
        out["content"] = _cut(content, OLD_USER_KEEP,
                              f"(... {len(content) - OLD_USER_KEEP:,} more characters of this message, with the files and "
                              "pages sent with it, left out to make room. Read them again with the tools if they are needed.)")
    elif role == "assistant":
        if old:
            out["content"] = _cut(content, OLD_ANSWER_KEEP)
        if message.get("tool_calls"):
            out["tool_calls"] = [{**c, "arguments": _shrink_args(c.get("arguments"))} for c in message["tool_calls"]]
    elif role == "tool":
        out["content"] = _cut(content, OLD_RESULT_KEEP if old else ROUND_RESULT_KEEP)
        out.pop("images", None)
    return out


def clean(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Without the keys kept for this module (`_seq`)."""
    return [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages]


# Fitting.


@dataclass
class Fitted:
    #: What to send.
    messages: list[dict[str, Any]]
    #: Older messages to summarize (shrunk), oldest first; empty when none.
    summarize: list[dict[str, Any]] = field(default_factory=list)
    #: Where the kept messages start in the messages given, after summarizing.
    keep_from: int = 1
    shrunk: bool = False
    #: True when even this is more than the room.
    over: bool = False
    #: The earlier steps of the answer in progress to summarize into one note,
    #: as positions [start, end) in the messages given; (0, 0) for none.
    fold: tuple[int, int] = (0, 0)


def marks(size: int, *, tight: bool = False, local: bool = False) -> tuple[int, int]:
    """(past this a request is made smaller, down to this). For a model on
    the person's own server the two are apart (COMPACT_AT, COMPACT_TO); for
    a cloud model both are the room less the answer's share."""
    limit = budget(size, tight=tight)
    if not local:
        return limit, limit
    trigger, goal = min(limit, int(size * COMPACT_AT)), min(limit, int(size * COMPACT_TO))
    # Asked again after an answer ran out of room: smaller than the first time.
    return (trigger, int(goal * 0.7)) if tight else (trigger, goal)


def fit(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, size: int, *, tight: bool = False,
        local: bool = False, scale: float = 1.0) -> Fitted:
    """`messages` starts with the system message; the last user message is
    the turn being answered, and what follows it are that turn's rounds.

    In order: older turns and earlier rounds shrink; an answer that took
    many steps keeps less of its older steps (both the same every time, so a
    server's cache keeps working); then, aiming lower, older turns are
    summarized (`summarize`), and when the answer in progress alone is too
    much its oldest steps are summarized into one note (`fold`). `local`
    sets the two marks apart (`marks`); `scale` corrects the estimate by what
    the server counted (`ratio`)."""
    trigger, goal = marks(size, tight=tight, local=local)

    def cost(msgs: list[dict[str, Any]], with_tools: bool = True) -> int:
        return int(tokens(msgs, tools if with_tools else None) * scale)

    if cost(messages) <= trigger:
        return Fitted(clean(messages))
    # A note from the app inside the answer (`_note`, after a cut-off) belongs to the turn, not a new one.
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user" and not m.get("_note")), default=len(messages))
    latest = max((i for i, m in enumerate(messages) if m.get("role") == "assistant" and i > last_user), default=len(messages))
    older = [shrink(m, old=True) for m in messages[1:last_user]]
    current = messages[last_user:last_user + 1] + [shrink(m, old=False) for m in messages[last_user + 1:latest]] + messages[latest:]
    shrunk = [messages[0], *older, *current]
    if cost(shrunk) <= trigger:
        return Fitted(clean(shrunk), shrunk=True)
    # The answer in progress is most of it: its older steps keep a little of each result.
    if cost([messages[0], *current]) + SUMMARY_TOKENS > trigger * KEEP_SHARE:
        current = _steps_cut(current)
        shrunk = [messages[0], *older, *current]
        if cost(shrunk) <= trigger:
            return Fitted(clean(shrunk), shrunk=True)
    # From here on the request is made smaller for good, down to the goal.
    starts = [i for i, m in enumerate(older) if m.get("role") == "user"]
    # Of what the instructions, tools and the turn being answered leave, a share, so the next turns fit too
    # (the goal already leaves that room when it is set apart).
    share = KEEP_SHARE if goal == trigger else 1.0
    room_left = int((goal - cost([messages[0], *current]) - SUMMARY_TOKENS) * share)
    if starts:
        keep = len(older)
        for start in reversed(starts):
            if cost(older[start:], with_tools=False) > room_left:
                break
            keep = start
        if keep:
            return Fitted(clean([messages[0], *older[keep:], *current]), summarize=older[:keep], keep_from=1 + keep, shrunk=True)
    if room_left > 0:
        return Fitted(clean(shrunk), shrunk=True, over=cost(shrunk) > budget(size, tight=tight))
    # The answer in progress does not fit on its own: its oldest steps go into one note.
    rounds = [j for j, m in enumerate(current) if j > 0 and m.get("role") == "assistant"]
    bounds = rounds[1:len(rounds) - TURN_KEEP_ROUNDS + 1] if len(rounds) > TURN_KEEP_ROUNDS else []
    if not bounds:
        return Fitted(clean(shrunk), shrunk=True, over=True)
    cut = next((b for b in bounds if cost([messages[0], current[0], *current[b:]]) + SUMMARY_TOKENS <= goal), bounds[-1])
    over = cost([messages[0], current[0], *current[cut:]]) + SUMMARY_TOKENS > budget(size, tight=tight)
    # Older turns were summarized on an earlier pass (above), so `current[j]` is `messages[last_user + j]`.
    return Fitted(clean([messages[0], current[0], *current[cut:]]), shrunk=True, over=over, fold=(last_user + 1, last_user + cut))


def _steps_cut(current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The answer in progress with its rounds before the newest
    TURN_KEEP_ROUNDS keeping STEP_KEEP characters of each result."""
    rounds = [j for j, m in enumerate(current) if j > 0 and m.get("role") == "assistant"]
    if len(rounds) <= TURN_KEEP_ROUNDS:
        return current
    edge = rounds[-TURN_KEEP_ROUNDS]
    out = list(current)
    for j in range(1, edge):
        m = out[j]
        if m.get("role") == "tool" and isinstance(m.get("content"), str):
            out[j] = {**m, "content": _cut(m["content"], STEP_KEEP)}
        elif m.get("role") == "assistant" and isinstance(m.get("content"), str):
            out[j] = {**m, "content": _cut(m["content"], OLD_ANSWER_KEEP)}
    return out


def with_work(user: dict[str, Any], note: str) -> dict[str, Any]:
    """The message being answered, with the note that stands in for the
    answer's earlier steps under it (one note: a newer one replaces it)."""
    base = str(user.get("content") or "").split(f"\n\n{WORK_HEAD}", 1)[0]
    return {**user, "content": f"{base}\n\n{WORK_HEAD}\n{note.strip()}"}


def work_of(user: dict[str, Any]) -> str:
    """The note under the message being answered, or ""."""
    parts = str(user.get("content") or "").split(f"\n\n{WORK_HEAD}\n", 1)
    return parts[1] if len(parts) == 2 else ""


def with_summary(system: str, summary: str) -> str:
    return f"{system}\n\n{SUMMARY_HEAD}\n{summary.strip()}" if summary.strip() else system


# Summarizing.


def transcript(messages: list[dict[str, Any]]) -> str:
    """Messages as plain text for the summary."""
    lines = []
    for m in messages:
        content = m.get("content") if isinstance(m.get("content"), str) else ""
        if m.get("role") == "user":
            lines.append(f"Person: {content}")
        elif m.get("role") == "assistant":
            if content:
                lines.append(f"Assistant: {content}")
            for call in m.get("tool_calls") or []:
                lines.append(f"[The assistant used {call.get('name')}: {_args(call.get('arguments'))[:300]}]")
        elif m.get("role") == "tool":
            lines.append(f"[What {m.get('name') or 'the tool'} gave back: {content[:300]}]")
    return "\n\n".join(lines)


async def summarize(previous: str, messages: list[dict[str, Any]], size: int,
                    ask: Callable[[list[dict[str, Any]]], Awaitable[str]], *, prompt: str = SUMMARY_PROMPT) -> str:
    """A summary of `previous` and `messages`, written by the model through
    `ask` (messages in, answer text out). A long stretch goes in parts that
    each fit in the room, the summary carried from one to the next."""
    text = transcript(messages)
    part = max(4_000, (budget(size) // 2 - SUMMARY_TOKENS) * CHARS_PER_TOKEN)
    summary = previous.strip()
    for start in range(0, len(text), part):
        chunk = text[start:start + part]
        answer = await ask([
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Summary so far:\n{summary or '(none yet)'}\n\nMessages to add:\n{chunk}"},
        ])
        if answer.strip():
            summary = answer.strip()
    return summary
