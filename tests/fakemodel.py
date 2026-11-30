"""Fake model servers for tests: scripted answers in each wire format.

A script is a list of turns; each turn is a list of parts:
    ("text", "Hello")            answer text
    ("think", "...")             reasoning text
    ("call", name, {args})       a tool call
The transport answers request N with turn N (the last turn repeats).
"""

from __future__ import annotations

import json
from typing import Any

import httpx


def _sse(frames: list[Any], *, events: list[str] | None = None) -> bytes:
    out = []
    for i, frame in enumerate(frames):
        head = f"event: {events[i]}\n" if events else ""
        body = frame if isinstance(frame, str) else json.dumps(frame)
        out.append(f"{head}data: {body}\n\n")
    return "".join(out).encode()


def openai_body(turn: list[tuple]) -> bytes:
    frames: list[Any] = []
    index = 0
    for part in turn:
        if part[0] == "text":
            for piece in (part[1][: len(part[1]) // 2], part[1][len(part[1]) // 2:]):
                frames.append({"choices": [{"delta": {"content": piece}}]})
        elif part[0] == "think":
            frames.append({"choices": [{"delta": {"reasoning_content": part[1]}}]})
        elif part[0] == "call":
            args = json.dumps(part[2])
            frames.append({"choices": [{"delta": {"tool_calls": [{"index": index, "id": f"call_{index}", "function": {"name": part[1], "arguments": args[:5]}}]}}]})
            frames.append({"choices": [{"delta": {"tool_calls": [{"index": index, "function": {"arguments": args[5:]}}]}}]})
            index += 1
    frames.append({"choices": [{"delta": {}, "finish_reason": "tool_calls" if index else "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    frames.append("[DONE]")
    return _sse(frames)


def anthropic_body(turn: list[tuple]) -> bytes:
    frames: list[Any] = [{"type": "message_start", "message": {"usage": {"input_tokens": 12}}}]
    names = ["message_start"]
    for i, part in enumerate(turn):
        if part[0] == "text":
            frames += [{"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": part[1]}},
                       {"type": "content_block_stop", "index": i}]
        elif part[0] == "think":
            frames += [{"type": "content_block_start", "index": i, "content_block": {"type": "thinking"}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "thinking_delta", "thinking": part[1]}},
                       {"type": "content_block_stop", "index": i}]
        elif part[0] == "call":
            args = json.dumps(part[2])
            frames += [{"type": "content_block_start", "index": i, "content_block": {"type": "tool_use", "id": f"toolu_{i}", "name": part[1], "input": {}}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "input_json_delta", "partial_json": args[:4]}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "input_json_delta", "partial_json": args[4:]}},
                       {"type": "content_block_stop", "index": i}]
    frames += [{"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}}, {"type": "message_stop"}]
    names += [f["type"] for f in frames[1:]]
    return _sse(frames, events=names)


def ollama_body(turn: list[tuple]) -> bytes:
    lines = []
    calls = []
    for part in turn:
        if part[0] == "text":
            lines.append({"message": {"role": "assistant", "content": part[1]}, "done": False})
        elif part[0] == "think":
            lines.append({"message": {"role": "assistant", "content": "", "thinking": part[1]}, "done": False})
        elif part[0] == "call":
            calls.append({"function": {"name": part[1], "arguments": part[2]}})
    if calls:
        lines.append({"message": {"role": "assistant", "content": "", "tool_calls": calls}, "done": False})
    lines.append({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 9, "eval_count": 4})
    return ("\n".join(json.dumps(line) for line in lines) + "\n").encode()


class FakeModel:
    """A MockTransport that answers chat requests from a script and records them."""

    def __init__(self, script: list[list[tuple]], dialect: str = "openai") -> None:
        self.script = script
        self.dialect = dialect
        self.requests: list[dict[str, Any]] = []
        #: GET requests (a long chat asks for the model's context size): kept
        #: apart, and answered as a server that does not say.
        self.lookups: list[str] = []
        self.fail_with: tuple[int, str] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.lookups.append(request.url.path)
            return httpx.Response(404)
        body = json.loads(request.content or b"{}")
        self.requests.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        if self.fail_with:
            status, text = self.fail_with
            self.fail_with = None
            return httpx.Response(status, text=text)
        turn = self.script[min(len(self.requests) - 1, len(self.script) - 1)]
        maker = {"openai": openai_body, "anthropic": anthropic_body, "ollama": ollama_body}[self.dialect]
        media = "application/x-ndjson" if self.dialect == "ollama" else "text/event-stream"
        return httpx.Response(200, content=maker(turn), headers={"content-type": media})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
