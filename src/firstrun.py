"""First run: pick the Vault and a model.

The Vault is an Obsidian folder. Obsidian lists the vaults it knows in its
own `obsidian.json`; those come first, then folders with a `.obsidian/`
folder found in the usual places. Nothing is read inside a vault here, only
whether it exists.

Models: Ollama and LM Studio are looked for on this computer. A cloud
provider can be chosen with an API key instead, which is stored encrypted and
never sent back to the page.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session

from core import netlog, secret_storage
from core.database import get_pref, get_secret, now_ms, set_pref, set_secret
from core.egress import Guard, HostScope, InvalidURL, build_url, scope_of
from core.exceptions import BadRequest

# The Vault.

MAX_FOUND = 40


def obsidian_config_path() -> Path | None:
    """Where Obsidian keeps its list of vaults on this computer."""
    override = os.environ.get("ATHENA_LITE_OBSIDIAN_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        return Path(base) / "obsidian" / "obsidian.json" if base else None
    for candidate in (
        home / ".config" / "obsidian" / "obsidian.json",
        home / ".var" / "app" / "md.obsidian.Obsidian" / "config" / "obsidian" / "obsidian.json",
    ):
        if candidate.exists():
            return candidate
    return home / ".config" / "obsidian" / "obsidian.json"


def _search_roots(home: Path) -> list[Path]:
    return [
        home / "Documents",
        home / "Obsidian",
        home,
        home / "Library" / "Mobile Documents" / "iCloud~md~obsidian" / "Documents",
    ]


def _is_vault(path: Path) -> bool:
    try:
        return path.is_dir() and (path / ".obsidian").is_dir()
    except OSError:
        return False


def discover_vaults(home: Path | None = None) -> list[dict[str, Any]]:
    """Known vaults first (most recently opened), then ones found nearby."""
    home = home or Path.home()
    found: dict[str, dict[str, Any]] = {}

    config_path = obsidian_config_path()
    if config_path is not None and config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        vaults = data.get("vaults") if isinstance(data, dict) else None
        if isinstance(vaults, dict):
            for item in vaults.values():
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    continue
                path = Path(item["path"]).expanduser()
                if path.is_dir():
                    found[str(path)] = {"path": str(path), "name": path.name, "source": "obsidian",
                                        "lastOpened": int(item.get("ts") or 0)}

    for root in _search_roots(home):
        if len(found) >= MAX_FOUND:
            break
        try:
            children = sorted(root.iterdir()) if root.is_dir() else []
        except OSError:
            continue
        for child in children:
            if child.name.startswith(".") or str(child) in found:
                continue
            if _is_vault(child):
                found[str(child)] = {"path": str(child), "name": child.name, "source": "found", "lastOpened": 0}
                if len(found) >= MAX_FOUND:
                    break

    items = list(found.values())
    for item in items:
        item["display"] = display_path(item["path"])
    items.sort(key=lambda v: (v["source"] != "obsidian", -v["lastOpened"], v["name"].lower()))
    return items


def _forbidden(path: Path, home: Path) -> bool:
    """Folders that are never a Vault: the disk root, the home folder itself,
    and system folders."""
    if path == Path(path.anchor) or path == home:
        return True
    if home in path.parents:
        return False
    system = [Path("/System"), Path("/usr"), Path("/bin"), Path("/etc"), Path("/Library"),
              Path("/private"), Path("/var"), Path("/opt"), Path("/Applications")]
    windir = os.environ.get("SystemRoot")
    if windir:
        system.append(Path(windir))
    return any(path == item or item in path.parents for item in system)


def default_new_vault(home: Path | None = None) -> Path:
    home = home or Path.home()
    base = home / "Documents" if (home / "Documents").is_dir() else home
    candidate = base / "Athena Vault"
    number = 2
    while candidate.exists():
        candidate = base / f"Athena Vault {number}"
        number += 1
    return candidate


def choose_vault(db: Session, raw_path: str | None, *, create: bool = False, home: Path | None = None) -> dict[str, Any]:
    """Check and save the Vault folder. With `create`, make it (and its
    `.obsidian/` folder, so Obsidian opens it as a vault)."""
    home = (home or Path.home()).resolve()
    if create and not (raw_path or "").strip():
        path = default_new_vault(home)
    else:
        text = (raw_path or "").strip()
        if not text:
            raise BadRequest("Choose a folder.")
        path = Path(text).expanduser()
        if not path.is_absolute():
            raise BadRequest("Use a full folder path, such as ~/Documents/Notes.")
    path = path.resolve()
    if _forbidden(path, home):
        raise BadRequest("That folder cannot be a Vault. Pick a folder inside your home folder.")
    if create:
        try:
            path.mkdir(parents=True, exist_ok=True)
            (path / ".obsidian").mkdir(exist_ok=True)
        except OSError as exc:
            raise BadRequest(f"Could not make the folder: {exc.strerror or exc}") from exc
    if not path.is_dir():
        raise BadRequest("That folder does not exist.")
    if not os.access(path, os.W_OK):
        raise BadRequest("Athena Lite cannot write to that folder.")
    set_pref(db, "vaultPath", str(path))
    db.commit()
    return vault_info(str(path))


def display_path(path: str | Path) -> str:
    """The path with the home folder written as ~, for showing."""
    folder = Path(path)
    home = Path.home()
    try:
        rest = folder.relative_to(home)
    except ValueError:
        try:
            rest = folder.resolve().relative_to(home.resolve())
        except (ValueError, OSError):
            return str(folder)
    return "~" if str(rest) == "." else str(Path("~") / rest)


def vault_info(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    folder = Path(path)
    return {"path": str(folder), "display": display_path(folder), "name": folder.name,
            "exists": folder.is_dir(), "obsidian": _is_vault(folder)}


# Models.

LOCAL_SERVERS = (
    {"provider": "ollama", "label": "Ollama", "baseUrl": "http://127.0.0.1:11434"},
    {"provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1"},
)

CLOUD_PROVIDERS: dict[str, dict[str, str]] = {
    "anthropic": {"label": "Anthropic", "baseUrl": "https://api.anthropic.com"},
    "openai": {"label": "OpenAI", "baseUrl": "https://api.openai.com/v1"},
    "gemini": {"label": "Google Gemini", "baseUrl": "https://generativelanguage.googleapis.com"},
    "openai-compatible": {"label": "Other (OpenAI-compatible)", "baseUrl": ""},
}

PROBE_TIMEOUT = 1.5


async def _probe(client: httpx.AsyncClient, server: dict[str, str]) -> dict[str, Any]:
    result: dict[str, Any] = {**server, "running": False, "models": []}
    try:
        if server["provider"] == "ollama":
            response = await client.get(build_url(server["baseUrl"], "api/tags"))
            response.raise_for_status()
            items = response.json().get("models") or []
            models = [{"name": str(m.get("name") or m.get("model")), "size": int(m.get("size") or 0),
                       "modifiedAt": str(m.get("modified_at") or "")} for m in items if isinstance(m, dict)]
            models.sort(key=lambda m: m["modifiedAt"], reverse=True)
        else:
            response = await client.get(build_url(server["baseUrl"], "models"))
            response.raise_for_status()
            items = response.json().get("data") or []
            models = [{"name": str(m.get("id")), "size": 0, "modifiedAt": ""} for m in items if isinstance(m, dict) and m.get("id")]
        result["running"] = True
        result["models"] = [m for m in models if m["name"] and m["name"] != "None"]
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return result


async def detect_models(transport: httpx.AsyncBaseTransport | None = None) -> list[dict[str, Any]]:
    """Look for model servers on this computer. Loopback only, so nothing
    here leaves the computer."""
    with netlog.purpose("setup"):
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT, trust_env=False, transport=transport) as client:
            return list(await asyncio.gather(*(_probe(client, server) for server in LOCAL_SERVERS)))


def save_model(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    kind = payload.get("kind")
    provider = str(payload.get("provider") or "")
    model = str(payload.get("model") or "").strip()[:200]
    if kind == "local":
        server = next((s for s in LOCAL_SERVERS if s["provider"] == provider), None)
        if server is None:
            raise BadRequest("Unknown model server.")
        base_url = str(payload.get("baseUrl") or server["baseUrl"]).strip()
        if scope_of(base_url) not in (HostScope.LOOPBACK, HostScope.PRIVATE):
            raise BadRequest("A local model server must be on this computer or your network.")
        if not model:
            raise BadRequest("Choose a model.")
        value = {"kind": "local", "provider": provider, "label": server["label"], "baseUrl": base_url, "model": model}
    elif kind == "cloud":
        info = CLOUD_PROVIDERS.get(provider)
        if info is None:
            raise BadRequest("Unknown provider.")
        key = str(payload.get("apiKey") or "").strip()
        if len(key) < 8:
            raise BadRequest("Paste the API key.")
        base_url = str(payload.get("baseUrl") or info["baseUrl"]).strip()
        if not base_url:
            raise BadRequest("Add the server address.")
        try:
            build_url(base_url, "", Guard())
        except InvalidURL as exc:
            raise BadRequest(exc.message) from exc
        value = {"kind": "cloud", "provider": provider, "label": info["label"], "baseUrl": base_url, "model": model}
        set_secret(db, "model.apiKey", key)
    else:
        raise BadRequest("Choose a model or a provider.")
    set_pref(db, "model", value)
    db.commit()
    return model_info(db)


def model_info(db: Session) -> dict[str, Any] | None:
    value = get_pref(db, "model")
    if not isinstance(value, dict):
        return None
    info = {k: value.get(k) for k in ("kind", "provider", "label", "baseUrl", "model")}
    if value.get("kind") == "cloud":
        key = get_secret(db, "model.apiKey")
        info["keySaved"] = bool(key)
        info["keyHint"] = secret_storage.hint(key) if key else ""
    return info


def finish(db: Session) -> None:
    if not get_pref(db, "vaultPath"):
        raise BadRequest("Choose a Vault first.")
    set_pref(db, "setupDoneAt", now_ms())
    db.commit()
