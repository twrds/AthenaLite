"""How much a model thinks before it answers: the person's choice, per model.

The choice is one word: auto (send nothing, the model's own default), off,
low, medium or high for a model that takes levels, and off or on for one
that only switches thinking. `control()` says which a model takes, from its
name (a guess the server can correct: a server that refuses the setting is
asked again without it, and the model is remembered in the `noReasoning`
preference so the control hides). `fields()` is the whole mapping to what
each kind of server reads, in one place, so the same word means the same on
all of them.
"""

from __future__ import annotations

import re
from typing import Any

LEVELS = ("auto", "off", "low", "medium", "high", "on")
CONTROL_LEVELS = "levels"
CONTROL_SWITCH = "switch"

#: (part of the model's name, what it takes), the first match wins: the
#: specific "cannot" rows sit above the family rows they carve out of.
TABLE: tuple[tuple[str, str], ...] = (
    # OpenAI: GPT-5 and the o-series take reasoning_effort; GPT-4 and earlier refuse it.
    ("gpt-5", CONTROL_LEVELS), ("gpt-4", ""), ("gpt-3", ""),
    # Anthropic: effort on the current models; Claude 3.5 and older have no thinking.
    ("claude-3-5", ""), ("claude-3-haiku", ""), ("claude-3-opus", ""), ("claude-3-sonnet", ""),
    ("claude", CONTROL_LEVELS),
    # Gemini: 2.5 on has a thinking budget, which the OpenAI-style endpoint takes as reasoning_effort.
    ("gemini-1", ""), ("gemini-2.0", ""), ("gemini", CONTROL_LEVELS),
    ("gpt-oss", CONTROL_LEVELS),
    # Local families whose chat template switches thinking on and off.
    ("qwen3", CONTROL_SWITCH), ("qwq", CONTROL_SWITCH), ("deepseek-r1", CONTROL_SWITCH), ("deepseek-v3.1", CONTROL_SWITCH),
    ("magistral", CONTROL_SWITCH), ("phi4-reasoning", CONTROL_SWITCH), ("granite3.3", CONTROL_SWITCH),
    ("glm-4.5", CONTROL_SWITCH), ("glm-4.6", CONTROL_SWITCH), ("nemotron", CONTROL_SWITCH), ("smallthinker", CONTROL_SWITCH),
)
_O_SERIES = re.compile(r"(?:^|[^a-z0-9])o[134](?:$|[^a-z0-9])")
#: Claude models that cannot turn thinking off: Off gives them the least effort instead.
_ALWAYS_THINKS = ("claude-opus-5", "claude-fable", "claude-mythos")
#: Claude models where Off is thinking only between steps (the one "off" they take).
_BETWEEN_TOOLS = ("claude-sonnet-5-5",)
_CLOUD_OPENAI = ("api.openai.com", "openrouter.ai", "api.groq.com", "api.mistral.ai", "api.x.ai", "api.deepseek.com",
                 "api.together.xyz", "api.fireworks.ai")


def control(provider: str, model: str) -> str:
    """"levels", "switch", or "" when the model's thinking cannot be steered."""
    lower = (model or "").strip().lower()
    if _O_SERIES.search(lower):
        return CONTROL_LEVELS
    for needle, kind in TABLE:
        if needle in lower:
            return kind
    return ""


def level_of(choice: Any) -> str:
    return choice if isinstance(choice, str) and choice in LEVELS else "auto"


def fields(dialect: str, base_url: str, model: str, choice: Any, *, provider: str = "") -> dict[str, Any]:
    """The request fields that carry `choice` for this kind of server. Empty
    for auto, and for a model whose thinking cannot be steered."""
    level = level_of(choice)
    kind = control(provider, model)
    if level == "auto" or not kind:
        return {}
    lower = (model or "").lower()
    # A model that only switches hears any level as on; one with levels hears on as medium.
    if kind == CONTROL_SWITCH and level in ("low", "medium", "high"):
        level = "on"
    if kind == CONTROL_LEVELS and level == "on":
        level = "medium"

    if dialect == "anthropic":
        if level != "off":
            return {"output_config": {"effort": level}}
        if any(name in lower for name in _ALWAYS_THINKS):
            return {"output_config": {"effort": "low"}}
        if any(name in lower for name in _BETWEEN_TOOLS):
            return {"thinking": {"type": "between_tools"}, "output_config": {"effort": "low"}}
        return {"thinking": {"type": "disabled"}}

    if dialect == "ollama":
        if level == "off":
            return {"think": False}
        return {"think": level if kind == CONTROL_LEVELS and "gpt-oss" in lower else True}

    host = (base_url or "").lower()
    if "openrouter.ai" in host:
        return {"reasoning": {"enabled": False}} if level == "off" else {"reasoning": {"effort": level}}
    if any(name in host for name in _CLOUD_OPENAI) or "generativelanguage.googleapis.com" in host:
        if level == "off":
            # GPT-5 takes "minimal", Gemini "none"; the o-series cannot stop thinking.
            if lower.startswith("gpt-5"):
                return {"reasoning_effort": "minimal"}
            return {"reasoning_effort": "none"} if "gemini" in lower else {}
        return {"reasoning_effort": level}
    # A server on the person's own computer or network: llama.cpp, vLLM and SGLang switch
    # thinking in the chat template, LM Studio and vLLM read reasoning_effort. Both go, so
    # whichever the server reads, it reads the same choice.
    out: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": level != "off"}}
    if kind == CONTROL_LEVELS and level != "off":
        out["reasoning_effort"] = level
    return out


#: Field names a server's refusal mentions when it does not take the setting.
_FIELD_WORDS = ("reasoning_effort", "reasoning", "thinking", "effort", "output_config", "chat_template_kwargs",
                "enable_thinking", "think", "between_tools")
_REFUSING = ("unknown", "unsupported", "not support", "invalid", "unrecognized", "unexpected", "extra", "not allowed",
             "does not", "doesn't", "cannot", "is not", "not permitted")


def rejected(status: int, body: str) -> bool:
    """Whether an error is the server refusing the reasoning setting itself,
    rather than a bad key, a missing model or a full context."""
    if status not in (400, 422):
        return False
    text = (body or "").lower()
    return any(word in text for word in _FIELD_WORDS) and any(hint in text for hint in _REFUSING)


def table() -> list[list[str]]:
    """The name table for the page, which shows only the choices a model takes."""
    return [[needle, kind] for needle, kind in TABLE]
