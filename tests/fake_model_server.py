"""A stand-in model server for trying the app without a real model.

    python tests/fake_model_server.py [--port 1234]

Speaks the OpenAI-compatible streaming API on 127.0.0.1, on LM Studio's port
by default, so first run finds it as "LM Studio" with a model named
"fake-model". It follows a script based on words in your message:

    "files"    lists the Vault, then answers
    "word"     makes Reports/Fake summary.docx
    "sheet"    makes Reports/Fake numbers.xlsx
    "outside"  tries to write outside the Vault (you get asked first)
    "chart"    answers with highlights, a chart card and a table card
    "search"   searches the web for "Apache License 2.0" (a real request)
    "python"   runs a little Python
    "slow"     streams a long answer slowly
    "helper"   hands "list the files" to a helper, which lists the Vault and answers
    "use the connection"  calls the echo tool of an MCP connection (Settings, Connections)
    "add a note"          calls add_note of an MCP connection (it asks first)
    "call the api"        sends GET /items to an API connection
    "use the skill"       loads the first skill listed in its instructions
    "fetch a page"        asks the newest MCP connection's fetch_url for http://127.0.0.1:8933/v1/
    anything else: a short markdown answer

tests/fake_mcp_server.py and tests/fake_api_server.py are connections to try
these with; tests/fake_github.py has skills to install.

For development only. It never calls the internet.
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHART = """Q3 revenue was ==blue:2.41 M==, up ==green:+7.2%== on Q2. South fell ==red:-6.1%==.

```ui
{"type": "chart", "title": "Revenue by region, k", "kind": "bar", "x": ["North", "South", "East", "West"],
 "series": [{"name": "Q2", "values": [610, 560, 590, 490]}, {"name": "Q3", "values": [720, 526, 640, 524]}]}
```

| Region | Q2 | Q3 |
|---|---:|---:|
| North | 610 | 720 |
| South | 560 | 526 |
"""


def _tool(tools: list[dict], ending: str, *, last: bool = False) -> str:
    names = [t.get("function", {}).get("name", "") for t in tools or []]
    found = [n for n in names if n.endswith(ending)]
    return (found[-1] if last else found[0]) if found else ""


def _first_skill(messages: list[dict]) -> str:
    system = str(messages[0].get("content", "")) if messages else ""
    _, _, rest = system.partition("Skills you can use")
    for line in rest.splitlines():
        if line.startswith("- ") and ":" in line:
            return line[2:].split(":", 1)[0].strip()
    return ""


def plan(messages: list[dict], tools: list[dict] | None = None) -> list[tuple]:
    last = messages[-1]
    text = _user(messages)
    shown = ("files", "use the connection", "add a note", "call the api", "use the skill", "fetch a page")
    if last.get("role") == "tool":
        return [("text", "Done. " + ("Here is what came back:\n\n" + last.get("content", "")[:400] if any(w in text for w in shown) else "That worked."))]
    if "use the connection" in text and _tool(tools, "__echo"):
        return [("call", _tool(tools, "__echo"), {"text": "hello from chat"})]
    if "add a note" in text and _tool(tools, "__add_note"):
        return [("call", _tool(tools, "__add_note"), {"title": "From chat", "body": "Written by the stand-in model."})]
    if "call the api" in text and _tool(tools, "_request"):
        return [("call", _tool(tools, "_request"), {"method": "GET", "path": "/items"})]
    if "fetch a page" in text and _tool(tools, "__fetch_url"):
        return [("call", _tool(tools, "__fetch_url", last=True), {"url": "http://127.0.0.1:8933/v1/"})]
    if "helper" in text and _tool(tools, "helper"):
        return [("text", "Handing that to a helper."),
                ("call", "helper", {"task": "List the files at the top of the Vault and say how many there are.",
                                    "answer": "one line with the count"})]
    if "use the skill" in text and _first_skill(messages):
        return [("call", "skill_read", {"name": _first_skill(messages)})]
    if "files" in text:
        return [("call", "list_files", {})]
    if "word" in text:
        return [("text", "Writing it now."), ("call", "create_word", {"path": "Reports/Fake summary.docx", "title": "Summary",
                                                                       "markdown": "# Summary\n\nSales grew in **North**.\n\n- North +18%\n- South -6%", "overwrite": True})]
    if "sheet" in text:
        return [("call", "create_spreadsheet", {"path": "Reports/Fake numbers.xlsx", "overwrite": True,
                                                "sheets": [{"name": "Q3", "header": True, "rows": [["Region", "Q3"], ["North", 720], ["South", 526], ["Total", "=SUM(B2:B3)"]]}]})]
    if "outside" in text:
        return [("call", "write_file", {"path": str(Path.home().parent / "athena-outside-test.txt"), "content": "x"})]
    if "chart" in text:
        return [("text", CHART)]
    if "search" in text:
        return [("call", "web_search", {"query": "Apache License 2.0"})]
    if "python" in text:
        return [("call", "run_python", {"code": "print(sum(range(10)))"})]
    if "slow" in text:
        return [("slow", "This answer arrives word by word, so you can watch it stream and press Stop. " * 12)]
    return [("text", "Hello. I am a stand-in model.\n\n- I can **list files**\n- make a *Word* document\n- show a `chart`")]


def _user(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content", "")).lower()
    return ""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            self._json(200, {"data": [{"id": "fake-model"}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        request = json.loads(self.rfile.read(length) or b"{}")
        if not self.path.endswith("/chat/completions"):
            self._json(404, {"error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def frame(payload: dict | str) -> None:
            data = payload if isinstance(payload, str) else json.dumps(payload)
            self.wfile.write(f"data: {data}\n\n".encode())
            self.wfile.flush()

        calls = 0
        try:
            for part in plan(request.get("messages") or [], request.get("tools") or []):
                if part[0] in ("text", "slow"):
                    words = part[1].split(" ")
                    for i, word in enumerate(words):
                        frame({"choices": [{"delta": {"content": word + (" " if i < len(words) - 1 else "")}}]})
                        time.sleep(0.12 if part[0] == "slow" else 0.01)
                elif part[0] == "call":
                    frame({"choices": [{"delta": {"tool_calls": [{"index": calls, "id": f"call_{calls}_{int(time.time())}",
                                                                   "function": {"name": part[1], "arguments": json.dumps(part[2])}}]}}]})
                    calls += 1
            frame({"choices": [{"delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]})
            frame("[DONE]")
        except (BrokenPipeError, ConnectionResetError):
            pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=1234)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Fake model on http://127.0.0.1:{args.port}/v1 (model: fake-model)")
    server.serve_forever()


if __name__ == "__main__":
    main()
