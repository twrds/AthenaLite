"""The Vault while the app runs: its search index, kept current, and the
knowledge graph worker.

One index per vault folder, in `<data>/vault-index/`. A background thread
scans for changes every `SCAN_SECONDS` (by size and time, no file watcher);
writes made through the app re-index the file at once. When the Vault
setting changes, the old index and worker stop and new ones start.

The knowledge graph (Graphify) has three settings (Settings, General):
"links" (the default) maps notes, headings, [[links]] and properties with no
model, offline, in seconds; "ai" also sends each note to the default model so
it can name people, projects and ideas; "off" builds nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from pathlib import Path
from typing import Any

from core import config
from core.database import SessionLocal, engine, get_pref, get_secret

log = logging.getLogger("athena.vault")

SCAN_SECONDS = 45.0

_lock = threading.Lock()
_state: dict[str, Any] = {"vault": None, "index": None, "thread": None, "stop": None, "worker": None, "proxy": None,
                          "loop": None}


def _vault_path() -> Path | None:
    engine()
    db = SessionLocal()
    try:
        raw = get_pref(db, "vaultPath")
    finally:
        db.close()
    path = Path(raw) if raw else None
    return path if path and path.is_dir() else None


def _index_path(vault: Path) -> Path:
    digest = hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]
    return config.settings.data_dir / "vault-index" / f"{digest}.db"


def _publish(topic: str, payload: dict[str, Any]) -> None:
    from src import live

    live.publish(topic, payload)


def _scan_loop(index: Any, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            result = index.scan()
            if result.get("added") or result.get("updated") or result.get("removed"):
                _publish("vault", {"scan": result})
                current = _state.get("worker")
                if current is not None:
                    _call_soon(lambda w=current: w.request("change"))
        except Exception as exc:  # noqa: BLE001  a bad file must not stop the scanner
            log.warning("vault scan failed: %s", exc.__class__.__name__)
        stop.wait(SCAN_SECONDS)


def _call_soon(fn: Any) -> None:
    loop = _state.get("loop")
    if loop is not None and not loop.is_closed():
        loop.call_soon_threadsafe(fn)


def index() -> Any | None:
    """The index for the current Vault, starting it when the Vault changed."""
    from src.vaultindex import VaultIndex

    vault = _vault_path()
    with _lock:
        if vault is None:
            _stop_locked()
            return None
        if _state["vault"] == vault and _state["index"] is not None:
            return _state["index"]
        _stop_locked()
        path = _index_path(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        idx = VaultIndex(vault, path)
        stop = threading.Event()
        thread = threading.Thread(target=_scan_loop, args=(idx, stop), name="vault-scan", daemon=True)
        _state.update(vault=vault, index=idx, stop=stop, thread=thread)
        thread.start()
        return idx


def _stop_locked() -> None:
    if _state["stop"] is not None:
        _state["stop"].set()
    if _state["index"] is not None:
        try:
            _state["index"].close()
        except Exception:  # noqa: BLE001
            pass
    _state.update(vault=None, index=None, stop=None, thread=None)


def touch(rel: str) -> None:
    """The app changed a file: index it now and tell the graph."""
    idx = index()
    if idx is None:
        return
    try:
        idx.touch(rel)
    except Exception as exc:  # noqa: BLE001
        log.debug("touch failed: %s", exc)
    _publish("vault", {"changed": rel})
    worker = _state.get("worker")
    if worker is not None:
        _call_soon(lambda: worker.request("change"))


# The knowledge graph.


GRAPH_SETTINGS = ("links", "ai", "off")


def graph_setting(db: Any) -> str:
    value = get_pref(db, "graphModel", "links")
    # Earlier names for the same choices.
    return {"auto": "links", "on": "ai"}.get(value, value if value in GRAPH_SETTINGS else "links")


def graph_choice(db: Any) -> dict[str, Any] | None:
    """The model the graph uses, or None for links only (no model)."""
    model = get_pref(db, "model")
    if graph_setting(db) != "ai" or not isinstance(model, dict) or not model.get("model"):
        return None
    return model


def _graph_vault() -> Path | None:
    """The vault for the graph worker: none when the graph is off."""
    engine()
    db = SessionLocal()
    try:
        if graph_setting(db) == "off":
            return None
    finally:
        db.close()
    return _vault_path()


def graph_out(vault: Path) -> Path:
    """Where the graph for the current mode is."""
    from src import graph

    mode = "links" if graph_env().get("GRAPHIFY_BACKEND", "none") == "none" else "ai"
    return graph.out_dir(config.settings.data_dir, vault.resolve(), mode)


def graph_env() -> dict[str, str]:
    from src import endpoints, graph

    engine()
    db = SessionLocal()
    try:
        choice = graph_choice(db)
        key = None
        if choice and choice.get("endpointId"):
            try:
                row = endpoints.get(db, choice["endpointId"])
                key = row.api_key or None
                choice = {**choice, "provider": row.provider, "baseUrl": row.base_url}
            except Exception:  # noqa: BLE001  a removed server means no model
                choice = None
        elif choice and choice.get("kind") == "cloud":
            key = get_secret(db, "model.apiKey") or None
        return graph.backend_env(choice, key)
    finally:
        db.close()


def _proxy_env() -> dict[str, str]:
    proxy = _state.get("proxy")
    return proxy.env() if proxy is not None and proxy.url else {}


async def start(loop: asyncio.AbstractEventLoop) -> None:
    """At app start: the egress proxy for the graph builder, and its worker."""
    from src import graph
    from src.egressproxy import EgressProxy

    _state["loop"] = loop
    index()

    def guard() -> Any:
        from src import chat

        engine()
        db = SessionLocal()
        try:
            return chat.guard_for(db, endpoint=True)
        finally:
            db.close()

    proxy = EgressProxy(guard_factory=guard, purpose="graph")
    try:
        await proxy.start()
        _state["proxy"] = proxy
    except OSError as exc:
        log.warning("egress proxy did not start: %s", exc)
    worker = graph.GraphWorker(
        vault_getter=_graph_vault, data_dir=config.settings.data_dir, env_getter=graph_env,
        extra_env_getter=_proxy_env, publish=_publish,
    )
    _state["worker"] = worker
    await worker.start()
    worker.request("start")


async def stop() -> None:
    worker = _state.pop("worker", None)
    if worker is not None:
        await worker.stop()
    proxy = _state.pop("proxy", None)
    if proxy is not None:
        await proxy.stop()
    with _lock:
        _stop_locked()
    _state["loop"] = None


def worker() -> Any | None:
    return _state.get("worker")


def status() -> dict[str, Any]:
    idx = index()
    w = worker()
    return {
        "index": idx.stats() if idx is not None else None,
        "graph": w.status() if w is not None else {"state": "off"},
    }
