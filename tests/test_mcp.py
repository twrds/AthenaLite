"""The MCP client (src/mcp.py) against stand-in servers: stdio programs and
streamable HTTP links, with JSON and event-stream answers."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import pytest

from core import netlog
from core.egress import Guard, NetworkPolicy
from core.exceptions import EgressDenied
from src import mcp
from tests import fake_mcp_server

SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


def stdio_client(tmp_path: Path, **env: str) -> mcp.Client:
    return mcp.Client(mcp.StdioTransport([sys.executable, SERVER], env={**mcp.base_env(), **env}, cwd=str(tmp_path))).open()


def script(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "server.py"
    path.write_text(body, encoding="utf-8")
    return [sys.executable, str(path)]


# Stdio.


def test_stdio_initializes_lists_every_page_and_calls(tmp_path: Path) -> None:
    client = stdio_client(tmp_path, API_KEY="test-key-123")
    try:
        assert client.server == {"name": "fake-mcp", "version": "1.0"}
        assert client.instructions == "A stand-in server for tests."
        tools = client.list_tools()
        assert [t["name"] for t in tools] == ["echo", "add_note", "check_env", "fetch_url", "fail", "sleep"]
        echo = tools[0]
        assert echo["readOnly"] is True and echo["title"] == "Echo" and echo["inputSchema"]["required"] == ["text"]
        assert tools[1]["readOnly"] is False
        assert mcp.result_text(client.call_tool("echo", {"text": "hello"})) == ("echo: hello", False)
        env = json.loads(mcp.result_text(client.call_tool("check_env", {}))[0])
        assert env["API_KEY"] is True and env["API_KEY_LENGTH"] == len("test-key-123")
        assert mcp.result_text(client.call_tool("fail", {})) == ("Something went wrong on purpose.", True)
        with pytest.raises(mcp.RpcError, match="Unknown tool"):
            client.call_tool("nope", {})
        assert client.alive
    finally:
        client.close()
    assert not client.alive


def test_answers_out_of_order_are_matched_by_id(tmp_path: Path) -> None:
    import threading

    client = stdio_client(tmp_path)
    try:
        out: dict[str, str] = {}

        def slow() -> None:
            out["slow"] = mcp.result_text(client.call_tool("sleep", {"seconds": 0.6}))[0]

        thread = threading.Thread(target=slow)
        thread.start()
        time.sleep(0.1)
        # The stand-in answers in order, so the quick call waits behind the slow one; both get their own answer.
        out["quick"] = mcp.result_text(client.call_tool("echo", {"text": "quick"}))[0]
        thread.join(5)
        assert out == {"slow": "Done waiting.", "quick": "echo: quick"}
    finally:
        client.close()


def test_a_program_that_is_not_there_says_so(tmp_path: Path) -> None:
    with pytest.raises(mcp.McpError, match="was not found"):
        mcp.Client(mcp.StdioTransport(["athena-lite-no-such-program-x"], env=mcp.base_env())).open()


def test_a_server_that_dies_says_what_it_wrote(tmp_path: Path) -> None:
    argv = script(tmp_path, "import sys\nsys.stderr.write('missing a token\\n')\nsys.exit(3)\n")
    with pytest.raises(mcp.McpError, match="missing a token"):
        mcp.Client(mcp.StdioTransport(argv, env=mcp.base_env())).open(timeout=10)


def test_a_banner_on_stdout_is_skipped_and_pings_are_answered(tmp_path: Path) -> None:
    body = """
import json, sys
print("Starting the server, hello")
sys.stdout.flush()
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": "srv", "method": "ping"}))
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}}}))
    elif m.get("id") == "srv":
        sys.stderr.write("pong " + json.dumps(m) + "\\n")
    elif m.get("method") == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "x"}, {"bad": 1}, {"name": "x"}]}}))
    sys.stdout.flush()
"""
    client = mcp.Client(mcp.StdioTransport(script(tmp_path, body), env=mcp.base_env())).open(timeout=10)
    try:
        tools = client.list_tools()
        assert [t["name"] for t in tools] == ["x"]
        assert tools[0]["inputSchema"] == {"type": "object", "properties": {}}
        assert mcp.wait_until(lambda: "pong" in client.transport.last_words(), 5)
        assert '"result": {}' in client.transport.last_words()
    finally:
        client.close()


def test_a_server_that_never_answers_times_out(tmp_path: Path) -> None:
    argv = script(tmp_path, "import sys, time\nfor line in sys.stdin:\n    time.sleep(30)\n")
    started = time.monotonic()
    with pytest.raises(mcp.McpError, match="did not answer in 1 seconds"):
        mcp.Client(mcp.StdioTransport(argv, env=mcp.base_env())).open(timeout=1)
    assert time.monotonic() - started < 8


def test_a_huge_message_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp, "MAX_MESSAGE", 1000)
    body = """
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" in m:
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"pad": "x" * 5000}}))
        sys.stdout.flush()
"""
    with pytest.raises(mcp.McpError, match="too big"):
        mcp.Client(mcp.StdioTransport(script(tmp_path, body), env=mcp.base_env())).open(timeout=5)


def test_the_environment_has_no_keys_from_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-pass")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "should-not-pass")
    env = mcp.base_env()
    assert "PATH" in env and "OPENAI_API_KEY" not in env and "AWS_SECRET_ACCESS_KEY" not in env


def test_results_become_text() -> None:
    result = {"content": [{"type": "text", "text": "one"}, {"type": "image", "mimeType": "image/png", "data": "..."},
                          {"type": "resource", "resource": {"uri": "file:///a.txt", "text": "inside"}},
                          {"type": "resource_link", "uri": "https://x.example/a", "name": "a"}]}
    text, error = mcp.result_text(result)
    assert text == "one\n\n[an image, image/png]\n\ninside\n\n[link: a https://x.example/a]" and error is False
    assert mcp.result_text({"content": [], "structuredContent": {"n": 1}}) == ('{"n": 1}', False)
    assert mcp.result_text({"content": [{"type": "text", "text": "x" * 50}]}, limit=10)[0].startswith("xxxxxxxxxx\n[cut at 10")
    assert mcp.result_text({}) == ("(no output)", False)


# Streamable HTTP.


@pytest.fixture
def link():
    server, state = fake_mcp_server.start_http(0)
    yield f"http://127.0.0.1:{server.server_address[1]}/mcp", state
    server.shutdown()


def test_http_keeps_the_session_and_reads_event_streams(env, link) -> None:
    url, state = link
    client = mcp.Client(mcp.HttpTransport(url)).open()
    try:
        assert [t["name"] for t in client.list_tools()][:2] == ["echo", "add_note"]
        assert mcp.result_text(client.call_tool("echo", {"text": "over http"})) == ("echo: over http", False)
        sid = client.transport.session_id
        assert sid and state.sessions == {sid}
        later = [h for h in state.heard if h["method"] not in ("initialize", None)]
        assert all(h["session"] == sid and h["protocol"] == "2025-06-18" for h in later)
        assert {h["method"] for h in later} >= {"notifications/initialized", "tools/list", "tools/call"}
        # tools/call came back as an event stream with a ping in front; the ping was answered.
        assert state.pongs == 1
    finally:
        client.close()
    assert state.sessions == set()


def test_http_starts_a_new_session_when_the_server_forgets(env, link) -> None:
    url, state = link
    client = mcp.Client(mcp.HttpTransport(url)).open()
    try:
        state.sessions.clear()
        assert mcp.result_text(client.call_tool("echo", {"text": "again"}))[0] == "echo: again"
        assert len(state.sessions) == 1
    finally:
        client.close()


def test_http_wants_a_key(env) -> None:
    server, _ = fake_mcp_server.start_http(0, key="test-key-123")
    url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        with pytest.raises(mcp.NeedsKey):
            mcp.Client(mcp.HttpTransport(url)).open()
        client = mcp.Client(mcp.HttpTransport(url, headers={"Authorization": "Bearer test-key-123"})).open()
        assert client.list_tools()
        client.close()
    finally:
        server.shutdown()


def test_http_never_follows_a_redirect_and_refuses_what_is_not_mcp() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/moved":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})
        if request.url.path == "/page":
            return httpx.Response(200, headers={"content-type": "text/html"}, text="<html>hi</html>")
        if request.url.path == "/old":
            return httpx.Response(405)
        return httpx.Response(500)

    transport = httpx.MockTransport(handler)
    with pytest.raises(mcp.McpError, match="moved to http://169.254.169.254"):
        mcp.Client(mcp.HttpTransport("https://tools.example/moved", transport=transport)).open()
    with pytest.raises(mcp.McpError, match="did not answer as an MCP server"):
        mcp.Client(mcp.HttpTransport("https://tools.example/page", transport=transport)).open()
    with pytest.raises(mcp.McpError, match="Older servers that only use SSE"):
        mcp.Client(mcp.HttpTransport("https://tools.example/old", transport=transport)).open()
    with pytest.raises(mcp.McpError, match="HTTP 500"):
        mcp.Client(mcp.HttpTransport("https://tools.example/x", transport=transport)).open()


def test_http_is_checked_by_the_guard_before_anything_is_sent() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200)

    transport = httpx.MockTransport(handler)
    with pytest.raises(EgressDenied):
        mcp.Client(mcp.HttpTransport("http://169.254.169.254/mcp", transport=transport)).open()
    with pytest.raises(EgressDenied):
        mcp.Client(mcp.HttpTransport("https://tools.example/mcp", transport=transport,
                                     guard=Guard(NetworkPolicy.LOOPBACK_ONLY))).open()
    assert sent == []


def test_http_traffic_is_logged_with_its_purpose(env, link) -> None:
    from core.database import EgressEvent, SessionLocal

    netlog.install()
    netlog.configure("all")
    url, _ = link
    client = mcp.Client(mcp.HttpTransport(url, purpose="connection:Tracker")).open()
    client.list_tools()
    client.close()
    netlog.flush()
    db = SessionLocal()
    try:
        rows = db.query(EgressEvent).all()
        assert rows and all(r.purpose == "connection:Tracker" for r in rows)
        assert {r.method for r in rows} >= {"POST", "DELETE"}
        assert all(r.path == "/mcp" for r in rows)
    finally:
        db.close()
        netlog.configure("public")


def test_http_answers_too_big_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp, "MAX_MESSAGE", 500)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("method") == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"protocolVersion": "x", "capabilities": {}}})
        if "id" not in body:
            return httpx.Response(202)
        frames = f"data: {json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': {'tools': [], 'pad': 'x' * 2000}})}\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames.encode())

    client = mcp.Client(mcp.HttpTransport("https://tools.example/mcp", transport=httpx.MockTransport(handler))).open()
    with pytest.raises(mcp.McpError, match="too big"):
        client.list_tools()
