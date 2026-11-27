"""The vault graph: Graphify's environment, its folders, runs, reading the
graph, and the background worker.

A fake `graphify` script stands in for the real one. It writes graph.json in
the format Graphify 0.9 writes, answers query, path and explain with
Graphify's exit codes, and logs every call next to itself. One smoke test
runs the real tool when ATHENA_LITE_REAL_GRAPHIFY is set.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

from src import graph

FAKE = r'''
import json, os, re, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
mode = (HERE / "mode.txt").read_text().strip() if (HERE / "mode.txt").exists() else "ok"
args = sys.argv[1:]
stdin_empty = sys.stdin is None or sys.stdin.read() == ""
with open(HERE / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "cwd": os.getcwd(), "env": dict(os.environ), "stdin_empty": stdin_empty, "pid": os.getpid()}) + "\n")
cmd = args[0] if args else ""

def node(nid, label, kind, rel, line):
    return {"id": nid, "label": label, "_origin": "ast", "community": 0, "community_name": label,
            "file_type": "document", "node_kind": kind, "norm_label": label.lower(),
            "source_file": rel, "source_location": f"L{line}"}

def edge(a, b, relation, rel, line):
    return {"source": a, "target": b, "relation": relation, "_origin": "ast", "confidence": "EXTRACTED",
            "confidence_score": 1.0, "source_file": rel, "source_location": f"L{line}", "weight": 1.0}

if cmd in ("update", "extract"):
    if mode == "fail":
        print("[graphify extract] scanning", file=sys.stderr)
        print("error: the model server refused the request", file=sys.stderr)
        sys.exit(1)
    if mode == "sleep":
        (HERE / "sleeper.pid").write_text(str(os.getpid()))
        time.sleep(60)
    if mode == "slow":
        time.sleep(0.8)
    vault = Path(args[1])
    out = Path(os.environ["GRAPHIFY_OUT"])
    out.mkdir(parents=True, exist_ok=True)
    config = json.loads((out / ".graphify_build.json").read_text()) if (out / ".graphify_build.json").exists() else {}
    excludes = config.get("excludes", [])
    nodes, links = [], []
    ids = {}
    files = sorted(p for p in vault.rglob("*.md") if not any(p.relative_to(vault).as_posix().startswith(e) for e in excludes))
    for p in files:
        rel = p.relative_to(vault).as_posix()
        ids[p.stem.lower()] = rel[:-3].lower().replace("/", "_")
    for p in files:
        rel = p.relative_to(vault).as_posix()
        nid = ids[p.stem.lower()]
        nodes.append(node(nid, p.name, "page", rel, 1))
        text = p.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), 1):
            if line.startswith("# "):
                hid = nid + "_" + line[2:].strip().lower()
                nodes.append(node(hid, line[2:].strip(), "heading", rel, n))
                links.append(edge(nid, hid, "contains", rel, n))
            for target in re.findall(r"\[\[([^\]|#]+)", line):
                key = target.split("/")[-1].lower()
                if key in ids:
                    links.append(edge(nid, ids[key], "references", rel, n))
    data = {"directed": False, "multigraph": False, "graph": {"schema_version": 1, "graphify_version": "0.9.121"},
            "nodes": nodes, "links": links, "hyperedges": []}
    (out / "graph.json").write_text(json.dumps(data), encoding="utf-8")
    (out / "manifest.json").write_text("{}", encoding="utf-8")
    print(f"[graphify watch] Rebuilt: {len(nodes)} nodes, {len(links)} edges, 1 communities")
    sys.exit(0)

if cmd in ("query", "path", "explain"):
    if mode == "loud":
        print("x" * 1_000_000)
        sys.exit(0)
    if mode == "broken":
        print("error: graph file is not valid JSON", file=sys.stderr)
        sys.exit(1)
    words = " ".join(a for a in args[1:] if not a.startswith("--") and not a.endswith(".json"))
    if "Zebra" in words:
        print("No node matching 'Zebra' found.")
        sys.exit(4)
    if cmd == "explain" and words.strip() == "Ambiguous":
        print("Ambiguous: 'Ambiguous' matches 2 nodes.")
        sys.exit(3)
    print(f"{cmd.upper()} answer for: {words}")
    sys.exit(0)

print("unknown command", file=sys.stderr)
sys.exit(2)
'''


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tool = tmp_path / "tool"
    tool.mkdir()
    script = tool / "graphify_fake.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setattr(graph, "COMMAND", [sys.executable, "-I", str(script)])
    graph._CACHE.clear()

    class Fake:
        folder = tool

        def mode(self, value: str) -> None:
            (tool / "mode.txt").write_text(value)

        def calls(self) -> list[dict]:
            log = tool / "calls.jsonl"
            if not log.exists():
                return []
            return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]

        def builds(self) -> list[dict]:
            return [c for c in self.calls() if c["args"][0] in ("update", "extract")]

    return Fake()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "Vault"
    (root / ".obsidian").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / ".trash").mkdir()
    (root / "Apples.md").write_text("# Apples\n\nApples go with [[Pears]] and [[sub/Plums|plums]].\n", encoding="utf-8")
    (root / "Pears.md").write_text("---\ntags: [fruit]\n---\n# Pears\n\nSee [[Apples]].\n", encoding="utf-8")
    (root / "sub" / "Plums.md").write_text("# Plums\n\nBack to [[Apples]].\n", encoding="utf-8")
    (root / ".trash" / "Gone.md").write_text("# Gone\n", encoding="utf-8")
    return root


def snapshot(folder: Path) -> dict[str, float]:
    return {str(p.relative_to(folder)): p.stat().st_mtime_ns for p in folder.rglob("*")}


# ---------------------------------------------------------------------------
# Environment

ALLOWED_BASE = {
    "PATH", "HOME", "LANG", "TMPDIR", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE", "PYTHONHASHSEED",
    "GRAPHIFY_QUERY_LOG_DISABLE", "GRAPHIFY_NO_TIPS", "GRAPHIFY_VIZ_NODE_LIMIT", "GRAPHIFY_BACKEND",
    "SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR", "USERPROFILE", "TEMP", "TMP",
}


@pytest.fixture
def stray_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "OPENAI_API_KEY": "stray-openai-key", "ANTHROPIC_API_KEY": "stray-anthropic-key",
        "GEMINI_API_KEY": "stray-gemini-key", "OLLAMA_BASE_URL": "http://stray.example:11434",
        "GRAPHIFY_BACKEND": "kimi", "MOONSHOT_API_KEY": "stray-kimi", "AWS_PROFILE": "stray",
        "GRAPHIFY_QUERY_LOG_ENABLE": "1", "SECRET_TOKEN": "stray-token",
    }.items():
        monkeypatch.setenv(key, value)


def assert_clean(env: dict[str, str]) -> None:
    assert env["GRAPHIFY_QUERY_LOG_DISABLE"] == "1"
    assert "GRAPHIFY_QUERY_LOG_ENABLE" not in env
    assert "stray" not in json.dumps(env)
    assert "SECRET_TOKEN" not in env and "AWS_PROFILE" not in env and "MOONSHOT_API_KEY" not in env


def test_no_model_gives_the_no_llm_mode(stray_keys) -> None:
    for model, key in [(None, None), ({}, "k"), ({"provider": "mystery", "model": "m", "baseUrl": "http://x.example"}, "k")]:
        env = graph.backend_env(model, key)
        assert env["GRAPHIFY_BACKEND"] == "none"
        assert set(env) <= ALLOWED_BASE
        assert_clean(env)
        assert "OPENAI_API_KEY" not in env and "ANTHROPIC_API_KEY" not in env


def test_ollama_env(stray_keys) -> None:
    env = graph.backend_env({"provider": "ollama", "baseUrl": "http://127.0.0.1:11434", "model": "qwen3:8b"}, None)
    assert env["GRAPHIFY_BACKEND"] == "ollama"
    assert env["OLLAMA_BASE_URL"] == "http://127.0.0.1:11434/v1"
    assert env["OLLAMA_MODEL"] == "qwen3:8b"
    assert env["OLLAMA_API_KEY"]  # Graphify needs one for an Ollama on another computer
    assert "OPENAI_API_KEY" not in env
    assert_clean(env)
    lan = graph.backend_env({"provider": "ollama", "baseUrl": "http://box.example:11434/v1/", "model": "m"}, "secret-one")
    assert lan["OLLAMA_BASE_URL"] == "http://box.example:11434/v1"
    assert lan["OLLAMA_API_KEY"] == "secret-one"
    assert graph.backend_env({"provider": "ollama", "baseUrl": "http://127.0.0.1:11434", "model": ""}, None)["GRAPHIFY_BACKEND"] == "none"


def test_openai_compatible_servers_use_the_openai_backend_with_a_base_url(stray_keys) -> None:
    lm = graph.backend_env({"provider": "lmstudio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "qwen3-8b"}, None)
    assert lm["GRAPHIFY_BACKEND"] == "openai"
    assert lm["OPENAI_BASE_URL"] == "http://127.0.0.1:1234/v1"
    assert lm["OPENAI_MODEL"] == lm["GRAPHIFY_OPENAI_MODEL"] == "qwen3-8b"
    assert lm["OPENAI_API_KEY"] == "not-needed"
    assert_clean(lm)
    box = graph.backend_env({"provider": "openai-compatible", "baseUrl": "http://box.example:8080", "model": "llama"}, "lan-key")
    assert box["OPENAI_BASE_URL"] == "http://box.example:8080/v1"
    assert box["OPENAI_API_KEY"] == "lan-key"
    assert graph.backend_env({"provider": "openai-compatible", "baseUrl": "", "model": "m"}, None)["GRAPHIFY_BACKEND"] == "none"


def test_cloud_backends(stray_keys) -> None:
    openai = graph.backend_env({"provider": "openai", "baseUrl": "https://api.openai.com/v1", "model": "gpt-4.1-mini"}, "user-openai")
    assert (openai["GRAPHIFY_BACKEND"], openai["OPENAI_API_KEY"], openai["OPENAI_MODEL"]) == ("openai", "user-openai", "gpt-4.1-mini")
    assert openai["OPENAI_BASE_URL"] == "https://api.openai.com/v1"
    claude = graph.backend_env({"provider": "anthropic", "baseUrl": "https://api.anthropic.com/v1", "model": "claude-sonnet-4-6"}, "user-ant")
    assert claude["GRAPHIFY_BACKEND"] == "claude"
    assert claude["ANTHROPIC_BASE_URL"] == "https://api.anthropic.com"
    assert (claude["ANTHROPIC_API_KEY"], claude["ANTHROPIC_MODEL"]) == ("user-ant", "claude-sonnet-4-6")
    assert "OPENAI_API_KEY" not in claude
    gemini = graph.backend_env({"provider": "gemini", "baseUrl": "https://generativelanguage.googleapis.com", "model": "gemini-3-flash"}, "user-gem")
    assert gemini["GRAPHIFY_BACKEND"] == "gemini"
    assert gemini["GEMINI_BASE_URL"] == "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert (gemini["GEMINI_API_KEY"], gemini["GRAPHIFY_GEMINI_MODEL"]) == ("user-gem", "gemini-3-flash")
    for env in (openai, claude, gemini):
        assert_clean(env)
    for provider in ("openai", "anthropic", "gemini"):
        assert graph.backend_env({"provider": provider, "model": "m"}, None)["GRAPHIFY_BACKEND"] == "none"


# ---------------------------------------------------------------------------
# Folders


def test_out_dir_is_outside_the_vault_and_stable(tmp_path: Path, vault: Path) -> None:
    data = tmp_path / "data"
    out = graph.out_dir(data, vault)
    assert out.parent == data / "graph"
    assert len(out.name) == 12
    assert vault.resolve() not in out.resolve().parents
    assert graph.out_dir(data, vault) == out
    other = tmp_path / "Other"
    other.mkdir()
    assert graph.out_dir(data, other) != out
    with pytest.raises(graph.GraphError):
        graph.out_dir(vault / "Apps" / "data", vault)


def test_unavailable_when_the_tool_is_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, vault: Path) -> None:
    monkeypatch.setattr(graph, "COMMAND", [str(tmp_path / "missing" / "graphify")])
    assert graph.available() is False
    result = asyncio.run(graph.build(vault, tmp_path / "out", env=graph.backend_env(None, None)))
    assert result["ok"] is False and "not installed" in result["error"]
    worker = graph.GraphWorker(vault_getter=lambda: vault, data_dir=tmp_path / "data", env_getter=lambda: graph.backend_env(None, None))
    assert worker.status()["state"] == "unavailable"


def test_the_installed_package_is_found() -> None:
    pytest.importorskip("graphify")
    assert graph.available() is True


# ---------------------------------------------------------------------------
# Building


def test_build_without_a_model_runs_update_outside_the_vault(fake, tmp_path: Path, vault: Path, stray_keys) -> None:
    before = snapshot(vault)
    out = graph.out_dir(tmp_path / "data", vault)
    result = asyncio.run(graph.build(vault, out, env=graph.backend_env(None, None)))
    assert result["ok"] is True, result
    assert (result["nodes"], result["edges"]) == (6, 7)
    assert result["error"] is None and result["seconds"] >= 0
    assert snapshot(vault) == before
    assert graph.graph_file(out).is_file()

    (call,) = fake.calls()
    assert call["args"] == ["update", str(vault.resolve())]
    assert Path(call["cwd"]).resolve() == out.resolve()
    assert call["stdin_empty"] is True
    env = call["env"]
    assert env["GRAPHIFY_BACKEND"] == "none"
    assert env["GRAPHIFY_OUT"] == str(out.resolve() / "graphify-out")
    assert Path(env["HOME"]).resolve() == (out / "home").resolve()
    assert Path(env["TMPDIR"]).resolve() == (out / "tmp").resolve()
    assert env["GRAPHIFY_QUERY_LOG_DISABLE"] == "1"
    assert "stray" not in json.dumps(env)
    config = json.loads((out / "graphify-out" / ".graphify_build.json").read_text())
    assert config["excludes"] == [".trash/"]


def test_build_with_a_model_runs_extract(fake, tmp_path: Path, vault: Path) -> None:
    out = tmp_path / "out"
    env = graph.backend_env({"provider": "ollama", "baseUrl": "http://127.0.0.1:11434", "model": "qwen3:8b"}, None)
    env["HTTPS_PROXY"] = "http://127.0.0.1:9999"
    assert asyncio.run(graph.build(vault, out, env=env))["ok"]
    assert asyncio.run(graph.build(vault, out, env=env, update=False))["ok"]
    first, second = fake.builds()
    assert first["args"] == ["extract", str(vault.resolve()), "--out", str(out.resolve()), "--backend", "ollama",
                             "--exclude", ".trash/", "--max-concurrency", "1"]
    assert second["args"][-1] == "--force"
    assert first["env"]["OLLAMA_MODEL"] == "qwen3:8b"
    assert first["env"]["HTTPS_PROXY"] == "http://127.0.0.1:9999"
    cloud = graph.backend_env({"provider": "anthropic", "model": "claude-sonnet-4-6"}, "user-ant")
    assert asyncio.run(graph.build(vault, out, env=cloud))["ok"]
    assert "--max-concurrency" not in fake.builds()[-1]["args"]


def test_build_failure_reports_the_error(fake, tmp_path: Path, vault: Path) -> None:
    fake.mode("fail")
    result = asyncio.run(graph.build(vault, tmp_path / "out", env=graph.backend_env(None, None)))
    assert result["ok"] is False
    assert "refused the request" in result["error"]


def test_build_timeout_kills_the_process(fake, tmp_path: Path, vault: Path) -> None:
    fake.mode("sleep")
    started = time.monotonic()
    result = asyncio.run(graph.build(vault, tmp_path / "out", env=graph.backend_env(None, None), timeout=1.5))
    assert time.monotonic() - started < 20
    assert result["ok"] is False and "did not finish" in result["error"]
    pid = int((fake.folder / "sleeper.pid").read_text())
    if os.name != "nt":
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_build_refuses_an_output_folder_in_the_vault(fake, vault: Path) -> None:
    result = asyncio.run(graph.build(vault, vault / "graph", env=graph.backend_env(None, None)))
    assert result["ok"] is False and "inside the vault" in result["error"]
    assert fake.calls() == []
    assert not (vault / "graph").exists()


# ---------------------------------------------------------------------------
# Reading


def test_load_and_neighbors(fake, tmp_path: Path, vault: Path) -> None:
    out = tmp_path / "out"
    assert graph.load(out) is None
    assert graph.neighbors(out, "Apples.md")["nodes"] == []
    asyncio.run(graph.build(vault, out, env=graph.backend_env(None, None)))
    summary = graph.load(out)
    assert summary["nodes"] == 6 and summary["edges"] == 7
    assert summary["version"] == "0.9.121"
    assert summary["updatedAt"] > 0

    near = graph.neighbors(out, "./Apples.md")
    assert near["file"] == "Apples.md"
    ids = [n["id"] for n in near["nodes"]]
    assert ids[:2] == ["apples", "apples_apples"]
    assert {"pears", "sub_plums"} <= set(ids)
    assert all(n["seed"] == (n["file"] == "Apples.md") for n in near["nodes"])
    assert {"source": "apples", "target": "pears", "relation": "references", "confidence": "EXTRACTED"} in near["edges"]
    small = graph.neighbors(out, "Apples.md", limit=3)
    assert len(small["nodes"]) == 3 and small["truncated"] is True
    assert all(e["source"] in {n["id"] for n in small["nodes"]} for e in small["edges"])
    assert graph.neighbors(out, "sub\\Plums.md")["nodes"][0]["id"] == "sub_plums"
    assert graph.neighbors(out, "Nope.md")["nodes"] == []
    assert graph.neighbors(out, ".trash/Gone.md")["nodes"] == []


def test_query_path_and_explain(fake, tmp_path: Path, vault: Path) -> None:
    out = tmp_path / "out"
    env = graph.backend_env(None, None)
    with pytest.raises(graph.GraphError):
        asyncio.run(graph.query(out, "apples", env=env))
    asyncio.run(graph.build(vault, out, env=env))

    answer = asyncio.run(graph.query(out, "how do apples relate to plums", env=env))
    assert answer == "QUERY answer for: how do apples relate to plums"
    assert "PATH answer" in asyncio.run(graph.path(out, "Apples", "Plums.md", env=env))
    assert "EXPLAIN answer" in asyncio.run(graph.explain(out, "Pears", env=env))
    assert asyncio.run(graph.explain(out, "Zebra", env=env)) == "No node matching 'Zebra' found."
    assert asyncio.run(graph.explain(out, "Ambiguous", env=env)).startswith("Ambiguous")

    calls = [c for c in fake.calls() if c["args"][0] in ("query", "path", "explain")]
    graph_arg = str(graph.graph_file(out.resolve()))
    assert calls[0]["args"] == ["query", "how do apples relate to plums", "--graph", graph_arg]
    # A note name means its page, not its title heading.
    assert calls[1]["args"] == ["path", "apples", "sub_plums", "--graph", graph_arg]
    assert calls[2]["args"] == ["explain", "pears", "--graph", graph_arg]
    assert all(c["env"]["GRAPHIFY_QUERY_LOG_DISABLE"] == "1" for c in calls)

    asyncio.run(graph.query(out, "--help", env=env))
    assert fake.calls()[-1]["args"][1] == " --help"

    fake.mode("broken")
    with pytest.raises(graph.GraphError, match="not valid JSON"):
        asyncio.run(graph.query(out, "apples", env=env))


def test_output_is_capped(fake, tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    env = graph.backend_env(None, None)
    asyncio.run(graph.build(vault, out, env=env))
    fake.mode("loud")
    monkeypatch.setattr(graph, "OUTPUT_LIMIT", 5000)
    assert len(asyncio.run(graph.query(out, "apples", env=env))) <= 5000


# ---------------------------------------------------------------------------
# Worker


def make_worker(tmp_path: Path, vault: Path | None, events: list, **kwargs) -> graph.GraphWorker:
    return graph.GraphWorker(
        vault_getter=lambda: vault, data_dir=tmp_path / "data",
        env_getter=lambda: graph.backend_env(None, None),
        publish=lambda topic, payload: events.append((topic, dict(payload))), **kwargs,
    )


async def wait_for(check, seconds: float = 15.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


def test_worker_debounces_requests(fake, tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph, "DEBOUNCE_SECONDS", 0.3)
    events: list = []
    worker = make_worker(tmp_path, vault, events, extra_env_getter=lambda: {"HTTPS_PROXY": "http://127.0.0.1:9999"})

    async def go() -> dict:
        assert worker.status()["state"] == "idle"
        await worker.start()
        for _ in range(5):
            worker.request("change")
            await asyncio.sleep(0.03)
        assert worker.status()["state"] == "waiting"
        await wait_for(lambda: worker.status()["state"] == "ready")
        await asyncio.sleep(0.5)
        status = worker.status()
        await worker.stop()
        return status

    status = asyncio.run(go())
    assert len(fake.builds()) == 1
    assert fake.builds()[0]["env"]["HTTPS_PROXY"] == "http://127.0.0.1:9999"
    assert status["nodes"] == 6 and status["edges"] == 7 and status["backend"] == "none"
    states = [payload["state"] for topic, payload in events if topic == "graph"]
    assert {"waiting", "running", "ready"} <= set(states)
    assert all(topic == "graph" for topic, _ in events)


def test_worker_runs_one_at_a_time_and_once_more_after(fake, tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph, "DEBOUNCE_SECONDS", 0.05)
    fake.mode("slow")
    worker = make_worker(tmp_path, vault, [])

    async def go() -> None:
        await worker.start()
        await wait_for(lambda: worker.status()["state"] == "running")
        worker.request("change")
        worker.request("change")
        worker.request("change")
        await wait_for(lambda: len(fake.builds()) == 2 and worker.status()["state"] == "ready")
        await asyncio.sleep(0.4)
        await worker.stop()

    asyncio.run(go())
    assert len(fake.builds()) == 2


def test_worker_run_now_and_errors(fake, tmp_path: Path, vault: Path) -> None:
    worker = make_worker(tmp_path, vault, [])

    async def go() -> tuple[dict, dict]:
        await worker.start()
        good = await worker.run_now()
        fake.mode("fail")
        bad = await worker.run_now()
        await worker.stop()
        return good, bad

    good, bad = asyncio.run(go())
    assert good["ok"] is True and good["status"]["state"] == "ready"
    assert bad["ok"] is False
    assert bad["status"]["state"] == "error" and "refused" in bad["status"]["error"]
    assert bad["status"]["nodes"] == 6  # the last good graph is still there


def test_worker_is_off_without_a_vault(fake, tmp_path: Path) -> None:
    worker = make_worker(tmp_path, None, [])

    async def go() -> dict:
        await worker.start()
        worker.request("change")
        await asyncio.sleep(0.1)
        status = worker.status()
        await worker.stop()
        return status

    assert asyncio.run(go())["state"] == "off"
    assert fake.calls() == []


def test_worker_stop_kills_a_running_build(fake, tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph, "DEBOUNCE_SECONDS", 0.01)
    fake.mode("sleep")
    worker = make_worker(tmp_path, vault, [])

    async def go() -> None:
        await worker.start()
        await wait_for(lambda: (fake.folder / "sleeper.pid").exists())
        await worker.stop()

    started = time.monotonic()
    asyncio.run(go())
    assert time.monotonic() - started < 20
    if os.name != "nt":
        pid = int((fake.folder / "sleeper.pid").read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


# ---------------------------------------------------------------------------
# The real tool


@pytest.mark.skipif(not os.environ.get("ATHENA_LITE_REAL_GRAPHIFY"), reason="set ATHENA_LITE_REAL_GRAPHIFY=1 to run the real Graphify")
def test_real_graphify_without_a_model(tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(graph, "COMMAND", None)
    graph._CACHE.clear()
    assert graph.available()
    before = snapshot(vault)
    out = graph.out_dir(tmp_path / "data", vault)
    env = graph.backend_env(None, None)
    result = asyncio.run(graph.build(vault, out, env=env, timeout=300))
    assert result["ok"] is True, result
    assert result["nodes"] >= 6 and result["edges"] >= 3
    assert snapshot(vault) == before
    assert not (out / "graphify-out" / "graph.html").exists()
    assert not list((out / "home").rglob("*graphify-queries.log"))

    near = graph.neighbors(out, "Apples.md")
    assert {"pears", "sub_plums"} <= {n["id"] for n in near["nodes"]}
    assert graph.neighbors(out, ".trash/Gone.md")["nodes"] == []
    assert "Pears" in asyncio.run(graph.path(out, "Apples", "Pears", env=env))
    assert "Apples" in asyncio.run(graph.explain(out, "Apples", env=env))
    assert "nodes found" in asyncio.run(graph.query(out, "how do apples relate to plums", env=env))
    assert "Zebra" in asyncio.run(graph.explain(out, "Zebra", env=env))
    again = asyncio.run(graph.build(vault, out, env=env, timeout=300))
    assert again["ok"] is True and again["nodes"] == result["nodes"]
