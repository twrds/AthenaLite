"""Talking to models: one streaming interface over three wire formats.

    openai     OpenAI, LM Studio, vLLM, llama.cpp, any OpenAI-compatible server,
               and Google Gemini through its OpenAI-compatible endpoint
    anthropic  Anthropic's Messages API
    ollama     Ollama's own /api/chat

Messages and tools are kept in one neutral shape and converted at the edge:

    {"role": "system" | "user" | "assistant" | "tool", "content": str,
     "tool_calls": [{"id", "name", "arguments": dict}],   # assistant only
     "tool_call_id": str, "name": str}                      # tool only

    tools: [{"name", "description", "parameters": <JSON schema>}]

`stream_chat()` yields events:

    {"type": "text", "text"}          answer text, as it arrives
    {"type": "reasoning", "text"}     thinking text, when the model shows it
    {"type": "tool_calls", "calls"}   once, at the end, when the model called tools
    {"type": "done", "stop", "usage": {"input", "output"}}

Every request goes through the network guard and is logged (core/netlog.py).
Every answer is counted for the tokens counter (src/tokencount.py): OpenAI-style
servers are asked for their counts (`stream_options`), and a server that does
not know that option is asked again without it.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from core import netlog
from core.egress import Guard, build_url
from core.exceptions import AthenaError, BadRequest, NetworkFailure
from src import tokencount

log = logging.getLogger("athena.providers")

#: Provider name to wire format.
DIALECTS = {
    "ollama": "ollama",
    "lmstudio": "openai",
    "openai": "openai",
    "openai-compatible": "openai",
    "gemini": "openai",
    "anthropic": "anthropic",
}

GEMINI_OPENAI_PATH = "/v1beta/openai"
ANTHROPIC_VERSION = "2023-06-01"
#: Ollama's context window for chat. Its default is small enough to drop the
#: tool list and the start of a conversation without saying so.
OLLAMA_NUM_CTX = 16384
#: Answers have no length cap of their own: a server lets the model write what
#: fits in its context. Anthropic needs a number, so it gets the most current
#: models write (128,000 when streamed, thinking included), and less for the
#: older models that refuse it (ANTHROPIC_FALLBACKS).
ANTHROPIC_MAX_TOKENS = 128000
ANTHROPIC_FALLBACKS = (64000, 32000, 8192, 4096)
#: Stop reasons that mean the answer was cut off at a length limit.
CUT_OFF = frozenset({"length", "max_tokens", "model_context_window_exceeded"})


class ModelError(AthenaError):
    kind = "model"
    status_code = 502


class ToolsUnsupported(ModelError):
    """The model or server refused tool definitions."""

    kind = "tools-unsupported"


class ImagesUnsupported(ModelError):
    """The model or server refused pictures: it cannot see."""

    kind = "images-unsupported"


class ContextFull(ModelError):
    """The server refused the request as longer than the model's context.
    `limit` is the context size in tokens when the server said it."""

    kind = "context-full"

    def __init__(self, message: str, limit: int | None = None) -> None:
        super().__init__(message)
        self.limit = limit


#: How servers say a request is longer than the context, and where they put its size.
_CONTEXT_FULL = re.compile(r"context[_ ]length[_ ]exceeded|maximum context length|exceeds? the (available )?context"
                           r"|context (size|window|length) (has been )?exceeded|prompt is too long|too many tokens"
                           r"|greater than the context length|context length of only", re.I)
_CONTEXT_LIMIT = (
    re.compile(r"maximum context length is (\d[\d,]*)", re.I),          # OpenAI, vLLM
    re.compile(r'"n_ctx"\s*:\s*(\d+)'),                                  # llama.cpp
    re.compile(r"context length of only (\d[\d,]*)", re.I),               # LM Studio
    re.compile(r"tokens? > (\d[\d,]*) maximum", re.I),                     # Anthropic
    re.compile(r"context (?:size|window|length)[^\d]{0,20}(\d[\d,]{3,})", re.I),
)


def _context_full(body: str, target: Target) -> ContextFull | None:
    if not _CONTEXT_FULL.search(body or ""):
        return None
    limit = None
    for pattern in _CONTEXT_LIMIT:
        found = pattern.search(body)
        if found:
            limit = int(found.group(1).replace(",", ""))
            break
    return ContextFull(f"The chat is longer than {target.model} has room for.", limit)


_NO_IMAGES = re.compile(r"image|vision|multimodal|multi-modal|mmproj", re.I)


@dataclass
class Target:
    provider: str
    base_url: str
    model: str
    api_key: str = ""
    label: str = ""
    kind: str = "local"
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def dialect(self) -> str:
        return DIALECTS.get(self.provider, "openai")

    def root(self) -> str:
        """The base URL the dialect's paths are joined onto."""
        base = self.base_url.rstrip("/")
        if self.provider == "gemini" and not base.endswith(GEMINI_OPENAI_PATH):
            base += GEMINI_OPENAI_PATH
        return base


def _client(timeout: float | httpx.Timeout | None = None, transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    from src.steadyhttp import SteadyTransport

    return httpx.AsyncClient(
        trust_env=False,
        # A flaky name lookup (a `.local` model server on Windows) is ridden out there.
        transport=transport or SteadyTransport(),
        timeout=timeout or httpx.Timeout(connect=10.0, read=300.0, write=60.0, pool=10.0),
    )


def _error_from(status: int, body: str, target: Target) -> AthenaError:
    excerpt = " ".join((body or "").split())[:300]
    lowered = excerpt.lower()
    if "does not support tools" in lowered or ("tool" in lowered and "not support" in lowered):
        return ToolsUnsupported(f"{target.model} cannot use tools.")
    if status in (400, 413, 422, 500):
        full = _context_full(body, target)
        if full is not None:
            return full
    if status in (400, 415, 422, 500) and _NO_IMAGES.search(lowered):
        return ImagesUnsupported(f"{target.model} cannot see images.")
    if status in (401, 403):
        return ModelError(f"{target.label or target.provider} refused the API key. Check it in Settings, Models.")
    if status == 404 and ("model" in lowered or not excerpt):
        return ModelError(f"{target.label or target.provider} has no model named {target.model}.")
    if status == 429:
        return ModelError(f"{target.label or target.provider} is rate limiting. Try again in a moment.")
    return ModelError(f"{target.label or target.provider} answered with an error ({status}). {excerpt}".strip())


# Converting messages and tools.


def _args_json(arguments: Any) -> str:
    if isinstance(arguments, str):
        return arguments
    return json.dumps(arguments or {}, ensure_ascii=False)


def parse_arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments as a dict. Models sometimes send a string, sometimes
    an object, sometimes an empty string."""
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {"_raw": str(raw)}
    return value if isinstance(value, dict) else {"_raw": value}


def _seen(images: list[dict[str, Any]]) -> str:
    labels = [i.get("label") or "a picture" for i in images]
    return "The pictures from the tool above: " + "; ".join(labels) + "."


def openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pictures from tools follow the tool results as one user message, since
    a tool message carries only text and nothing may come between the results."""
    out: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            parts: list[dict[str, Any]] = [{"type": "text", "text": _seen(pending)}]
            parts += [{"type": "image_url", "image_url": {"url": f"data:{i['mime']};base64,{i['data']}"}} for i in pending]
            out.append({"role": "user", "content": parts})
            pending.clear()

    for m in messages:
        role = m["role"]
        if role != "tool":
            flush()
        if role == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m.get("content") or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": _args_json(c.get("arguments"))}}
                    for c in m["tool_calls"]
                ],
            })
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "content": m.get("content", "")})
            pending += m.get("images") or []
        else:
            out.append({"role": role, "content": m.get("content", "")})
    flush()
    return out


def openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]


def anthropic_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """(system, messages). Tool results become user turns; turns with the same
    role are merged, because the API requires them to alternate."""
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        role = m["role"]
        if role == "system":
            system_parts.append(m.get("content", ""))
        elif role == "user":
            push("user", [{"type": "text", "text": m.get("content") or " "}])
        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for c in m.get("tool_calls") or []:
                blocks.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c.get("arguments") or {}})
            push("assistant", blocks or [{"type": "text", "text": " "}])
        elif role == "tool":
            content: Any = m.get("content", "")
            if m.get("images"):
                content = [{"type": "text", "text": content or " "}] + [
                    {"type": "image", "source": {"type": "base64", "media_type": i["mime"], "data": i["data"]}} for i in m["images"]]
            push("user", [{"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""), "content": content}])
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": " "}]})
    return "\n\n".join(p for p in system_parts if p), out


def anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]


def ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            out.append({"role": "user", "content": _seen(pending), "images": [i["data"] for i in pending]})
            pending.clear()

    for m in messages:
        role = m["role"]
        if role != "tool":
            flush()
        if role == "assistant" and m.get("tool_calls"):
            out.append({
                "role": "assistant",
                "content": m.get("content") or "",
                "tool_calls": [{"function": {"name": c["name"], "arguments": c.get("arguments") or {}}} for c in m["tool_calls"]],
            })
        elif role == "tool":
            out.append({"role": "tool", "content": m.get("content", ""), "tool_name": m.get("name", "")})
            pending += m.get("images") or []
        else:
            out.append({"role": role, "content": m.get("content", "")})
    flush()
    return out


# Decoding streams.


class ThinkSplitter:
    """Some servers send a model's thinking inside the answer text, between
    <think> and </think>. This moves it to reasoning events, also when a tag is
    split across two chunks."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.inside = False
        self.pending = ""
        self.started = False

    def feed(self, text: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        buffer = self.pending + text
        self.pending = ""
        while buffer:
            tag = self.CLOSE if self.inside else self.OPEN
            at = buffer.find(tag)
            if at >= 0:
                self._emit(out, buffer[:at])
                buffer = buffer[at + len(tag):]
                self.inside = not self.inside
                if not self.inside:
                    buffer = buffer.lstrip("\n")
                continue
            # Keep a possible start of the tag for the next chunk.
            keep = next((n for n in range(len(tag) - 1, 0, -1) if buffer.endswith(tag[:n])), 0)
            self._emit(out, buffer[: len(buffer) - keep] if keep else buffer)
            self.pending = buffer[len(buffer) - keep:] if keep else ""
            break
        return out

    def flush(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        self._emit(out, self.pending)
        self.pending = ""
        return out

    def _emit(self, out: list[dict[str, Any]], text: str) -> None:
        if text:
            out.append({"type": "reasoning" if self.inside else "text", "text": text})


async def _sse(response: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """(event, data) pairs from a server-sent event stream."""
    event = ""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data:
                yield event, "\n".join(data)
            event, data = "", []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


async def _stream_openai(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    splitter = ThinkSplitter()
    calls: dict[int, dict[str, Any]] = {}
    stop = ""
    usage = {"input": 0, "output": 0}
    async for _event, data in _sse(response):
        if data.strip() == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if chunk.get("error"):
            raise ModelError(str(chunk["error"].get("message") if isinstance(chunk["error"], dict) else chunk["error"])[:300])
        if chunk.get("usage"):
            usage = {"input": int(chunk["usage"].get("prompt_tokens") or 0), "output": int(chunk["usage"].get("completion_tokens") or 0)}
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            thinking = delta.get("reasoning_content") or delta.get("reasoning")
            if thinking:
                yield {"type": "reasoning", "text": thinking}
            if delta.get("content"):
                for event in splitter.feed(delta["content"]):
                    yield event
            for part in delta.get("tool_calls") or []:
                slot = calls.setdefault(int(part.get("index", len(calls))), {"id": "", "name": "", "arguments": ""})
                if part.get("id"):
                    slot["id"] = part["id"]
                function = part.get("function") or {}
                if function.get("name"):
                    slot["name"] += function["name"]
                if function.get("arguments"):
                    slot["arguments"] += function["arguments"] if isinstance(function["arguments"], str) else json.dumps(function["arguments"])
            if choice.get("finish_reason"):
                stop = choice["finish_reason"]
    for event in splitter.flush():
        yield event
    if calls:
        yield {"type": "tool_calls", "calls": [
            {"id": c["id"] or f"call_{uuid.uuid4().hex[:12]}", "name": c["name"], "arguments": parse_arguments(c["arguments"])}
            for _, c in sorted(calls.items()) if c["name"]
        ]}
    yield {"type": "done", "stop": stop or ("tool_calls" if calls else "stop"), "usage": usage}


async def _stream_anthropic(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    blocks: dict[int, dict[str, Any]] = {}
    stop = ""
    usage = {"input": 0, "output": 0}
    async for event, data in _sse(response):
        try:
            payload = json.loads(data)
        except ValueError:
            continue
        kind = payload.get("type") or event
        if kind == "message_start":
            usage["input"] = int(((payload.get("message") or {}).get("usage") or {}).get("input_tokens") or 0)
        elif kind == "content_block_start":
            block = payload.get("content_block") or {}
            blocks[int(payload.get("index", 0))] = {"type": block.get("type"), "id": block.get("id", ""), "name": block.get("name", ""), "json": ""}
        elif kind == "content_block_delta":
            delta = payload.get("delta") or {}
            if delta.get("type") == "text_delta":
                yield {"type": "text", "text": delta.get("text", "")}
            elif delta.get("type") == "thinking_delta":
                yield {"type": "reasoning", "text": delta.get("thinking", "")}
            elif delta.get("type") == "input_json_delta":
                blocks.setdefault(int(payload.get("index", 0)), {"type": "tool_use", "id": "", "name": "", "json": ""})["json"] += delta.get("partial_json", "")
        elif kind == "message_delta":
            stop = (payload.get("delta") or {}).get("stop_reason") or stop
            usage["output"] = int((payload.get("usage") or {}).get("output_tokens") or usage["output"])
        elif kind == "error":
            raise ModelError(str((payload.get("error") or {}).get("message") or "The model stopped with an error.")[:300])
    calls = [{"id": b["id"], "name": b["name"], "arguments": parse_arguments(b["json"])} for _, b in sorted(blocks.items()) if b.get("type") == "tool_use"]
    if calls:
        yield {"type": "tool_calls", "calls": calls}
    yield {"type": "done", "stop": stop or "end_turn", "usage": usage}


async def _stream_ollama(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    splitter = ThinkSplitter()
    calls: list[dict[str, Any]] = []
    stop = ""
    usage = {"input": 0, "output": 0}
    async for line in response.aiter_lines():
        if not line.strip():
            continue
        try:
            chunk = json.loads(line)
        except ValueError:
            continue
        if chunk.get("error"):
            raise ModelError(str(chunk["error"])[:300])
        message = chunk.get("message") or {}
        if message.get("thinking"):
            yield {"type": "reasoning", "text": message["thinking"]}
        if message.get("content"):
            for event in splitter.feed(message["content"]):
                yield event
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            calls.append({"id": call.get("id") or f"call_{uuid.uuid4().hex[:12]}", "name": function.get("name", ""),
                          "arguments": parse_arguments(function.get("arguments"))})
        if chunk.get("done"):
            stop = chunk.get("done_reason") or "stop"
            usage = {"input": int(chunk.get("prompt_eval_count") or 0), "output": int(chunk.get("eval_count") or 0)}
    for event in splitter.flush():
        yield event
    if calls:
        yield {"type": "tool_calls", "calls": [c for c in calls if c["name"]]}
    yield {"type": "done", "stop": stop or "stop", "usage": usage}


# Requests.


def _request(target: Target, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *,
             max_tokens: int | None, temperature: float | None, reasoning: str | None = None,
             slot: int | None = None) -> tuple[str, dict[str, str], dict[str, Any]]:
    """(path, headers, body) for one streamed chat request. `slot` pins it to
    one of a llama.cpp server's slots (`slot_count`), so a helper does not
    push the chat's cached start out of the slot the chat uses."""
    path, headers, body = _request_body(target, messages, tools, max_tokens=max_tokens, temperature=temperature)
    if slot is not None and target.dialect == "openai":
        body["id_slot"] = int(slot)
    # How much the model thinks (src/reasoning.py): nothing for auto.
    from src import reasoning as thinking

    body.update(thinking.fields(target.dialect, target.base_url, target.model, reasoning, provider=target.provider))
    return path, headers, body


def _request_body(target: Target, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *,
                  max_tokens: int | None, temperature: float | None) -> tuple[str, dict[str, str], dict[str, Any]]:
    headers = {"Content-Type": "application/json", **target.extra_headers}
    if target.dialect == "anthropic":
        system, wire = anthropic_messages(messages)
        body: dict[str, Any] = {"model": target.model, "messages": wire, "max_tokens": max_tokens or ANTHROPIC_MAX_TOKENS, "stream": True}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = anthropic_tools(tools)
        if temperature is not None:
            body["temperature"] = temperature
        headers.update({"x-api-key": target.api_key, "anthropic-version": ANTHROPIC_VERSION})
        return "v1/messages", headers, body
    if target.dialect == "ollama":
        body = {"model": target.model, "messages": ollama_messages(messages), "stream": True,
                "options": {"num_ctx": OLLAMA_NUM_CTX}}
        if max_tokens:
            body["options"]["num_predict"] = max_tokens
        if tools:
            body["tools"] = openai_tools(tools)
        if temperature is not None:
            body["options"]["temperature"] = temperature
        return "api/chat", headers, body
    body = {"model": target.model, "messages": openai_messages(messages), "stream": True,
            # The token counts come in a last chunk only when asked for.
            "stream_options": {"include_usage": True}}
    if max_tokens:
        body["max_tokens"] = max_tokens
    if tools:
        body["tools"] = openai_tools(tools)
    if temperature is not None:
        body["temperature"] = temperature
    if target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    return "chat/completions", headers, body


async def stream_chat(
    target: Target,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    guard: Guard | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    reasoning: str | None = None,
    slot: int | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """`max_tokens` None lets the answer be as long as the model's room allows.
    `reasoning` is the person's choice (src/reasoning.py); a server that
    refuses it is asked again without it, and a `reasoning_refused` event says so."""
    if not target.model:
        raise BadRequest("Choose a model first, in the composer or in Settings, Models.")
    if target.dialect == "anthropic" and max_tokens is None:
        # Anthropic needs a cap: the largest it takes, then smaller for older models.
        for cap in (ANTHROPIC_MAX_TOKENS, *ANTHROPIC_FALLBACKS):
            try:
                async for event in stream_chat(target, messages, tools, guard=guard, max_tokens=cap,
                                               temperature=temperature, transport=transport, reasoning=reasoning, slot=slot):
                    if event.get("type") == "reasoning_refused":
                        reasoning = None
                    yield event
                return
            except ModelError as exc:
                if "max_tokens" not in exc.message or cap == ANTHROPIC_FALLBACKS[-1]:
                    raise
                log.info("%s refused max_tokens %d, trying less", target.model, cap)
        return
    path, headers, body = _request(target, messages, tools or [], max_tokens=max_tokens, temperature=temperature,
                                   reasoning=reasoning, slot=slot)
    from src import reasoning as thinking

    sent_reasoning = set(thinking.fields(target.dialect, target.base_url, target.model, reasoning, provider=target.provider))
    url = build_url(target.root(), path, guard or Guard(endpoint_enabled=True))
    decode = {"anthropic": _stream_anthropic, "ollama": _stream_ollama}.get(target.dialect, _stream_openai)
    name = target.label or target.provider
    key = uuid.uuid4().hex
    retried = False
    written = 0
    counted: int | None = None
    try:
        with netlog.purpose("chat"):
            for attempt in (1, 2, 3):
                started = False
                async with _client(transport=transport) as client:
                    try:
                        async with client.stream("POST", url, headers=headers, json=body) as response:
                            if response.status_code >= 400:
                                text = (await response.aread()).decode("utf-8", "replace")
                                if "stream_options" in body and "stream_options" in text and not started:
                                    # An older server that does not know the option: ask without it.
                                    body = {k: v for k, v in body.items() if k != "stream_options"}
                                    continue
                                if sent_reasoning and not started and thinking.rejected(response.status_code, text):
                                    # It does not take the reasoning setting: ask without it, and say so.
                                    body = {k: v for k, v in body.items() if k not in sent_reasoning}
                                    sent_reasoning = set()
                                    yield {"type": "reasoning_refused"}
                                    continue
                                raise _error_from(response.status_code, text, target)
                            async for event in decode(response):
                                started = True
                                kind = event.get("type")
                                if kind in ("text", "reasoning"):
                                    written += len(event.get("text") or "")
                                    tokencount.progress(key, tokencount.estimate(written))
                                elif kind == "tool_calls":
                                    written += sum(len(_args_json(c.get("arguments"))) + len(c.get("name") or "") for c in event.get("calls") or [])
                                elif kind == "done":
                                    counted = int((event.get("usage") or {}).get("output") or 0) or None
                                yield event
                        return
                    except httpx.TimeoutException as exc:
                        log.warning("model %s timed out: %s: %s", name, type(exc).__name__, exc)
                        raise NetworkFailure(f"{name} did not answer in time.") from exc
                    except httpx.ConnectError as exc:
                        log.warning("model %s not reachable: %s", name, exc)
                        from src.steadyhttp import lookup_failed

                        host = urlsplit(target.base_url).hostname or ""
                        if lookup_failed(exc) and host:
                            raise NetworkFailure(f"Could not reach {name}: this computer could not look up {host}. "
                                                 "Its IP address in Settings, Models avoids that.") from exc
                        raise NetworkFailure(f"Could not reach {name} at {target.base_url}.") from exc
                    except httpx.HTTPError as exc:
                        # The server answered, then the answer broke off. Before
                        # anything arrived (no text, no tool run) it is asked once more.
                        log.warning("model %s stream broke off (attempt %d, %s): %s: %s", name, attempt,
                                    "after output" if started else "before output", type(exc).__name__, exc)
                        if started or retried:
                            raise NetworkFailure(f"The connection to {name} broke off while it was answering: {_broke_off(exc)}.") from exc
                        retried = True
    finally:
        # What the model wrote counts, whether the answer finished, failed or was stopped.
        tokencount.finish(key, counted if counted is not None else tokencount.estimate(written))


def _broke_off(exc: httpx.HTTPError) -> str:
    """Why a stream stopped, in words."""
    if isinstance(exc, httpx.RemoteProtocolError):
        return "the server closed the connection early"
    if isinstance(exc, httpx.DecodingError):
        return "the answer could not be decoded"
    if isinstance(exc, httpx.ReadError):
        return "the connection was reset"
    return f"{type(exc).__name__}"


async def list_models(target: Target, *, guard: Guard | None = None,
                      transport: httpx.AsyncBaseTransport | None = None) -> list[str]:
    """The model names a provider offers. Empty when it cannot be reached."""
    guard = guard or Guard(endpoint_enabled=True)
    headers = dict(target.extra_headers)
    if target.dialect == "ollama":
        path = "api/tags"
    elif target.dialect == "anthropic":
        path = "v1/models"
        headers.update({"x-api-key": target.api_key, "anthropic-version": ANTHROPIC_VERSION})
    else:
        path = "models"
        if target.api_key:
            headers["Authorization"] = f"Bearer {target.api_key}"
    try:
        url = build_url(target.root(), path, guard)
        with netlog.purpose("setup"):
            async with _client(timeout=8.0, transport=transport) as client:
                response = await client.get(url, headers=headers)
        if response.status_code >= 400:
            return []
        data = response.json()
    except (AthenaError, httpx.HTTPError, ValueError):
        return []
    if target.dialect == "ollama":
        names = [str(m.get("name") or m.get("model") or "") for m in data.get("models") or [] if isinstance(m, dict)]
    else:
        names = [str(m.get("id") or "") for m in data.get("data") or [] if isinstance(m, dict)]
        if target.provider == "gemini":
            names = [n.removeprefix("models/") for n in names]
    return sorted({n for n in names if n})



# How much room a model has.

#: Context sizes of the cloud services, in tokens, for when they do not say.
CLOUD_CONTEXT = {"anthropic": 200_000, "gemini": 1_000_000, "openai": 128_000}
#: Keys a model list may give the context size under (vLLM, OpenRouter, Groq, others).
_SIZE_KEYS = ("max_model_len", "context_length", "max_context_length", "context_window", "loaded_context_length")


def _size(value: Any) -> int | None:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return None
    return size if size >= 512 else None


async def context_size(target: Target, *, guard: Guard | None = None,
                       transport: httpx.AsyncBaseTransport | None = None) -> int | None:
    """The model's context in tokens, as its server says, or None when it says nothing.

    Ollama gets the context set with every request. LM Studio says what the
    model is loaded with; vLLM and others say it in their model list;
    llama.cpp's server says it in /props. Cloud services are known."""
    if target.dialect == "ollama":
        return OLLAMA_NUM_CTX
    if target.provider in CLOUD_CONTEXT:
        return CLOUD_CONTEXT[target.provider]
    guard = guard or Guard(endpoint_enabled=True)
    headers = dict(target.extra_headers)
    if target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    root = target.root()
    server = re.sub(r"/v\d+$", "", root)
    tries: list[tuple[str, str]] = []
    if target.provider == "lmstudio":
        tries.append((server, f"api/v0/models/{quote(target.model, safe='/')}"))
    tries += [(root, "models"), (server, "props")]
    with netlog.purpose("setup"):
        for base, path in tries:
            try:
                url = build_url(base, path, guard)
                async with _client(timeout=5.0, transport=transport) as client:
                    response = await client.get(url, headers=headers)
                if response.status_code >= 400:
                    continue
                data = response.json()
            except Exception:  # noqa: BLE001  a server that does not say is no error
                continue
            if not isinstance(data, dict):
                continue
            if path == "props":
                settings = data.get("default_generation_settings") or {}
                found = _size(data.get("n_ctx")) or _size(settings.get("n_ctx") if isinstance(settings, dict) else None)
            elif path == "models":
                entry = next((m for m in data.get("data") or [] if isinstance(m, dict) and m.get("id") == target.model), None)
                found = next((_size(entry.get(k)) for k in _SIZE_KEYS if entry and _size(entry.get(k))), None)
            else:
                # LM Studio: the size it is loaded with; a model not loaded yet says nothing certain.
                found = _size(data.get("loaded_context_length"))
            if found:
                return found
    return None


#: Slots a llama.cpp server said it has, by server: (when asked, how many).
_slots: dict[str, tuple[float, int]] = {}
SLOTS_KEEP = 300.0


async def slot_count(target: Target, *, guard: Guard | None = None, transport: httpx.AsyncBaseTransport | None = None) -> int:
    """How many requests the model's server keeps at once, each with its own
    cache: llama.cpp says it in /props (`total_slots`, set with -np). 1 for
    every other server, a cloud service, and a server that does not say."""
    if target.kind == "cloud" or target.dialect != "openai":
        return 1
    server = re.sub(r"/v\d+$", "", target.root())
    held = _slots.get(server)
    if held and time.monotonic() - held[0] < SLOTS_KEEP:
        return held[1]
    headers = dict(target.extra_headers)
    if target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    count = 1
    with netlog.purpose("setup"):
        try:
            url = build_url(server, "props", guard or Guard(endpoint_enabled=True))
            async with _client(timeout=5.0, transport=transport) as client:
                response = await client.get(url, headers=headers)
            data = response.json() if response.status_code < 400 else {}
            if isinstance(data, dict):
                count = max(1, int(data.get("total_slots") or 1))
        except Exception:  # noqa: BLE001  a server that does not say has one
            count = 1
    _slots[server] = (time.monotonic(), count)
    return count
