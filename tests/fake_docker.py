"""A stand-in for the `docker` command, for the tests of src/dockerbox.py.

    python tests/fake_docker.py version | image inspect IMAGE | build ... - | pull IMAGE | run ... | kill NAME

State lives in the folder `FAKE_DOCKER_DIR` names: `down` makes `version`
fail (Docker not running), `image` says the Python image is here (`build`
makes it, from the Dockerfile on stdin, kept as `dockerfile`), `build-fails`
makes `build` fail, `images` lists other images one a line (`pull` adds one),
`pull-fails` makes `pull` fail, `run-fails` makes `run` exit 125
as Docker does when it cannot start a container, and `not-shared` makes the
mounted folder look empty, as when it is outside what Docker's VM shares. Every call is written to
`calls.log`, one JSON list per line. `run` runs `python -I main.py` (or, with
`--entrypoint sh`, `sh -c COMMANDS`) in the folder mounted at /work, on this
computer, with no network guard: it only stands in for the container in tests.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    state = Path(os.environ.get("FAKE_DOCKER_DIR") or ".")
    state.mkdir(parents=True, exist_ok=True)
    with (state / "calls.log").open("a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    if not argv:
        return 1
    if argv[0] == "version":
        if (state / "down").exists():
            print("Cannot connect to the Docker daemon.", file=sys.stderr)
            return 1
        print("27.0.0")
        return 0
    images = (state / "images").read_text(encoding="utf-8").split() if (state / "images").exists() else []
    if argv[:2] == ["image", "inspect"]:
        name = argv[-1]
        if (name == "project-athena-python:1" and (state / "image").exists()) or name in images:
            print("sha256:0000")
            return 0
        print("Error: No such image", file=sys.stderr)
        return 1
    if argv[0] == "build":
        (state / "dockerfile").write_text(sys.stdin.read(), encoding="utf-8")
        if (state / "build-fails").exists():
            print("ERROR: failed to solve: pip install failed", file=sys.stderr)
            return 1
        (state / "image").write_text("here", encoding="utf-8")
        print("Successfully tagged project-athena-python:1")
        return 0
    if argv[0] == "pull":
        if (state / "pull-fails").exists():
            print("Error response from daemon: pull access denied", file=sys.stderr)
            return 1
        (state / "images").write_text("\n".join([*images, argv[-1]]), encoding="utf-8")
        print("Status: Downloaded newer image")
        return 0
    if argv[0] == "kill":
        return 0
    if argv[0] == "run":
        if (state / "run-fails").exists():
            print("docker: Error response from daemon.", file=sys.stderr)
            return 125
        if (state / "not-shared").exists():
            print("python: can't open file '/work/main.py': [Errno 2] No such file or directory", file=sys.stderr)
            return 2
        mount = next(argv[i + 1] for i, a in enumerate(argv) if a == "-v")
        folder = mount.rsplit(":/work", 1)[0]
        if "--entrypoint" in argv:
            commands = argv[argv.index("-c") + 1]
            if os.name != "nt":
                os.chdir(folder)
                os.execv("/bin/sh", ["sh", "-c", commands])
            return subprocess.run(["cmd", "/c", commands], cwd=folder, check=False).returncode
        if os.name != "nt":
            # Become the Python process, so a kill of this one stops the code too.
            os.chdir(folder)
            os.execv(sys.executable, [sys.executable, "-I", "main.py"])
        done = subprocess.run([sys.executable, "-I", "main.py"], cwd=folder, check=False)
        return done.returncode
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
