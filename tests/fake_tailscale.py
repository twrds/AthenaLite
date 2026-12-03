"""A stand-in for the `tailscale` command, for the tests of src/remote.py.

    python tests/fake_tailscale.py status --json | serve status --json | serve --bg [--http=80] TARGET | serve --https=443 off | serve --http=80 off

State lives in the folder `FAKE_TAILSCALE_DIR` names: `logged-out` makes the
status NeedsLogin, `name` holds this computer's tailnet name (default
mini.tail1234.ts.net.), `https-off` makes an HTTPS serve fail with the link to
turn certificates on, and `serve.json` is what serve keeps. Every call is
written to `calls.log`, one JSON list per line.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    state = Path(os.environ.get("FAKE_TAILSCALE_DIR") or ".")
    state.mkdir(parents=True, exist_ok=True)
    with (state / "calls.log").open("a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    name = (state / "name").read_text(encoding="utf-8").strip() if (state / "name").exists() else "mini.tail1234.ts.net."
    serve_file = state / "serve.json"
    serve = json.loads(serve_file.read_text(encoding="utf-8")) if serve_file.exists() else {}
    host = name.rstrip(".")
    if argv[:1] == ["status"]:
        if (state / "logged-out").exists():
            print(json.dumps({"BackendState": "NeedsLogin", "Self": {"DNSName": ""}}))
            return 1
        print(json.dumps({"BackendState": "Running", "Self": {"DNSName": name, "HostName": "Mini"},
                          "MagicDNSSuffix": "tail1234.ts.net", "CurrentTailnet": {"Name": "sam@example.com"}}))
        return 0
    if argv[:3] == ["serve", "status", "--json"]:
        print(json.dumps(serve))
        return 0
    if argv[:2] == ["serve", "--bg"]:
        http = "--http=80" in argv
        if not http and (state / "https-off").exists():
            print("Serve is not enabled on your tailnet.\nTo enable, visit:\n\n         https://login.tailscale.com/f/serve?node=abc123\n")
            return 1
        target = argv[-1]
        listen = "80" if http else "443"
        serve.setdefault("TCP", {})[listen] = {"HTTP": True} if http else {"HTTPS": True}
        serve.setdefault("Web", {})[f"{host}:{listen}"] = {"Handlers": {"/": {"Proxy": target}}}
        serve_file.write_text(json.dumps(serve), encoding="utf-8")
        return 0
    if argv[:1] == ["serve"] and argv[-1] == "off":
        listen = "80" if "--http=80" in argv else "443"
        serve.get("TCP", {}).pop(listen, None)
        serve.get("Web", {}).pop(f"{host}:{listen}", None)
        serve_file.write_text(json.dumps(serve), encoding="utf-8")
        return 0
    print(f"unknown: {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
