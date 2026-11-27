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
    anything else: a short markdown answer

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


def plan(messages: list[dict]) -> list[tuple]:
    last = messages[-1]
    if last.get("role") == "tool":
        return [("text", "Done. " + ("Here is what I found:\n\n" + last.get("content", "")[:400] if "files" in _user(messages) else "That worked."))]
    text = _user(messages)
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
            for part in plan(request.get("messages") or []):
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
