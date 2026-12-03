"""The `.mcpb` extension that puts Project Athena in Claude Desktop.

An `.mcpb` is a zip with `manifest.json` at its root. Ours holds the manifest,
the relay (`server/relay.js`, from src/claude/relay.js: Node built-ins only,
since Node ships with Claude Desktop) and the icon. The manifest names the
fixed tools (src/claudeserver.py `TOOLS`) and gives the relay the address of
`/mcp` on this computer and the key, in `mcp_config.env`.

    <data>/claude-desktop/project-athena.mcpb   what Install opens and Download gives
    <data>/claude-desktop/extension/          the same files unpacked, for the
                                              config-file way (`config_snippet`)

Install opens the file with the system (`open` on macOS, `os.startfile` on
Windows, `xdg-open` on Linux), and Claude Desktop offers to install it. The
person's own `claude_desktop_config.json` is never read or written; Settings
shows the snippet and where the file is.

`opener` is the function that opens a file; tests replace it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import config
from src import claudeserver

#: The MCPB manifest format this file follows.
MANIFEST_VERSION = "0.3"
EXTENSION_NAME = "project-athena"
BUNDLE_NAME = "project-athena.mcpb"
SRC = Path(__file__).resolve().parent
RELAY = SRC / "claude" / "relay.js"
ICON = SRC.parent / "static" / "img" / "icon-512.png"
#: Fixed time for the files in the zip, so the same inputs give the same bundle.
ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def folder() -> Path:
    return config.settings.data_dir / "claude-desktop"


def bundle_path() -> Path:
    return folder() / BUNDLE_NAME


def unpacked() -> Path:
    return folder() / "extension"


def endpoint_url() -> str:
    return f"http://{config.HOST}:{config.settings.port}{claudeserver.PATH}"


def manifest(key: str) -> dict[str, Any]:
    return {
        "manifest_version": MANIFEST_VERSION,
        "name": EXTENSION_NAME,
        "display_name": config.APP_NAME,
        "version": config.VERSION,
        "description": "Build agents, workflows, schedules and apps in Project Athena on this computer. Changes wait for your OK there.",
        "long_description": (
            "Claude can list, read, create and edit Project Athena's agents, workflows, schedules and apps. It never sees your mail, "
            "calendar, chats, Vault files, what apps saved, connections, keys or what runs did, and it cannot start runs. Everything "
            "it makes or changes waits under Needs you in Project Athena until you turn it on. The extension only talks to Project Athena "
            "on this computer."),
        "author": {"name": "Project Athena contributors"},
        "license": "Apache-2.0",
        "icon": "icon.png",
        "server": {
            "type": "node",
            "entry_point": "server/relay.js",
            "mcp_config": {
                "command": "node",
                "args": ["${__dirname}/server/relay.js"],
                "env": {"ATHENA_LITE_URL": endpoint_url(), "ATHENA_LITE_KEY": key},
            },
        },
        "tools": [{"name": t["name"], "description": t["description"]} for t in claudeserver.tools()],
        "tools_generated": False,
        "keywords": ["agents", "workflows", "automation", "local"],
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"node": ">=16.0.0"}},
    }


def _files(key: str) -> dict[str, bytes]:
    files = {
        "manifest.json": (json.dumps(manifest(key), ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        "server/relay.js": RELAY.read_bytes(),
    }
    if ICON.is_file():
        files["icon.png"] = ICON.read_bytes()
    return files


def _private(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def build() -> Path:
    """Write the bundle and the unpacked copy with the current key. The bundle's path."""
    key = claudeserver.ensure_key()
    files = _files(key)
    base = folder()
    base.mkdir(parents=True, exist_ok=True)
    out = unpacked()
    if out.exists():
        shutil.rmtree(out)
    for name, data in files.items():
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    _private(out / "manifest.json")
    tmp = base / (BUNDLE_NAME + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name])
    _private(tmp)
    os.replace(tmp, bundle_path())
    return bundle_path()


def remove() -> None:
    """The built files hold the key: after a reset they go."""
    if folder().exists():
        shutil.rmtree(folder(), ignore_errors=True)


def built() -> dict[str, Any]:
    path = bundle_path()
    try:
        return {"built": True, "at": int(path.stat().st_mtime * 1000)}
    except OSError:
        return {"built": False, "at": None}


def _system_open(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=True, capture_output=True, timeout=30)
    elif os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
    else:
        subprocess.run(["xdg-open", str(path)], check=True, capture_output=True, timeout=30)


#: Opens a file with the program the system has for it. Tests replace it.
opener: Callable[[Path], None] = _system_open


def open_bundle(path: Path) -> None:
    from core.exceptions import BadRequest

    try:
        opener(path)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BadRequest("Could not open the extension. Use Download the extension and open the file yourself.") from exc


def config_file_words() -> str:
    """Where Claude Desktop keeps its config file, as the person would find it."""
    if sys.platform == "darwin":
        return "~/Library/Application Support/Claude/claude_desktop_config.json"
    if os.name == "nt":
        return "%APPDATA%\\Claude\\claude_desktop_config.json"
    return "~/.config/Claude/claude_desktop_config.json"


def config_snippet() -> dict[str, Any]:
    """The lines to add to `claude_desktop_config.json` (built first, so the relay is there)."""
    build()
    key = claudeserver.ensure_key()
    entry = {"command": "node", "args": [str(unpacked() / "server" / "relay.js")],
             "env": {"ATHENA_LITE_URL": endpoint_url(), "ATHENA_LITE_KEY": key}}
    text = json.dumps({"mcpServers": {EXTENSION_NAME: entry}}, indent=2)
    return {"text": text, "file": config_file_words()}
