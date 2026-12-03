"""End to end: the `.mcpb`'s real Node relay as an MCP stdio server, driven by
the stage 7 client (src/mcp.py), against Project Athena running on a free port.
Also the relay when Project Athena is not running, when another program holds the
port, with an old key, and with the connector off."""

from __future__ import annotations

import http.server
import json
import queue
import shutil
import socket
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import pytest

from core import config
from core.database import Agent, ClaudeProposal, SessionLocal
from src import claudeext, claudeserver, mcp

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")

PINNED = list(claudeserver.TOOL_NAMES)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(env, monkeypatch):
    """Project Athena on a free port, as `python app.py --port N` runs it."""
    import uvicorn

    import app as app_module

    port = free_port()
    monkeypatch.setenv("ATHENA_LITE_PORT", str(port))
    config.reload()
    instance = uvicorn.Server(uvicorn.Config(app_module.create_app(), host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not instance.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert instance.started
    yield port
    instance.should_exit = True
    thread.join(10)


def unpack(tmp_path: Path) -> tuple[Path, dict]:
    """Build the extension as Settings does and unzip it, as Claude Desktop does."""
    bundle = claudeext.build()
    out = tmp_path / "unpacked"
    with zipfile.ZipFile(bundle) as zf:
        zf.extractall(out)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    return out, manifest


def relay(folder: Path, manifest: dict, **env: str) -> mcp.Client:
    """Start the relay the way the manifest says: node with ${__dirname} filled in, and its env."""
    cfg = manifest["server"]["mcp_config"]
    argv = [cfg["command"], *[a.replace("${__dirname}", str(folder)) for a in cfg["args"]]]
    variables = {**mcp.base_env(), **cfg["env"], **env}
    return mcp.Client(mcp.StdioTransport(argv, env=variables, cwd=str(folder))).open(timeout=20)


def tool(session: mcp.Client, name: str, args: dict | None = None) -> tuple[object, bool]:
    text, error = mcp.result_text(session.call_tool(name, args or {}, timeout=20))
    try:
        return json.loads(text), error
    except ValueError:
        return text, error


def test_claude_desktop_through_the_relay(server, tmp_path) -> None:
    from core.database import set_pref

    db = SessionLocal()
    set_pref(db, "vaultPath", str(_vault(tmp_path)))
    claudeserver.set_on(db, True)
    # Changes waiting under Needs you; running is tested in test_claude_runs.py.
    claudeserver.set_runs(db, False)
    db.close()
    folder, manifest = unpack(tmp_path)
    assert manifest["server"]["mcp_config"]["env"]["ATHENA_LITE_URL"] == f"http://127.0.0.1:{server}/mcp"
    session = relay(folder, manifest)
    try:
        assert session.server["name"] == "project-athena" and "Needs you" in session.instructions
        tools = session.list_tools()
        assert [t["name"] for t in tools] == PINNED
        assert tools[2]["inputSchema"]["properties"]["abilities"]["properties"]["web"]["type"] == "boolean"
        made, error = tool(session, "create_agent", {"name": "Relay agent", "instructions": "Say hello."})
        assert not error and made["agent"]["status"] == claudeserver.STATUS_NEW
        agent_id = made["agent"]["id"]
        flow, error = tool(session, "create_workflow", {"name": "Relay flow", "graph": {"nodes": [{"id": "a", "kind": "agent", "agentId": agent_id}], "edges": []}})
        assert not error
        sched, error = tool(session, "create_schedule", {"target": {"kind": "workflow", "id": flow["workflow"]["id"]}, "cron": "0 9 * * 1", "task": "Weekly"})
        assert not error and sched["schedule"]["when"] == "Mondays at 09:00"
        page = '<main class="app"><h1>Hi</h1></main><script>athena.onData(function () { document.title = "x"; });</script>'
        app, error = tool(session, "create_app", {"name": "Relay app", "page": page})
        assert not error and app["app"]["id"].startswith("proposed:")
        listed, _ = tool(session, "list_agents")
        assert [a["name"] for a in listed["agents"]] == ["Relay agent"]
        bad, error = tool(session, "read_agent", {"id": "nope"})
        assert error and "no agent" in bad
        # A big message goes through whole (an app page).
        big = page.replace("<h1>Hi</h1>", "<p>" + ("words " * 40_000) + "</p>")
        edited, error = tool(session, "edit_app", {"id": app["app"]["id"], "page": big})
        assert not error
    finally:
        session.close()
    db = SessionLocal()
    try:
        waiting = db.query(ClaudeProposal).filter_by(status="pending").all()
        assert sorted(p.kind for p in waiting) == ["agent", "app", "schedule", "workflow"]
        assert db.get(Agent, agent_id).enabled is False
    finally:
        db.close()


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "Vault"
    (vault / ".obsidian").mkdir(parents=True)
    return vault


def test_the_relay_says_when_athena_lite_is_not_running(env, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ATHENA_LITE_PORT", str(free_port()))
    config.reload()
    folder, manifest = unpack(tmp_path)
    session = relay(folder, manifest)
    try:
        assert "not running" in session.instructions
        # The tools come from the manifest, so Claude Desktop still lists them.
        assert [t["name"] for t in session.list_tools()] == PINNED
        text, error = tool(session, "list_agents")
        assert error and "Project Athena is not running on this computer" in text
    finally:
        session.close()


def test_the_relay_says_when_another_program_has_the_port(env, tmp_path, monkeypatch) -> None:
    class Other(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = b'{"hello": "world"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("ATHENA_LITE_PORT", str(other.server_address[1]))
        config.reload()
        folder, manifest = unpack(tmp_path)
        session = relay(folder, manifest)
        try:
            text, error = tool(session, "list_apps")
            assert error and "Another program answers on port" in text
        finally:
            session.close()
    finally:
        other.shutdown()
        other.server_close()


def test_the_relay_passes_on_an_old_key_and_the_off_switch(server, tmp_path) -> None:
    db = SessionLocal()
    claudeserver.set_on(db, True)
    folder, manifest = unpack(tmp_path)
    claudeserver.reset_key()
    session = relay(folder, manifest)
    try:
        text, error = tool(session, "list_agents")
        assert error and text == claudeserver.KEY_MESSAGE
    finally:
        session.close()
    folder, manifest = unpack(tmp_path / "again")
    claudeserver.set_on(db, False)
    db.close()
    session = relay(folder, manifest)
    try:
        text, error = tool(session, "list_agents")
        assert error and text == claudeserver.OFF_MESSAGE
    finally:
        session.close()


def test_the_relay_refuses_an_address_off_this_computer(env, tmp_path) -> None:
    folder, manifest = unpack(tmp_path)
    session = relay(folder, manifest, ATHENA_LITE_URL="http://relay-target.example/mcp")
    try:
        text, error = tool(session, "list_agents")
        assert error and "other than this computer" in text
    finally:
        session.close()


def test_the_relay_tells_claude_when_the_tools_are_back(env, tmp_path, monkeypatch) -> None:
    """Tools listed while Project Athena was closed have no schemas; once it answers, Claude Desktop is told to list them again."""
    import uvicorn

    import app as app_module

    port = free_port()
    monkeypatch.setenv("ATHENA_LITE_PORT", str(port))
    config.reload()
    db = SessionLocal()
    claudeserver.set_on(db, True)
    db.close()
    folder, manifest = unpack(tmp_path)
    cfg = manifest["server"]["mcp_config"]
    process = subprocess.Popen(["node", str(folder / "server" / "relay.js")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={**mcp.base_env(), **cfg["env"]})
    instance = None
    runner = None
    try:
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: [lines.put(line) for line in iter(process.stdout.readline, b"")], daemon=True).start()

        def send(message: dict) -> None:
            process.stdin.write((json.dumps(message) + "\n").encode())
            process.stdin.flush()

        def read() -> dict:
            return json.loads(lines.get(timeout=20))

        send({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        first = read()
        assert [t["name"] for t in first["result"]["tools"]] == PINNED
        instance = uvicorn.Server(uvicorn.Config(app_module.create_app(), host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
        runner = threading.Thread(target=instance.run, daemon=True)
        runner.start()
        deadline = time.monotonic() + 15
        while not instance.started and time.monotonic() < deadline:
            time.sleep(0.05)
        send({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}})
        answers = [read(), read()]
        assert answers[0] == {"jsonrpc": "2.0", "id": 2, "result": {}}
        assert answers[1] == {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    finally:
        process.stdin.close()
        process.wait(10)
        if instance is not None:
            instance.should_exit = True
        if runner is not None:
            runner.join(10)
