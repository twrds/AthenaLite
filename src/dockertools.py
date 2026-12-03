"""`docker_run`: build and test code in a Docker container (plan docs/PLAN-docker.md, stage 3).

The commands run in a container of any image (node:22, python:3.12, rust:1),
on one folder used in place: a folder inside the Vault, or a folder attached to
the chat or given to an agent. Never the Vault itself, which holds Obsidian's
settings, and never a folder outside these. Nothing else of this computer is in
the container, and the commands never run on this computer itself.

The internet is off unless the call asks for it (an install such as `npm ci`),
and fetching an image that is not here counts as the internet too:

- chat: it asks each time;
- an agent: its setting, Internet in Docker, says Ask (the default), Allow or
  Never. A run nobody watches that has to ask waits under Needs you, as every
  OK does;
- Settings, Privacy on anything but the open network: never.

Without the internet, a run follows the chat's or agent's permission mode:
Auto runs it, Ask first asks.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src import dockerbox
from src.chattools import Decision, Outcome, ToolContext, ToolError, _protected, _schema, display, inside_roots, resolve, tool

MINUTES_DEFAULT = 10
MINUTES_LIMIT = 30
COMMANDS_LIMIT = 20_000


def _minutes(raw: Any) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return MINUTES_DEFAULT
    return max(1, min(MINUTES_LIMIT, value))


def _folder(args: dict[str, Any], ctx: ToolContext) -> Path:
    """The folder to mount, checked: inside the Vault or a folder of the chat, not the Vault itself."""
    raw = str(args.get("folder") or "").strip()
    if not raw:
        raise ToolError("Give folder: the project folder to work on, inside the Vault or an attached folder.")
    path = resolve(ctx, raw)
    if not inside_roots(ctx, path):
        raise ToolError(f"{display(ctx, path)} is outside the Vault and the folders of this chat.")
    if ctx.vault is not None and path == ctx.vault.resolve():
        raise ToolError("Pick a folder inside the Vault, not the whole Vault.")
    if _protected(ctx, path):
        raise ToolError("Obsidian's own settings and trash are not used.")
    if not path.is_dir():
        raise ToolError(f"{display(ctx, path)} is not a folder.")
    if not ctx.may_change(path):
        raise ToolError("This agent may read the Vault but not change it, and a build writes in its folder.")
    return path


def decision(args: dict[str, Any], ctx: ToolContext) -> Decision:
    if not ctx.docker:
        return Decision("deny", detail="Docker is not running on this computer.")
    try:
        image = dockerbox.clean_image(args.get("image"))
    except ValueError as exc:
        return Decision("deny", detail=str(exc))
    commands = str(args.get("commands") or "").strip()
    if not commands:
        return Decision("deny", detail="Give commands to run, such as npm ci && npm test.")
    if len(commands) > COMMANDS_LIMIT:
        return Decision("deny", detail="The commands are too long. Put them in a script in the folder and run that.")
    try:
        folder = _folder(args, ctx)
    except ToolError as exc:
        return Decision("deny", detail=exc.message)
    fetch = not dockerbox.has_image(image)
    internet = bool(args.get("internet")) or fetch
    where = display(ctx, folder)
    detail = f"Image: {image}\nFolder: {where}\n\n{commands[:600]}"
    if internet:
        need = f"fetch {image} from the internet" if fetch and not args.get("internet") else "use the internet"
        if ctx.network_strict:
            return Decision("deny", detail=f"It would {need}, and Settings, Privacy allows only some hosts. Containers do not get the internet then.")
        if ctx.docker_network == "never":
            return Decision("deny", detail=f"It would {need}, and this agent may not use the internet in Docker.")
        if ctx.docker_network == "allow":
            return Decision("allow")
        title = f"Fetch {image} and run in Docker?" if fetch and not args.get("internet") else "Run in Docker with the internet?"
        return Decision("ask", title, detail)
    if ctx.mode == "ask":
        return Decision("ask", "Run these commands in Docker?", detail)
    return Decision("allow")


@tool("docker_run",
      "Build or test code in a Docker container. The commands run with sh -c in a fresh container of the image you name "
      "(such as node:22, python:3.12, rust:1, golang:1.23), with folder mounted at /work as the working directory. Changes "
      "to the folder are kept; nothing else of this computer is there. It runs as the person's user, not root: use a "
      "virtual environment or pip install --user, and apt-get is not available. Install caches (npm, pip, cargo, go) are "
      "kept per image. The internet is off unless you set internet to true, for installs such as npm ci or pip install. "
      "Returns the exit code and the end of the output.",
      _schema({"image": {"type": "string", "description": "The image, such as node:22 or python:3.12."},
               "commands": {"type": "string", "description": "Shell commands, such as npm ci && npm test."},
               "folder": {"type": "string", "description": "The project folder, inside the Vault (like Projects/site) or an attached folder."},
               "internet": {"type": "boolean", "description": "Let the container use the internet, for installs. Off by default."},
               "minutes": {"type": "integer", "description": f"Time limit in minutes, 1 to {MINUTES_LIMIT}. Default {MINUTES_DEFAULT}."}},
              ["image", "commands", "folder"]), "docker")
async def docker_run(args: dict[str, Any], ctx: ToolContext) -> Outcome:
    try:
        image = dockerbox.clean_image(args.get("image"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    folder = _folder(args, ctx)
    commands = str(args.get("commands") or "").strip()
    minutes = _minutes(args.get("minutes"))
    # The decision already allowed the internet, or there was no need for it.
    internet = bool(args.get("internet"))
    try:
        result = await dockerbox.run_commands(image, commands, folder, network=internet, timeout=minutes * 60)
    except RuntimeError as exc:
        raise ToolError(str(exc)) from None
    first = commands.splitlines()[0][:80]
    where = display(ctx, folder)
    if result["timedOut"]:
        head = f"Stopped after {minutes} minutes, the time limit."
        step = f"Docker ({image}) stopped at the time limit: {first}"
        ok = False
    else:
        head = f"Exit code {result['exit']} after {result['seconds']} seconds."
        ok = result["exit"] == 0
        code = "" if ok else f", exit {result['exit']}"
        step = f"Ran in Docker ({image}){code}: {first}"
    lines = [head, f"Image {image}, folder {where} at /work, internet {'on' if internet else 'off'}."]
    if result["cut"]:
        lines.append("The output was long; this is its end.")
    lines += ["", result["output"].rstrip() or "(no output)"]
    return Outcome("\n".join(lines), step, ok=ok)
