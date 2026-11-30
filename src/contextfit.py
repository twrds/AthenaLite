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

#: Shrinking: what is kept of an older message.
OLD_USER_KEEP = 2_000
OLD_ANSWER_KEEP = 2_500
OLD_RESULT_KEEP = 800
ROUND_RESULT_KEEP = 2_000
ARG_KEEP = 200

SUMMARY_PROMPT = (
    "You keep a running summary of a chat between a person and an assistant, so the chat can go on after its older "
    "messages are left out. Write the new summary from the summary so far and the messages to add: what the person "
    "asked for and decided, facts, names, numbers, file paths, the apps and pages made or changed, and what is still "
    "open. Short plain sentences or bullets, at most 300 words, in the language of the chat. Answer with the summary only."
)
SUMMARY_HEAD = "Earlier in this chat, summarized to make room (the messages themselves are left out):"

_told: dict[str, tuple[float, int | None]] = {}
_learned: dict[str, int] = {}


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


def budget(size: int, *, tight: bool = False) -> int:
    """Tokens the request may take: the room less what is kept for the answer.
    `tight` (an answer that was cut off, asked again) keeps half."""
    if tight:
        return size // 2
    return size - min(size // ANSWER_SHARE, MAX_ANSWER_RESERVE)


def filled(room_: Room, request: int, answer_chars: int) -> bool:
    """Whether an answer cut off at a length limit ran into the end of the
    context, rather than the most the model writes at a time."""
    if not room_.known:
        return True
    return request + text_tokens(answer_chars) >= room_.size * 0.6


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


def fit(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, size: int, *, tight: bool = False) -> Fitted:
    """`messages` starts with the system message; the last user message is
    the turn being answered, and what follows it are that turn's rounds."""
    limit = budget(size, tight=tight)
    if tokens(messages, tools) <= limit:
        return Fitted(clean(messages))
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=len(messages))
    latest = max((i for i, m in enumerate(messages) if m.get("role") == "assistant" and i > last_user), default=len(messages))
    older = [shrink(m, old=True) for m in messages[1:last_user]]
    current = messages[last_user:last_user + 1] + [shrink(m, old=False) for m in messages[last_user + 1:latest]] + messages[latest:]
    shrunk = [messages[0], *older, *current]
    if tokens(shrunk, tools) <= limit:
        return Fitted(clean(shrunk), shrunk=True)
    # Keep the newest earlier turns that fit; the rest are summarized.
    starts = [i for i, m in enumerate(older) if m.get("role") == "user"]
    if not starts:
        return Fitted(clean(shrunk), shrunk=True, over=True)
    # Of what the instructions, tools and the turn being answered leave, a share, so the next turns fit too.
    room_left = int((limit - tokens([messages[0], *current], tools) - SUMMARY_TOKENS) * KEEP_SHARE)
    keep = len(older)
    for start in reversed(starts):
        if tokens(older[start:]) > room_left:
            break
        keep = start
    if keep == 0:
        return Fitted(clean(shrunk), shrunk=True, over=True)
    return Fitted(clean([messages[0], *older[keep:], *current]), summarize=older[:keep], keep_from=1 + keep, shrunk=True)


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
                    ask: Callable[[list[dict[str, Any]]], Awaitable[str]]) -> str:
    """A summary of `previous` and `messages`, written by the model through
    `ask` (messages in, answer text out). A long stretch goes in parts that
    each fit in the room, the summary carried from one to the next."""
    text = transcript(messages)
    part = max(4_000, (budget(size) // 2 - SUMMARY_TOKENS) * CHARS_PER_TOKEN)
    summary = previous.strip()
    for start in range(0, len(text), part):
        chunk = text[start:start + part]
        answer = await ask([
            {"role": "system", "content": SUMMARY_PROMPT},
            {"role": "user", "content": f"Summary so far:\n{summary or '(none yet)'}\n\nMessages to add:\n{chunk}"},
        ])
        if answer.strip():
            summary = answer.strip()
    return summary
