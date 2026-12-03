"""A stand-in for the parts of GitHub that installing a skill reads.

    python tests/fake_github.py --port 8932

answers like api.github.com under /api and like raw.githubusercontent.com
under /raw, for a made-up repository `example-owner/skills` with the skills
`contract-review` and `meeting-notes` under `skills/`. Start Project Athena with

    ATHENA_LITE_GITHUB_API=http://127.0.0.1:8932/api
    ATHENA_LITE_GITHUB_RAW=http://127.0.0.1:8932/raw

and paste https://github.com/example-owner/skills/tree/main/skills/contract-review
in Settings, Skills or in chat. The tests use `FakeGitHub.handler` as an httpx
MockTransport instead. On this computer only.
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

CONTRACT = b"""---
name: contract-review
description: >
  Checks a contract for risky terms and lists what to ask about.
  Use when the person shares a contract or an agreement.
license: Apache-2.0
---
# Contract review

1. Read the whole contract first.
2. List each clause about payment, liability, termination and renewal.
3. Mark anything that renews on its own, or has no end date.
4. Score the risk with scripts/score.py and say the score.

Keep the answer to one page. See reference/terms.md for the words to look for.
"""

TERMS = b"# Words to look for\n\n- auto-renew\n- indemnify\n- exclusive\n"

SCORE = b"""import sys
words = ["auto-renew", "indemnify", "exclusive"]
text = open(sys.argv[1]).read().lower() if len(sys.argv) > 1 else ""
print("risk score:", sum(text.count(w) for w in words))
"""

NOTES = b"""---
name: meeting-notes
description: Writes meeting notes with decisions and owners. Use after a meeting.
---
# Meeting notes

Write: who came, what was decided, who does what by when.
"""

DEFAULT_REPOS: dict[tuple[str, str], dict[str, Any]] = {
    ("example-owner", "skills"): {
        "default": "main",
        "files": {
            "README.md": b"# Skills\n",
            "skills/contract-review/SKILL.md": CONTRACT,
            "skills/contract-review/reference/terms.md": TERMS,
            "skills/contract-review/scripts/score.py": SCORE,
            "skills/contract-review/.hidden/secret.txt": b"left out",
            "skills/meeting-notes/SKILL.md": NOTES,
        },
    },
}


class FakeGitHub:
    """Answers GitHub API and raw requests from `repos`. `sizes` lets a test
    make the tree say another size than the file has; `seen` keeps every URL."""

    def __init__(self, repos: dict[tuple[str, str], dict[str, Any]] | None = None, *,
                 api: str = "https://api.github.com", raw: str = "https://raw.githubusercontent.com") -> None:
        self.repos = repos if repos is not None else {k: {"default": v["default"], "files": dict(v["files"])} for k, v in DEFAULT_REPOS.items()}
        self.api = urlsplit(api)
        self.raw = urlsplit(raw)
        self.sizes: dict[str, int] = {}
        self.seen: list[str] = []
        self.redirect_raw_to: str | None = None

    def answer(self, url: str) -> tuple[int, dict[str, str], bytes]:
        self.seen.append(url)
        parts = urlsplit(url)
        path = unquote(parts.path)
        api_prefix = self.api.path.rstrip("/")
        raw_prefix = self.raw.path.rstrip("/")
        if parts.netloc == self.api.netloc and path.startswith(api_prefix + "/repos/"):
            rest = path[len(api_prefix + "/repos/"):].split("/")
            repo = self.repos.get((rest[0], rest[1])) if len(rest) >= 2 else None
            if repo is None:
                return 404, {"content-type": "application/json"}, b'{"message": "Not Found"}'
            if len(rest) == 2:
                return 200, {"content-type": "application/json"}, json.dumps({"default_branch": repo["default"]}).encode()
            if rest[2:4] == ["git", "trees"] and len(rest) >= 5:
                tree = [{"path": p, "type": "blob", "size": self.sizes.get(p, len(b))} for p, b in repo["files"].items()]
                folders = sorted({"/".join(p.split("/")[:i]) for p in repo["files"] for i in range(1, p.count("/") + 1)})
                tree += [{"path": f, "type": "tree"} for f in folders]
                return 200, {"content-type": "application/json"}, json.dumps({"tree": tree, "truncated": False}).encode()
            return 404, {}, b""
        if parts.netloc == self.raw.netloc and path.startswith(raw_prefix + "/"):
            if self.redirect_raw_to:
                return 302, {"location": self.redirect_raw_to}, b""
            rest = path[len(raw_prefix) + 1:].split("/")
            if len(rest) < 4:
                return 404, {}, b""
            repo = self.repos.get((rest[0], rest[1]))
            file = "/".join(rest[3:])
            if repo is None or file not in repo["files"]:
                return 404, {}, b"404: Not Found"
            return 200, {"content-type": "text/plain; charset=utf-8"}, repo["files"][file]
        return 404, {}, b""

    def handler(self, request: httpx.Request) -> httpx.Response:
        status, headers, body = self.answer(str(request.url))
        return httpx.Response(status, headers=headers, content=body)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def serve(port: int) -> ThreadingHTTPServer:
    base = f"http://127.0.0.1:{port}"
    fake = FakeGitHub(api=f"{base}/api", raw=f"{base}/raw")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            pass

        def do_GET(self) -> None:
            status, headers, body = fake.answer(f"{base}{self.path}")
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="A stand-in GitHub for skill installs")
    parser.add_argument("--port", type=int, default=8932)
    args = parser.parse_args()
    server = serve(args.port)
    port = server.server_address[1]
    print(f"fake GitHub on http://127.0.0.1:{port} (API under /api, raw files under /raw)")
    print(re.sub(r"\s+", " ", f"ATHENA_LITE_GITHUB_API=http://127.0.0.1:{port}/api ATHENA_LITE_GITHUB_RAW=http://127.0.0.1:{port}/raw"))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
