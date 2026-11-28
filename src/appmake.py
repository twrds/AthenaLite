"""Making and changing an app with a model.

"Describe your own" and "Change this app" send the request, the current
page and a little of the app's data to the chosen model with the kit's
instructions (`src/prompts/apps.md`), and get a whole new page back. The
answer is checked (`apppage.clean_page`) before it is saved; a change keeps
the page it replaces as a version, so Undo puts it back.

A job runs on a loop of its own, so it goes on when the page is closed and
several apps can be worked on at once (one job per app). Its progress is
told on the live stream (topic `apps`) and kept in memory: a job that was
running when the app closed is gone, and the app keeps the page it had.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from core.database import SessionLocal, engine, get_pref
from core.exceptions import AthenaError, BadRequest
from src import apppage, apps, providers

log = logging.getLogger("athena.appmake")

PROMPT = Path(__file__).resolve().parent / "prompts" / "apps.md"
#: Room for a whole page in the answer, and for a model that thinks first. A
#: server whose window is smaller refuses, and the next, smaller room is asked for.
TOKEN_BUDGETS = (32_000, 16_000, 8_000)
MAX_TOKENS = TOKEN_BUDGETS[0]
REQUEST_LIMIT = 4000
#: How often progress is told while the answer streams in.
PROGRESS_EVERY = 1.5
#: Records of each collection shown to the model, and how much of each.
SAMPLE_RECORDS = 3
SAMPLE_CHARS = 600

_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None
_jobs: dict[str, dict[str, Any]] = {}
_tasks: dict[str, asyncio.Future] = {}


def _key(app_id: str) -> str:
    return app_id.lower()


def _runner_loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _lock:
        if _loop is None or _loop.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, name="app-jobs", daemon=True).start()
            _loop = loop
        return _loop


def _publish(app_id: str, job: dict[str, Any]) -> None:
    from src import live

    live.publish("apps", {"app": app_id, "job": public(job)})


def public(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if job is None:
        return None
    return {k: job[k] for k in ("id", "app", "kind", "request", "status", "phase", "chars", "thought", "startedAt", "endedAt", "error", "notes", "model")}


def job_of(app_id: str) -> dict[str, Any] | None:
    with _lock:
        return public(_jobs.get(_key(app_id)))


def running(app_id: str) -> bool:
    with _lock:
        job = _jobs.get(_key(app_id))
        return bool(job and job["status"] == "working")


def forget(app_id: str) -> None:
    """Drop a finished job's message (the person closed it)."""
    with _lock:
        job = _jobs.get(_key(app_id))
        if job and job["status"] != "working":
            _jobs.pop(_key(app_id), None)


# What the model is told.


def system_prompt() -> str:
    return PROMPT.read_text(encoding="utf-8").strip()


def _sample(records: dict[str, list[dict[str, Any]]]) -> str:
    if not records:
        return "The app has no saved records yet."
    lines = []
    for name, items in records.items():
        fields = sorted({k for r in items for k in (r.get("data") or {})})
        lines.append(f"Collection \"{name}\": {len(items)} records; fields: {', '.join(fields) or '(none)'}"
                     + ("; records have a markdown body" if any("body" in r for r in items) else ""))
        for record in items[:SAMPLE_RECORDS]:
            text = json.dumps({k: record[k] for k in ("id", "data", "body") if k in record}, ensure_ascii=False)
            lines.append("  " + (text if len(text) <= SAMPLE_CHARS else text[:SAMPLE_CHARS] + "..."))
    return "\n".join(lines)


def user_message(kind: str, request: str, *, name: str, html: str, records: dict[str, Any], source: dict[str, Any] | None) -> str:
    parts = []
    if kind == "make":
        parts.append(f"Make a new app named \"{name}\".\n\nWhat the person wants:\n{request}")
    else:
        parts.append(f"Change the app \"{name}\".\n\nWhat the person wants changed:\n{request}\n\nThe page now:\n```html\n{html}\n```")
    parts.append("Its saved data:\n" + _sample(records))
    if source:
        cols = ", ".join(source.get("columns") or [])
        first = json.dumps((source.get("rows") or [])[:3], ensure_ascii=False)[:1200]
        parts.append(f"It reads the data file Vault/{source.get('path')} with athena.source(): {source.get('total', 0)} rows, columns: {cols}.\nFirst rows: {first}")
    parts.append("Answer with the whole new page in one ```html block.")
    return "\n\n".join(parts)


# Starting and stopping.


def _vault() -> Path:
    engine()
    db = SessionLocal()
    try:
        return apps.vault_root(get_pref(db, "vaultPath"))
    finally:
        db.close()


def start(db: Any, app_id: str, request: str, *, kind: str = "change", model: dict[str, Any] | None = None,
          transport: Any = None) -> dict[str, Any]:
    """Start making or changing the app's page. Returns the job."""
    from src import chat, endpoints

    request = str(request or "").strip()
    if not request:
        raise BadRequest("Say what the app should do." if kind == "make" else "Say what to change.")
    if len(request) > REQUEST_LIMIT:
        raise BadRequest("That request is too long. Keep it under 4,000 characters.")
    vault = apps.vault_root(get_pref(db, "vaultPath"))
    app = apps.get_app(vault, app_id)
    if kind == "change" and apppage.EMPTY_MARK in app["html"]:
        # A stand-in page (the first try failed or was stopped): write it from scratch.
        kind = "make"
    target = chat.target_for(db, model if isinstance(model, dict) and model.get("model") else None)
    guard = chat.guard_for(db, endpoint=True)
    data = apps.data_for(vault, app["id"])
    message = user_message(kind, request, name=app["name"], html=app["html"] if kind != "make" else "",
                           records=data["records"], source=data["source"])
    job = {"id": f"{int(time.time() * 1000)}", "app": app["id"], "kind": kind, "request": request, "status": "working",
           "phase": "waiting", "chars": 0, "thought": 0, "startedAt": int(time.time() * 1000), "endedAt": None, "error": "", "notes": [],
           "model": endpoints.short_name(target.model)}
    with _lock:
        current = _jobs.get(_key(app["id"]))
        if current and current["status"] == "working":
            raise BadRequest("This app is already being changed. Wait for it, or stop it first.")
        _jobs[_key(app["id"])] = job
    messages = [{"role": "system", "content": system_prompt()}, {"role": "user", "content": message}]
    future = asyncio.run_coroutine_threadsafe(_drive(job, target, guard, messages, transport), _runner_loop())
    with _lock:
        _tasks[_key(app["id"])] = future
    _publish(app["id"], job)
    return public(job) or {}


def stop(app_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(_key(app_id))
        future = _tasks.get(_key(app_id))
    if job is None or job["status"] != "working":
        return public(job)
    if future is not None:
        future.cancel()
    job.update(status="stopped", endedAt=int(time.time() * 1000), error="")
    _publish(job["app"], job)
    return public(job)


def wait(app_id: str, timeout: float = 30.0) -> dict[str, Any] | None:
    """Block until a job ends. For tests."""
    with _lock:
        future = _tasks.get(_key(app_id))
    if future is not None:
        with contextlib.suppress(Exception):
            future.result(timeout)
    return job_of(app_id)


async def _drive(job: dict[str, Any], target: providers.Target, guard: Any, messages: list[dict[str, Any]], transport: Any) -> None:
    text: list[str] = []
    thought: list[str] = []
    told = 0.0
    stop = ""
    try:
        for attempt, budget in enumerate(TOKEN_BUDGETS):
            try:
                async for event in providers.stream_chat(target, messages, [], guard=guard, max_tokens=budget, transport=transport):
                    kind = event.get("type")
                    if kind == "text":
                        text.append(event.get("text") or "")
                        job["phase"] = "writing"
                        job["chars"] = sum(len(t) for t in text)
                    elif kind == "reasoning":
                        thought.append(event.get("text") or "")
                        job["thought"] = job.get("thought", 0) + len(event.get("text") or "")
                        if job["phase"] == "waiting":
                            job["phase"] = "thinking"
                    elif kind == "done":
                        stop = str(event.get("stop") or "")
                    if time.monotonic() - told > PROGRESS_EVERY:
                        told = time.monotonic()
                        _publish(job["app"], job)
                break
            except providers.ModelError as exc:
                # A server with a smaller window refuses the room asked for: ask for less.
                small = re.search(r"max_tokens|max_completion_tokens|context|too (many|long)|maximum", exc.message, re.I)
                if text or thought or not small or attempt == len(TOKEN_BUDGETS) - 1:
                    raise
        if job["status"] != "working":
            return
        answer = "".join(text)
        found = apppage.extract_html(answer)
        if not found.strip() and thought:
            # Some models write the page while thinking and run out before the answer.
            found = apppage.extract_html("".join(thought))
        if not found.strip():
            if stop in ("length", "max_tokens") or (thought and not answer.strip()):
                raise BadRequest("The model used all its room thinking and wrote no page. Try a shorter request, or a model that thinks less.")
            raise BadRequest("The answer had no page in it.")
        html, notes = apppage.clean_page(found)
        vault = await asyncio.to_thread(_vault)
        note = ("Before: " + job["request"].splitlines()[0])[:200]
        await asyncio.to_thread(apps.set_page, vault, job["app"], html, note=note, keep=job["kind"] != "make")
        from src import vaultservice

        await asyncio.to_thread(vaultservice.touch, f"{apps.APPS}/{job['app']}/{apps.PAGE}")
        job.update(status="done", phase="done", notes=notes)
    except asyncio.CancelledError:
        job.update(status="stopped", error="")
        await _no_page(job)
        raise
    except AthenaError as exc:
        job.update(status="failed", error=exc.message)
        await _no_page(job)
    except Exception as exc:  # noqa: BLE001  the person sees what failed, the job never hangs
        log.warning("app job failed: %s", exc.__class__.__name__)
        job.update(status="failed", error=f"Something went wrong: {exc.__class__.__name__}.")
        await _no_page(job)
    finally:
        if job["status"] in ("working",):
            job["status"] = "failed"
            job["error"] = job["error"] or "The answer stopped early."
        job["endedAt"] = int(time.time() * 1000)
        _publish(job["app"], job)


async def _no_page(job: dict[str, Any]) -> None:
    """A new app whose first page did not come: say so on the page, not "Writing..."."""
    if job["kind"] != "make":
        return
    try:
        vault = await asyncio.to_thread(_vault)
        app = await asyncio.to_thread(apps.get_app, vault, job["app"])
        if apppage.EMPTY_MARK in app["html"]:
            await asyncio.to_thread(apps.set_page, vault, job["app"], apppage.empty_page("This app has no page yet. Say what it should do below."),
                                    keep=False)
    except AthenaError:
        pass


def reset() -> None:
    """For tests."""
    with _lock:
        _jobs.clear()
        _tasks.clear()
