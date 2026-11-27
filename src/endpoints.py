"""Model servers the person added.

Two kinds, one table:
- a cloud provider (Anthropic, OpenAI, Gemini) with an API key;
- any OpenAI-compatible server by address (LM Studio, vLLM, llama.cpp,
  mlx-lm, a box on your network), with an optional key.

Ollama and LM Studio on this computer are found on their own and need no entry.

When a server is added, its address is checked by asking for its model list.
An address typed without `/v1` gets it added when the server only answers
there, so `http://box.local:8080` and `http://box.local:8080/v1` both work.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from core import secret_storage
from core.database import Endpoint, get_pref, get_secret, new_id, now_ms, set_pref, set_secret
from core.egress import Guard, HostScope, InvalidURL, build_url, scope_of
from core.exceptions import BadRequest, NotFound
from src import providers

CLOUD = {
    "anthropic": {"label": "Anthropic", "baseUrl": "https://api.anthropic.com"},
    "openai": {"label": "OpenAI", "baseUrl": "https://api.openai.com/v1"},
    "gemini": {"label": "Google Gemini", "baseUrl": "https://generativelanguage.googleapis.com"},
}
SERVER = "openai-compatible"


def short_name(model: str) -> str:
    """A model id for showing: `/models/qwen3-8b` becomes `qwen3-8b`."""
    text = str(model or "").replace("\\", "/").rstrip("/")
    # A file path (absolute, or a drive letter) shows only its last part.
    # "org/model" names from Hugging Face stay whole.
    if text.startswith("/") or (len(text) > 2 and text[1] == ":") or text.count("/") > 1:
        return text.split("/")[-1]
    return text


def _normalise(raw: str) -> str:
    text = str(raw or "").strip().rstrip("/")
    if not text:
        raise BadRequest("Type the server's address, such as http://192.168.1.20:8080.")
    if "://" not in text:
        text = f"http://{text}"
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise BadRequest("That address is not valid.") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BadRequest("Use an http or https address.")
    return text


def kind_of(provider: str, base_url: str) -> str:
    """cloud (the internet) or server (this computer or your network)."""
    if provider in CLOUD:
        return "cloud"
    return "cloud" if scope_of(base_url) is HostScope.PUBLIC else "server"


def host_of(base_url: str) -> str:
    try:
        return urlsplit(base_url).hostname or base_url
    except ValueError:
        return base_url


def info(row: Endpoint) -> dict[str, Any]:
    key = row.api_key or ""
    return {
        "id": row.id, "label": row.label, "provider": row.provider, "baseUrl": row.base_url,
        "kind": kind_of(row.provider, row.base_url), "host": host_of(row.base_url),
        "keySaved": bool(key), "keyHint": secret_storage.hint(key) if key else "",
    }


def all_endpoints(db: Session) -> list[Endpoint]:
    return list(db.scalars(select(Endpoint).order_by(Endpoint.created_at)))


def get(db: Session, endpoint_id: str) -> Endpoint:
    row = db.get(Endpoint, endpoint_id)
    if row is None:
        raise NotFound("That model server was removed.")
    return row


def target(row: Endpoint, model: str) -> providers.Target:
    return providers.Target(provider=row.provider, base_url=row.base_url, model=model, api_key=row.api_key or "",
                            label=row.label, kind=kind_of(row.provider, row.base_url))


async def _models_at(provider: str, base: str, key: str, transport: Any = None) -> list[str]:
    probe = providers.Target(provider=provider, base_url=base, model="", api_key=key)
    return await providers.list_models(probe, guard=Guard(endpoint_enabled=True), transport=transport)


async def _reachable(base: str, key: str, transport: Any = None) -> bool:
    """Whether `base/models` answers at all, even with an error."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        url = build_url(base, "models", Guard(endpoint_enabled=True))
        async with httpx.AsyncClient(trust_env=False, timeout=8.0, transport=transport) as client:
            response = await client.get(url, headers=headers)
        return response.status_code < 500 and response.status_code != 404
    except (httpx.HTTPError, InvalidURL):
        return False


async def resolve(provider: str, raw_base: str, key: str, transport: Any = None) -> tuple[str, list[str]]:
    """The working base URL and its models. Tries `/v1` when the plain
    address has no model list."""
    if provider in CLOUD:
        base = _normalise(raw_base or CLOUD[provider]["baseUrl"])
        models = await _models_at(provider, base, key, transport)
        if not models:
            raise BadRequest(f"{CLOUD[provider]['label']} did not accept the key, or could not be reached.")
        return base, models
    base = _normalise(raw_base)
    candidates = [base] if base.endswith("/v1") else [base, f"{base}/v1"]
    for candidate in candidates:
        models = await _models_at(SERVER, candidate, key, transport)
        if models:
            return candidate, models
    for candidate in candidates:
        if await _reachable(candidate, key, transport):
            return candidate, []
    raise BadRequest(f"No model server answered at {base}. Check the address and that the server is running.")


async def add(db: Session, payload: dict[str, Any], transport: Any = None) -> tuple[Endpoint, list[str]]:
    provider = str(payload.get("provider") or SERVER)
    if provider not in CLOUD and provider != SERVER:
        raise BadRequest("Unknown kind of model server.")
    key = str(payload.get("apiKey") or "").strip()
    if provider in CLOUD and len(key) < 8:
        raise BadRequest("Paste the API key.")
    base, models = await resolve(provider, str(payload.get("baseUrl") or ""), key, transport)
    label = str(payload.get("label") or "").strip()[:120] or (CLOUD[provider]["label"] if provider in CLOUD else host_of(base))
    row = next((r for r in all_endpoints(db) if r.provider == provider and r.base_url == base), None)
    if row is None:
        row = Endpoint(id=new_id(), provider=provider, base_url=base, label=label, created_at=now_ms())
        db.add(row)
    row.label = label
    if key or provider in CLOUD:
        row.api_key = key or None
    db.commit()
    return row, models


def remove(db: Session, endpoint_id: str) -> None:
    row = get(db, endpoint_id)
    db.delete(row)
    model = get_pref(db, "model")
    if isinstance(model, dict) and model.get("endpointId") == endpoint_id:
        set_pref(db, "model", None)
    db.commit()


async def models_of(row: Endpoint, transport: Any = None) -> list[str]:
    return await _models_at(row.provider, row.base_url, row.api_key or "", transport)


def migrate_single_key(db: Session) -> None:
    """Before model servers had their own table, a cloud model kept its key in
    one secret. Move it into a server entry once."""
    model = get_pref(db, "model")
    if not isinstance(model, dict) or model.get("kind") != "cloud" or model.get("endpointId"):
        return
    key = get_secret(db, "model.apiKey")
    provider = str(model.get("provider") or SERVER)
    row = Endpoint(id=new_id(), provider=provider if provider in CLOUD else SERVER,
                   base_url=str(model.get("baseUrl") or CLOUD.get(provider, {}).get("baseUrl", "")),
                   label=str(model.get("label") or provider), api_key=key or None, created_at=now_ms())
    db.add(row)
    set_pref(db, "model", {**model, "endpointId": row.id})
    set_secret(db, "model.apiKey", "")
    db.commit()
