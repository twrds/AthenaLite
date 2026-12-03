# Docker for everything: finding it, Python in it, builds and tests in it

Status: built for 0.4.5. Choices: 1A, 2A, 3A, 4A. Built without a separate mockup, as John asked to build all.

## What John hit

A Mac running the desktop app, with Docker Desktop installed and running. Settings, General says "Python for
scheduled runs: contained. Contained, in a folder of its own. Install Docker to use it instead."

## Why (stage 1 is a bug)

- `src/dockerbox.py::command()` finds Docker with `shutil.which("docker")`, which looks only in the app's PATH.
- macOS starts an app from Finder, the Dock or at login with a short PATH: `/usr/bin:/bin:/usr/sbin:/sbin`.
  Docker Desktop puts `docker` in `/usr/local/bin` (or `~/.docker/bin`), Homebrew in `/opt/homebrew/bin`. None is
  in that PATH, so the app finds no `docker` and says to install it. From a terminal it works, as the terminal's
  PATH has those folders.
- `src/mcp.py` already adds `/opt/homebrew/bin` and `/usr/local/bin` for connections; `dockerbox` does not.
- Docker's own helpers (`docker-credential-desktop`, used by `docker pull`) are found through PATH too, so the
  folder must be on PATH for Docker's calls, not only the path to `docker`.

## Today

- Only runs nobody watches use Docker: schedules and runs Claude Desktop starts (`run_unattended`). Their Python
  runs in `python:3.12-slim`: no network, read-only system, 1 GB, 2 CPUs, the run's folder only.
- Chat and runs the person starts use the contained Python (`src/sandbox.py`): a folder of its own, no keys, no
  web, same user. It has openpyxl, python-docx, python-pptx, pypdf and beautifulsoup4.
- No tool runs commands, so nothing can build or test an app (npm, pip install, pytest, make).

## Stage 1: find Docker (bug fix)

- `dockerbox` looks in PATH first, then where Docker is usually installed:
  - macOS: `~/.docker/bin`, `/usr/local/bin`, `/opt/homebrew/bin`, `/Applications/Docker.app/Contents/Resources/bin`;
  - Windows: `%ProgramFiles%\Docker\Docker\resources\bin`;
  - Linux: `/usr/bin`, `/usr/local/bin`.
- Every Docker call runs with that folder at the front of PATH, so its helpers are found.
- Settings, General says which of three it is: Docker is not installed (with a link), installed but not running
  ("Open Docker Desktop, then Check again"), or ready (its version). A Check again button asks at once instead of
  waiting for the next minute.
- Tests: a stand-in `docker` in a folder that is not on PATH is found; the three Settings lines.

## Stage 2: all Python in Docker when it is ready

- One switch in Settings, General, "Run Python in Docker", on by default once Docker is ready. On: chat, agents,
  workflow Python steps, schedules and Claude's runs all run Python in Docker. Off: as today. Docker stopped: the
  contained Python, and the run's log says so.
- The image: Athena Lite builds its own once, `athena-lite-python`, from `python:3.12-slim` with the same packages
  the contained Python has, so code behaves the same in both. Get the image builds it (the only time it uses the
  network; it shows in Settings, Privacy).
- The limits stay: no network, read-only system, the run's folder only.

## Stage 3: builds and tests in Docker

A new tool, `docker_run`: run commands in a container, on a folder, for building and testing.

- **What it gets:** one folder, mounted where it is (not copied): a Vault folder, or a folder attached in chat. The
  rest of the computer is not there. No keys or settings of the app.
- **Which image:** any image by name, such as `node:22`, `python:3.12` or `rust:1`. One not here is pulled first
  (shown in Settings, Privacy).
- **Commands:** a shell inside the container (`npm ci && npm test`). Never a shell on the computer itself.
- **Network:** off unless the call asks for it, for installs such as `npm ci` or `pip install`. See choice 2.
- **Limits:** 4 GB, 4 CPUs, 10 minutes by default (up to 30), the output's last 20,000 characters. A cache volume
  per image (npm, pip) so the second build is quick.
- **Who gets it:**
  - chat, when Docker is ready;
  - agents with a new ability, "Run code in Docker", so workflow agent steps get it through their agent;
  - runs Claude Desktop starts, through the agents it runs.
- **What you see:** a card in the chat or run with the image, the commands, the folder, how long it took and the
  output. Stop ends the container.

## Choices (John took all four recommendations)

1. **A:** all Python in Docker when it is ready.
2. **A:** in chat, a run that wants the internet asks each time. An agent has a setting, Internet in Docker: Ask (the
   default), Allow or Never. A run nobody watches with Ask waits under Needs you, as every OK does. With Settings,
   Privacy on anything but the open network, containers never get the internet.
3. **A:** a Vault folder or a folder attached in chat (or an agent's folder), used in place, read and write. Not the
   Vault itself (it holds Obsidian's settings), and never a folder outside these.
4. **A:** any image by name. One that is not here is fetched first, and fetching counts as the internet for rule 2.

## How it is built

- `src/dockerbox.py`:
  - `find()`: PATH, then the usual places (stage 1). `env()` puts every usual place that exists at the front of
    PATH for Docker's own calls.
  - `status()` adds `installed` and `version`: not installed, installed but not running, or ready.
  - The Python image is `athena-lite-python:1`, built once by `docker build` from `python:3.12-slim` with
    openpyxl, python-docx, python-pptx, pypdf and beautifulsoup4. Get the image builds it; Settings, Privacy lists
    Docker Hub and PyPI for it.
  - `run_best` (was `run_unattended`): Docker when the `pythonDocker` pref is on (default) and Docker is ready, else
    the contained Python. Chat's `run_python`, workflow Python steps and every run use it.
  - `run_commands`: the container for `docker_run` (stage 3).
- `src/dockertools.py`: the `docker_run` tool and its consent rule. Arguments: image, commands, folder, internet
  (true or false), minutes (1 to 30, 10 by default).
  - The container: the folder at /work, the person's user id, 4 GB, 4 CPUs, 1024 processes, no added rights, the
    network off unless allowed, a cache folder per image in the app's data folder (`docker-cache/`) for npm, pip
    and the rest.
  - The answer: exit code, seconds, and the output's last 20,000 characters.
  - Stop (the chat's or the run's) kills the container.
- Chat: `docker_run` is in a new tool area, docker, offered only while Docker answers. Words such as docker,
  build, npm or pytest open it.
- Agents: a new ability, Run code in Docker (`docker`), and the column `agents.docker_network` (ask, allow,
  never). The Abilities tab shows Internet in Docker under it. Export and import carry it.
- Settings, General: the Python row says which of the three Docker states it is in, with Get the image, Check
  again, and the switch Run Python in Docker.
- Settings, Privacy: fetching an image and a container with the internet are listed (purpose Docker).
- Claude Desktop's workflow guide says where Python runs.

## Tests

- `tests/test_dockerbox.py`: found outside PATH, the three states, the image build, run_best and the pref,
  run_commands (mount, network, user, limits, timeout, kill on stop).
- `tests/test_dockertools.py`: the consent rules (chat, agent Ask, Allow, Never, strict network, folders, the
  Vault root, a missing image), offered only with Docker, the area words.
- Agents: the ability and the setting, export and import. Page suites: the Settings row, the agent setting.
