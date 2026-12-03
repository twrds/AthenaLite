"""Docker (plan docs/PLAN-docker.md): finding it outside PATH, the three states,
docker_run's container and its consent rules, the tool area, agents' Run code
in Docker and Internet in Docker, and the pref."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import netlog
from core.database import EgressEvent, set_pref
from src import agents, chattools, dockerbox, dockertools, toolareas
from src.chattools import ToolContext

FAKE_DOCKER = Path(__file__).resolve().parent / "fake_docker.py"


@pytest.fixture
def docker(tmp_path, monkeypatch):
    state = tmp_path / "docker"
    state.mkdir()
    monkeypatch.setenv("FAKE_DOCKER_DIR", str(state))
    monkeypatch.setattr(dockerbox, "override", [sys.executable, str(FAKE_DOCKER)])
    dockerbox.forget()
    yield SimpleNamespace(state=state, calls=lambda: [json.loads(line) for line in (state / "calls.log").read_text().splitlines()]
                          if (state / "calls.log").exists() else [])
    dockerbox.forget()


@pytest.fixture
def vault(tmp_path) -> Path:
    folder = tmp_path / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Projects" / "site").mkdir(parents=True)
    (folder / "Projects" / "site" / "package.json").write_text("{}")
    return folder

SITE = os.path.join("Vault", "Projects", "site")  # as display() shows it on this system


def ctx_for(vault: Path, **changes) -> ToolContext:
    ctx = ToolContext(vault=vault, docker=True)
    for key, value in changes.items():
        setattr(ctx, key, value)
    return ctx


def call(**args) -> dict:
    return {"image": "node:22", "commands": "npm test", "folder": "Projects/site", **args}


# Finding Docker.


@pytest.mark.skipif(os.name == "nt", reason="an executable script stands in for docker")
def test_docker_is_found_outside_path_where_it_is_usually_installed(tmp_path, monkeypatch) -> None:
    # The desktop app on a Mac starts with PATH=/usr/bin:/bin:/usr/sbin:/sbin: no Docker there.
    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setattr(dockerbox.shutil, "which", lambda _name: None)
    place = tmp_path / "docker-bin"
    place.mkdir()
    exe = place / "docker"
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(dockerbox, "places_override", [tmp_path / "missing", place])
    assert dockerbox.find() == exe
    path = dockerbox.env()["PATH"].split(os.pathsep)
    assert path[0] == str(place), "Docker's own helpers are found through PATH"
    assert path[-4:] == ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]


def test_the_usual_places_on_a_mac() -> None:
    if sys.platform != "darwin":
        pytest.skip("macOS places")
    places = [str(p) for p in dockerbox.places()]
    assert "/usr/local/bin" in places and "/opt/homebrew/bin" in places
    assert "/Applications/Docker.app/Contents/Resources/bin" in places
    assert str(Path.home() / ".docker" / "bin") in places


def test_the_three_states(docker, monkeypatch) -> None:
    monkeypatch.setattr(dockerbox, "override", None)
    monkeypatch.setenv("ATHENA_LITE_DOCKER", "0")
    assert dockerbox.status(refresh=True)["installed"] is False
    monkeypatch.setattr(dockerbox, "override", [sys.executable, str(FAKE_DOCKER)])
    (docker.state / "down").write_text("")
    down = dockerbox.status(refresh=True)
    assert (down["installed"], down["docker"]) == (True, False)
    (docker.state / "down").unlink()
    up = dockerbox.status(refresh=True)
    assert (up["installed"], up["docker"], up["version"], up["mode"]) == (True, True, "27.0.0", "contained")
    assert dockerbox.running() is True and dockerbox.ready() is False


def test_seen_running_never_waits_and_learns_in_the_background(docker) -> None:
    assert dockerbox.seen_running() is False
    for _ in range(200):
        if dockerbox.seen_running():
            break
        asyncio.run(asyncio.sleep(0.02))
    assert dockerbox.seen_running() is True


# The container for builds and tests.


def test_commands_run_on_the_folder_with_limits_and_no_internet(docker, vault, env) -> None:
    (docker.state / "images").write_text("node:22")
    folder = vault / "Projects" / "site"
    result = asyncio.run(dockerbox.run_commands("node:22", "echo built > out.txt && echo done", folder))
    assert result["exit"] == 0 and "done" in result["output"]
    assert (folder / "out.txt").read_text().strip() == "built", "the folder is used in place"
    args = [c for c in docker.calls() if c[0] == "run"][0]
    for flag, value in [("--network", "none"), ("--memory", "4g"), ("--cpus", "4"), ("--pids-limit", "1024"), ("--pull", "never"),
                        ("--entrypoint", "sh"), ("-w", "/work")]:
        assert args[args.index(flag) + 1] == value
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    assert mounts[0] == f"{folder.resolve()}:/work"
    assert mounts[1].endswith(":/cache") and "docker-cache" in mounts[1] and "node_22" in mounts[1]
    assert "--cap-drop" in args and "no-new-privileges" in args
    if hasattr(os, "getuid"):
        assert args[args.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert args[-4:] == ["node:22", "-c", "echo built > out.txt && echo done"][-3:] or args[-3:] == ["node:22", "-c", "echo built > out.txt && echo done"]


def test_the_internet_is_given_only_when_asked_and_is_logged(docker, vault, env) -> None:
    (docker.state / "images").write_text("node:22")
    netlog.install()
    asyncio.run(dockerbox.run_commands("node:22", "true", vault / "Projects" / "site", network=True))
    args = [c for c in docker.calls() if c[0] == "run"][0]
    assert args[args.index("--network") + 1] == "bridge"
    netlog.flush()
    from core.database import SessionLocal

    with SessionLocal() as db:
        rows = db.query(EgressEvent).filter(EgressEvent.method == "DOCKER RUN").all()
        assert [r.host for r in rows] == ["container node:22"]


def test_an_image_that_is_not_here_is_fetched_first(docker, vault, env) -> None:
    result = asyncio.run(dockerbox.run_commands("python:3.12", "echo ok", vault / "Projects" / "site"))
    assert result["exit"] == 0
    names = [c[0] for c in docker.calls()]
    assert names.index("pull") < names.index("run")
    (docker.state / "pull-fails").write_text("")
    with pytest.raises(RuntimeError, match="pull access denied"):
        asyncio.run(dockerbox.run_commands("rust:1", "true", vault / "Projects" / "site"))


@pytest.mark.skipif(os.name == "nt", reason="sh stands in for the container")
def test_the_time_limit_stops_the_container(docker, vault, env) -> None:
    (docker.state / "images").write_text("node:22")
    result = asyncio.run(dockerbox.run_commands("node:22", "sleep 30", vault / "Projects" / "site", timeout=0.5))
    assert result["timedOut"] is True and result["exit"] is None
    assert any(c[0] == "kill" for c in docker.calls())


@pytest.mark.skipif(os.name == "nt", reason="sh stands in for the container")
def test_long_output_keeps_its_end(docker, vault, env) -> None:
    (docker.state / "images").write_text("node:22")
    result = asyncio.run(dockerbox.run_commands("node:22", "i=0; while [ $i -lt 3000 ]; do echo line $i; i=$((i+1)); done",
                                                vault / "Projects" / "site"))
    assert result["cut"] is True and result["output"].rstrip().endswith("line 2999")
    assert len(result["output"]) == dockerbox.RUN_OUTPUT_LIMIT


def test_image_names_are_checked() -> None:
    assert dockerbox.clean_image(" Node:22 ") == "node:22"
    assert dockerbox.clean_image("ghcr.io/owner/tool:1.2") == "ghcr.io/owner/tool:1.2"
    for bad in ["", "--privileged", "node 22", "/etc", "a" * 300]:
        with pytest.raises(ValueError):
            dockerbox.clean_image(bad)


# docker_run's consent rules.


def test_chat_runs_without_the_internet_and_asks_for_it(docker, vault) -> None:
    (docker.state / "images").write_text("node:22")
    assert chattools.decide("docker_run", call(), ctx_for(vault)).action == "allow"
    ask = chattools.decide("docker_run", call(internet=True), ctx_for(vault))
    assert (ask.action, ask.title) == ("ask", "Run in Docker with the internet?")
    assert "Image: node:22" in ask.detail and f"Folder: {SITE}" in ask.detail and "npm test" in ask.detail
    first = chattools.decide("docker_run", call(), ctx_for(vault, mode="ask"))
    assert (first.action, first.title) == ("ask", "Run these commands in Docker?")


def test_fetching_an_image_counts_as_the_internet(docker, vault) -> None:
    ask = chattools.decide("docker_run", call(image="rust:1"), ctx_for(vault))
    assert (ask.action, ask.title) == ("ask", "Fetch rust:1 and run in Docker?")


def test_an_agent_s_setting_decides_the_internet(docker, vault) -> None:
    (docker.state / "images").write_text("node:22")
    assert chattools.decide("docker_run", call(internet=True), ctx_for(vault, docker_network="allow")).action == "allow"
    never = chattools.decide("docker_run", call(internet=True), ctx_for(vault, docker_network="never"))
    assert never.action == "deny" and "may not use the internet in Docker" in never.detail
    assert chattools.decide("docker_run", call(internet=True), ctx_for(vault, docker_network="ask")).action == "ask"


def test_a_strict_network_never_gives_containers_the_internet(docker, vault) -> None:
    (docker.state / "images").write_text("node:22")
    strict = chattools.decide("docker_run", call(internet=True), ctx_for(vault, docker_network="allow", network_strict=True))
    assert strict.action == "deny" and "Settings, Privacy" in strict.detail
    assert chattools.decide("docker_run", call(), ctx_for(vault, network_strict=True)).action == "allow"


def test_only_folders_of_the_chat_and_never_the_vault_itself(docker, vault, tmp_path) -> None:
    (docker.state / "images").write_text("node:22")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    cases = {
        ".": "not the whole Vault",
        ".obsidian": "Obsidian's own settings",
        str(outside): "outside the Vault",
        "Projects/missing": "is not a folder",
        "": "Give folder",
    }
    for folder, words in cases.items():
        got = chattools.decide("docker_run", call(folder=folder), ctx_for(vault))
        assert got.action == "deny" and words in got.detail, (folder, got)
    attached = ctx_for(vault, folders=[outside])
    assert chattools.decide("docker_run", call(folder=str(outside)), attached).action == "allow"
    reader = ctx_for(vault, read_only=[vault])
    assert "may read the Vault but not change it" in chattools.decide("docker_run", call(), reader).detail


def test_without_docker_it_is_not_offered_and_refused(vault) -> None:
    ctx = ctx_for(vault, docker=False)
    assert "docker_run" not in [d["name"] for d in chattools.definitions(ctx)]
    assert chattools.decide("docker_run", call(), ctx).detail == "Docker is not running on this computer."
    assert "docker" not in toolareas.available(ctx)
    on = ctx_for(vault)
    assert "docker" in toolareas.available(on)
    assert "docker_run" in [d["name"] for d in chattools.definitions(on)]


def test_the_docker_area_opens_on_build_words(vault) -> None:
    ctx = ctx_for(vault, areas=set())
    assert "docker_run" not in [d["name"] for d in chattools.definitions(ctx)]
    assert toolareas.area_of("docker_run", ctx) == "docker"
    for word in ("docker", "npm", "pytest", "build", "container"):
        assert word in toolareas.BY_KEY["docker"].words


def test_the_tool_says_how_it_went(docker, vault, env) -> None:
    (docker.state / "images").write_text("node:22")
    ctx = ctx_for(vault)
    ok = asyncio.run(dockertools.docker_run(call(commands="echo all good"), ctx))
    assert ok.ok and ok.step == "Ran in Docker (node:22): echo all good"
    assert ok.content.startswith("Exit code 0 after ") and "all good" in ok.content
    assert f"Image node:22, folder {SITE} at /work, internet off." in ok.content
    failed = asyncio.run(dockertools.docker_run(call(commands="echo broken && exit 3"), ctx))
    assert not failed.ok and failed.step == "Ran in Docker (node:22), exit 3: echo broken && exit 3"


# Agents and the pref.


def test_agents_get_run_code_in_docker_and_internet_in_docker(db) -> None:
    assert "docker" in agents.KEYS
    assert "docker_run" in agents.tools_for({"docker": True}) and "docker_run" not in agents.tools_for({"python": True})
    agent = agents.create(db, {"name": "Builder", "abilities": {"docker": True, "folders": True}})
    assert agents.to_dict(agent)["dockerNetwork"] == "ask"
    agents.update(db, agent, {"dockerNetwork": "allow"})
    assert agents.to_dict(agent)["dockerNetwork"] == "allow"
    with pytest.raises(Exception, match="Ask, Allow or Never"):
        agents.update(db, agent, {"dockerNetwork": "sometimes"})
    assert agents.snapshot(agent)["dockerNetwork"] == "allow"
    ctx = ToolContext(vault=None)
    agents.shaper({**agents.snapshot(agent), "mode": "auto"})(ctx)
    assert ctx.docker_network == "allow" and "docker_run" in ctx.allowed
    data = agents.export(agent)
    assert data["dockerNetwork"] == "allow"
    copy = agents.import_agent(db, {**data, "name": "Builder 2"})
    assert agents.to_dict(copy)["dockerNetwork"] == "allow"
    assert agents.to_dict(agents.import_agent(db, {**data, "name": "Builder 3", "dockerNetwork": "odd"}))["dockerNetwork"] == "ask"
    assert "Builds and tests code in a container, on a folder it works in" in agents.uses(agent)


def test_python_in_docker_is_a_pref_on_by_default(client, db) -> None:
    assert client.get("/api/prefs").json()["pythonDocker"] is True
    assert client.patch("/api/prefs", json={"pythonDocker": False}).json()["pythonDocker"] is False
    assert dockerbox.preferred() is False
    assert client.patch("/api/prefs", json={"pythonDocker": "yes"}).status_code == 400
    set_pref(db, "pythonDocker", True)
    db.commit()
