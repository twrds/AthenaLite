"""The vault's knowledge graph, built by Graphify (PyPI `graphifyy`).

Graphify runs as a helper process, never in this process. Each run gets:

- an environment built from nothing: PATH, LANG and a few Python switches, the
  backend it should use (always named, so it never picks one from stray keys),
  the query log off, and the proxy variables the caller adds;
- its own home and temp folder under the output folder, so it cannot read
  `~/.graphify/providers.json` or refresh skills in the person's home folder;
- an output folder outside the vault (Obsidian would show anything inside it);
- stdin closed, output capped, and a time limit that kills its process group.

Two ways to build:

- no model (`GRAPHIFY_BACKEND=none`): `graphify update <vault>` reads the
  markdown itself: pages, headings, wikilinks and front matter. `graphify
  extract` would skip every note in this mode and write an empty graph;
- with a model: `graphify extract <vault> --out <out> --backend <name>`, which
  sends each changed note to the model. Incremental unless `update=False`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.exceptions import AthenaError

#: Seconds to wait after the last change before a run.
DEBOUNCE_SECONDS = 30.0
#: A steady stream of changes still gets a run after this long.
MAX_WAIT_SECONDS = 300.0
#: Bytes kept from each of stdout and stderr.
OUTPUT_LIMIT = 200_000
#: Folders in the vault Graphify never reads. `.trash/` is Obsidian's trash.
EXCLUDES = [".trash/"]
#: The command that runs Graphify. None finds it; tests point it at a fake.
COMMAND: list[str] | None = None

GRAPH_DIR = "graphify-out"
NO_BACKEND = "none"
LOCAL_PROVIDERS = {"ollama", "lmstudio", "openai-compatible"}


class GraphError(AthenaError):
    kind = "graph"
    status_code = 502


# ---------------------------------------------------------------------------
# Finding the tool and its folders


def _command() -> list[str] | None:
    if COMMAND is not None:
        return list(COMMAND)
    try:
        importlib.metadata.distribution("graphifyy")
        found = importlib.util.find_spec("graphify") is not None
    except (importlib.metadata.PackageNotFoundError, ImportError, ValueError):
        found = False
    if found:
        return [sys.executable, "-m", "graphify"]
    exe = shutil.which("graphify")
    return [exe] if exe else None


def available() -> bool:
    """True when Graphify can run in this environment."""
    command = _command()
    if not command:
        return False
    first = command[0]
    return Path(first).exists() or shutil.which(first) is not None


def _inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


def out_dir(data_dir: Path, vault: Path, mode: str = "links") -> Path:
    """`<data>/graph/<short hash of the vault path>[-ai]`. Never inside the vault.

    The two modes keep separate folders: an `update` run (links only) and an
    `extract` run (with a model) into the same folder undo each other's work."""
    key = hashlib.sha256(str(Path(vault).resolve()).encode("utf-8")).hexdigest()[:12]
    out = Path(data_dir) / "graph" / (key if mode == "links" else f"{key}-ai")
    if _inside(out, vault):
        raise GraphError("The app data folder is inside the vault, so the graph has nowhere safe to go.")
    return out


def graph_file(out: Path) -> Path:
    return Path(out) / GRAPH_DIR / "graph.json"


# ---------------------------------------------------------------------------
# Environment


def _base_env() -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": "en_US.UTF-8",
        "TMPDIR": os.environ.get("TMPDIR", ""),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        # Graphify re-executes itself to pin this unless it is set already.
        "PYTHONHASHSEED": "0",
        "GRAPHIFY_QUERY_LOG_DISABLE": "1",
        "GRAPHIFY_NO_TIPS": "1",
        # graph.html loads a script from a CDN; it is never written.
        "GRAPHIFY_VIZ_NODE_LIMIT": "0",
    }
    if os.name == "nt":
        for key in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR", "USERPROFILE", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
    return {k: v for k, v in env.items() if v}


def _with_v1(base: str) -> str:
    base = base.rstrip("/")
    return base if base.endswith("/v1") else f"{base}/v1"


def _without_v1(base: str) -> str:
    base = base.rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


def backend_env(model: dict | None, api_key: str | None) -> dict[str, str]:
    """The whole environment for a Graphify process, for the model picked for it.

    None, an unknown provider, or a cloud provider without a key gives the
    no-model mode. The app's own environment is never copied, so a key set
    there cannot reach Graphify.
    """
    env = _base_env()
    env["GRAPHIFY_BACKEND"] = NO_BACKEND
    if not model:
        return env
    provider = str(model.get("provider") or "")
    base = str(model.get("baseUrl") or "").strip()
    name = str(model.get("model") or "").strip()
    key = (api_key or "").strip()

    if provider == "ollama":
        if not name:
            return env
        env.update({
            "GRAPHIFY_BACKEND": "ollama",
            "OLLAMA_BASE_URL": _with_v1(base or "http://127.0.0.1:11434"),
            "OLLAMA_MODEL": name,
            # Graphify wants a key for an Ollama that is not on this computer.
            "OLLAMA_API_KEY": key or "ollama",
        })
    elif provider in ("lmstudio", "openai-compatible"):
        if not name or not base:
            return env
        if not urlsplit(base).path.strip("/"):
            base = _with_v1(base)
        env.update({
            "GRAPHIFY_BACKEND": "openai",
            "OPENAI_BASE_URL": base.rstrip("/"),
            "OPENAI_MODEL": name,
            "GRAPHIFY_OPENAI_MODEL": name,
            "OPENAI_API_KEY": key or "not-needed",
        })
    elif provider == "openai":
        if not key:
            return env
        env.update({
            "GRAPHIFY_BACKEND": "openai",
            "OPENAI_BASE_URL": (base or "https://api.openai.com/v1").rstrip("/"),
            "OPENAI_API_KEY": key,
        })
        if name:
            env["OPENAI_MODEL"] = env["GRAPHIFY_OPENAI_MODEL"] = name
    elif provider == "anthropic":
        if not key:
            return env
        env.update({
            "GRAPHIFY_BACKEND": "claude",
            "ANTHROPIC_BASE_URL": _without_v1(base or "https://api.anthropic.com"),
            "ANTHROPIC_API_KEY": key,
        })
        if name:
            env["ANTHROPIC_MODEL"] = name
    elif provider == "gemini":
        if not key:
            return env
        root = (base or "https://generativelanguage.googleapis.com").rstrip("/")
        if not root.endswith("/v1beta/openai"):
            root += "/v1beta/openai"
        env.update({"GRAPHIFY_BACKEND": "gemini", "GEMINI_BASE_URL": root + "/", "GEMINI_API_KEY": key})
        if name:
            env["GRAPHIFY_GEMINI_MODEL"] = name
    return env


def _is_local(env: dict[str, str]) -> bool:
    backend = env.get("GRAPHIFY_BACKEND")
    if backend == "ollama":
        return True
    return backend == "openai" and not env.get("OPENAI_BASE_URL", "").startswith("https://api.openai.com")


def _child_env(env: dict[str, str], out: Path) -> dict[str, str]:
    home, tmp = out / "home", out / "tmp"
    home.mkdir(parents=True, exist_ok=True)
    tmp.mkdir(parents=True, exist_ok=True)
    child = {str(k): str(v) for k, v in env.items()}
    child.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "TMPDIR": str(tmp),
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "GRAPHIFY_OUT": str(out / GRAPH_DIR),
    })
    child.setdefault("GRAPHIFY_BACKEND", NO_BACKEND)
    child.setdefault("GRAPHIFY_QUERY_LOG_DISABLE", "1")
    return child


# ---------------------------------------------------------------------------
# Running


async def _drain(stream: asyncio.StreamReader | None, limit: int) -> tuple[str, bool]:
    if stream is None:
        return "", False
    kept = bytearray()
    cut = False
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        room = limit - len(kept)
        if room > 0:
            kept += chunk[:room]
        if len(chunk) > room:
            cut = True
    return kept.decode("utf-8", "replace"), cut


def _kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if process.returncode is None:
                process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()


async def _run(args: list[str], *, env: dict[str, str], out: Path, timeout: float) -> dict[str, Any]:
    command = _command()
    if not command:
        raise GraphError("Graphify is not installed.")
    out.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        *command, *args, cwd=str(out), env=_child_env(env, out),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **kwargs,
    )
    readers = asyncio.gather(_drain(process.stdout, OUTPUT_LIMIT), _drain(process.stderr, OUTPUT_LIMIT))
    timed_out = False
    try:
        (stdout, _), (stderr, _) = await asyncio.wait_for(asyncio.shield(readers), timeout=timeout)
        await process.wait()
    except TimeoutError:
        timed_out = True
        _kill(process)
        (stdout, _), (stderr, _) = await readers
        await process.wait()
    except asyncio.CancelledError:
        _kill(process)
        with contextlib.suppress(BaseException):
            await readers
            await process.wait()
        raise
    return {
        "exit": None if timed_out else process.returncode,
        "timedOut": timed_out,
        "seconds": round(time.monotonic() - started, 2),
        "stdout": stdout,
        "stderr": stderr,
    }


def _last_lines(text: str, count: int = 3, limit: int = 500) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " ".join(lines[-count:])[:limit]


def _write_build_config(out: Path) -> None:
    """Graphify reads its exclude list from the output folder, not the vault."""
    path = out / GRAPH_DIR / ".graphify_build.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        config = {}
    if not isinstance(config, dict):
        config = {}
    config["excludes"] = list(EXCLUDES)
    path.write_text(json.dumps(config), encoding="utf-8")


async def build(vault: Path, out: Path, *, env: dict, update: bool = True, timeout: float = 3600) -> dict:
    """Build or update the graph of `vault` into `out`."""
    vault, out = Path(vault).resolve(), Path(out).resolve()
    result: dict[str, Any] = {"ok": False, "seconds": 0.0, "nodes": 0, "edges": 0, "error": None}
    if not vault.is_dir():
        result["error"] = "The vault folder is missing."
        return result
    if _inside(out, vault):
        result["error"] = "The graph folder cannot be inside the vault."
        return result
    if not available():
        result["error"] = "Graphify is not installed."
        return result
    _write_build_config(out)
    backend = str(env.get("GRAPHIFY_BACKEND") or NO_BACKEND)
    if backend == NO_BACKEND:
        args = ["update", str(vault)]
    else:
        args = ["extract", str(vault), "--out", str(out), "--backend", backend]
        for pattern in EXCLUDES:
            args += ["--exclude", pattern]
        if _is_local(env):
            args += ["--max-concurrency", "1"]
    if not update:
        args.append("--force")
    run = await _run(args, env={**env, "GRAPHIFY_BACKEND": backend}, out=out, timeout=timeout)
    result["seconds"] = run["seconds"]
    summary = load(out)
    if summary:
        result["nodes"], result["edges"] = summary["nodes"], summary["edges"]
    if run["timedOut"]:
        result["error"] = f"Graphify did not finish in {int(timeout)} seconds."
    elif run["exit"] != 0:
        result["error"] = _last_lines(run["stderr"]) or _last_lines(run["stdout"]) or f"Graphify stopped (exit {run['exit']})."
    elif summary is None:
        result["error"] = "Graphify finished without writing a graph."
    else:
        result["ok"] = True
    return result


# ---------------------------------------------------------------------------
# Reading the graph

_CACHE: dict[str, tuple[int, dict]] = {}


def _graph(out: Path) -> dict | None:
    path = graph_file(out)
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _CACHE.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        return None
    _CACHE[str(path)] = (stamp, data)
    return data


def _edges(data: dict) -> list[dict]:
    edges = data.get("links")
    if edges is None:
        edges = data.get("edges")
    return [e for e in edges or [] if isinstance(e, dict)]


def load(out: Path) -> dict | None:
    """A summary of graph.json: {nodes, edges, updatedAt, version}, or None."""
    data = _graph(out)
    if data is None:
        return None
    meta = data.get("graph") if isinstance(data.get("graph"), dict) else {}
    return {
        "nodes": len(data["nodes"]),
        "edges": len(_edges(data)),
        "updatedAt": int(graph_file(out).stat().st_mtime * 1000),
        "version": meta.get("graphify_version"),
    }


def _resolve(out: Path, name: str) -> str:
    """A note name to its page node id, so `Apples` means the page, not its heading.

    Graphify calls a name that matches a page and its title heading ambiguous.
    Anything that is not one clear page goes through unchanged.
    """
    data = _graph(out)
    text = name.strip()
    if data is None or not text:
        return text
    nodes = [n for n in data["nodes"] if isinstance(n, dict)]
    if any(n.get("id") == text for n in nodes):
        return text
    wanted = text.lower()
    stem = wanted[:-3] if wanted.endswith(".md") else wanted
    pages = [
        n for n in nodes
        if n.get("node_kind") == "page" and (
            str(n.get("label", "")).lower() in (wanted, f"{stem}.md")
            or str(n.get("source_file", "")).lower() in (wanted, f"{stem}.md")
        )
    ]
    return str(pages[0]["id"]) if len(pages) == 1 else text


def _free_text(text: str) -> str:
    text = text.strip()
    # A leading dash would read as an option.
    return f" {text}" if text.startswith("-") else text


async def _ask(out: Path, args: list[str], *, env: dict, timeout: float) -> str:
    out = Path(out)
    if not graph_file(out).is_file():
        raise GraphError("The vault graph is not built yet.")
    run = await _run([*args, "--graph", str(graph_file(out))], env=env, out=out, timeout=timeout)
    if run["timedOut"]:
        raise GraphError("Graphify did not answer in time.")
    # 0 is an answer, 3 lists candidates for an ambiguous name, 4 found nothing.
    if run["exit"] in (0, 3, 4):
        return run["stdout"].strip() or _last_lines(run["stderr"])
    raise GraphError(_last_lines(run["stderr"]) or _last_lines(run["stdout"]) or "Graphify could not answer.")


async def query(out: Path, question: str, *, env: dict, timeout: float = 120) -> str:
    return await _ask(out, ["query", _free_text(question)], env=env, timeout=timeout)


async def path(out: Path, a: str, b: str, *, env: dict, timeout: float = 120) -> str:
    return await _ask(out, ["path", _free_text(_resolve(out, a)), _free_text(_resolve(out, b))], env=env, timeout=timeout)


async def explain(out: Path, node: str, *, env: dict, timeout: float = 120) -> str:
    return await _ask(out, ["explain", _free_text(_resolve(out, node))], env=env, timeout=timeout)


def _node_view(node: dict, seed: bool) -> dict:
    return {
        "id": node.get("id"),
        "label": node.get("label"),
        "kind": node.get("node_kind") or node.get("file_type"),
        "file": node.get("source_file"),
        "community": node.get("community_name") or node.get("community"),
        "seed": seed,
    }


def neighbors(out: Path, rel_path: str, limit: int = 30) -> dict:
    """Nodes from one vault file, the nodes they touch, and the edges between them."""
    rel = str(rel_path or "").replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    empty = {"file": rel, "nodes": [], "edges": [], "truncated": False}
    data = _graph(out)
    if data is None or not rel:
        return empty
    nodes = {n.get("id"): n for n in data["nodes"] if isinstance(n, dict) and n.get("id") is not None}
    seeds = [nid for nid, n in nodes.items() if str(n.get("source_file", "")).replace("\\", "/") == rel]
    if not seeds:
        return empty
    seed_set = set(seeds)
    touching = [e for e in _edges(data) if e.get("source") in seed_set or e.get("target") in seed_set]
    chosen: list[Any] = list(seeds[:limit])
    picked = set(chosen)
    truncated = len(seeds) > limit
    for edge in touching:
        for end in (edge.get("source"), edge.get("target")):
            if end in picked or end not in nodes:
                continue
            if len(chosen) >= limit:
                truncated = True
                continue
            chosen.append(end)
            picked.add(end)
    edges = [
        {"source": e.get("source"), "target": e.get("target"), "relation": e.get("relation"), "confidence": e.get("confidence")}
        for e in touching if e.get("source") in picked and e.get("target") in picked
    ]
    return {"file": rel, "nodes": [_node_view(nodes[nid], nid in seed_set) for nid in chosen], "edges": edges, "truncated": truncated}


# ---------------------------------------------------------------------------
# Background worker


class GraphWorker:
    """Keeps the graph current: debounced, one run at a time."""

    def __init__(self, *, vault_getter: Callable[[], Path | None], data_dir: Path,
                 env_getter: Callable[[], dict], extra_env_getter: Callable[[], dict] = lambda: {},
                 publish: Callable[[str, dict], Any] = lambda topic, payload: None) -> None:
        self._vault_getter = vault_getter
        self._data_dir = Path(data_dir)
        self._env_getter = env_getter
        self._extra_env_getter = extra_env_getter
        self._publish = publish
        self._loop: asyncio.AbstractEventLoop | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._first_request: float | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._again = False
        self._running = False
        self._error: str | None = None
        self._started = False

    # -- state

    def _vault(self) -> Path | None:
        try:
            vault = self._vault_getter()
        except Exception:  # noqa: BLE001 - a broken getter means no vault
            return None
        return Path(vault) if vault else None

    def _out(self, vault: Path) -> Path:
        return out_dir(self._data_dir, vault, "links" if self._backend() == NO_BACKEND else "ai")

    def _backend(self) -> str:
        try:
            return str((self._env_getter() or {}).get("GRAPHIFY_BACKEND") or NO_BACKEND)
        except Exception:  # noqa: BLE001
            return NO_BACKEND

    def status(self) -> dict:
        base: dict[str, Any] = {"state": "off", "nodes": 0, "edges": 0, "updatedAt": None, "error": None, "backend": self._backend()}
        if not available():
            base["state"] = "unavailable"
            return base
        vault = self._vault()
        if vault is None:
            return base
        summary = None
        try:
            summary = load(self._out(vault))
        except GraphError as exc:
            base.update(state="error", error=exc.message)
            return base
        if summary:
            base.update(nodes=summary["nodes"], edges=summary["edges"], updatedAt=summary["updatedAt"])
        if self._running:
            base["state"] = "running"
        elif self._timer is not None:
            base["state"] = "waiting"
        elif self._error:
            base.update(state="error", error=self._error)
        else:
            base["state"] = "ready" if summary else "idle"
        return base

    def _changed(self) -> None:
        try:
            self._publish("graph", self.status())
        except Exception:  # noqa: BLE001 - a failed publish must not stop the worker
            pass

    # -- scheduling

    def request(self, reason: str = "change") -> None:
        """Ask for a run after things settle. Safe to call from any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._schedule(reason)
        else:
            loop.call_soon_threadsafe(self._schedule, reason)

    def _schedule(self, reason: str) -> None:
        if not self._started or not available() or self._vault() is None:
            return
        if self._running:
            self._again = True
            return
        assert self._loop is not None
        now = self._loop.time()
        if self._first_request is None:
            self._first_request = now
        delay = max(0.0, min(DEBOUNCE_SECONDS, self._first_request + MAX_WAIT_SECONDS - now))
        was_waiting = self._timer is not None
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self._loop.call_later(delay, self._fire, reason)
        if not was_waiting:
            self._changed()

    def _fire(self, reason: str) -> None:
        self._timer = None
        self._first_request = None
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run_once(reason))
        else:
            self._again = True

    async def _run_once(self, reason: str = "change") -> dict:
        async with self._lock:
            vault = self._vault()
            if vault is None or not available():
                self._changed()
                return {"ok": False, "seconds": 0.0, "nodes": 0, "edges": 0, "error": "No vault." if vault is None else "Graphify is not installed."}
            self._running = True
            self._again = False
            self._changed()
            try:
                env = {**(self._env_getter() or {}), **(self._extra_env_getter() or {})}
                result = await build(vault, self._out(vault), env=env)
            except GraphError as exc:
                result = {"ok": False, "seconds": 0.0, "nodes": 0, "edges": 0, "error": exc.message}
            except Exception as exc:  # noqa: BLE001 - the worker reports, it does not crash
                result = {"ok": False, "seconds": 0.0, "nodes": 0, "edges": 0, "error": f"Graphify failed: {exc}"}
            finally:
                self._running = False
            self._error = None if result["ok"] else (result.get("error") or "Graphify failed.")
            again = self._again
            self._again = False
            self._changed()
        if again and self._started:
            self._schedule("again")
        return result

    async def run_now(self) -> dict:
        """Run now, skipping the wait. Waits for a run already going."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
            self._first_request = None
        if self._task is not None and not self._task.done():
            self._again = False
            with contextlib.suppress(Exception):
                await self._task
        self._task = asyncio.ensure_future(self._run_once("now"))
        result = await self._task
        return {**result, "status": self.status()}

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._started = True
        self._changed()
        self.request("start")

    async def stop(self) -> None:
        self._started = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._first_request = None
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        self._task = None
        self._running = False
        self._again = False
