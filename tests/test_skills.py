"""Skills (src/skills.py): SKILL.md, installs from a stand-in GitHub, a folder
and a zip file with their path and size checks, staging, on and off, and how
chat and agents use skills."""

from __future__ import annotations

import asyncio
import io
import json
import os
import stat
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from core import netlog
from core.database import EgressEvent, set_pref
from core.exceptions import BadRequest, NotFound
from src import agentrun, agents, chat, chattools, skills
from tests import fake_github
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}
LINK = "https://github.com/example-owner/skills/tree/main/skills/contract-review"
SIMPLE = b"---\nname: tidy-notes\ndescription: Tidies a note. Use when a note is messy.\n---\n# Tidy notes\n\nFix headings.\n"


@pytest.fixture
def github() -> fake_github.FakeGitHub:
    return fake_github.FakeGitHub()


def fetch(db, link: str, gh: fake_github.FakeGitHub) -> Any:
    return asyncio.run(skills.from_github(db, link, transport=gh.transport))


def install(db, bundle: skills.Bundle, **kwargs: Any) -> dict[str, Any]:
    return skills.install(db, skills.stage(bundle)["token"], **kwargs)


# SKILL.md.


def test_front_matter_with_folded_and_quoted_values() -> None:
    meta, body = skills.split_front(fake_github.CONTRACT.decode())
    assert meta["name"] == "contract-review" and meta["license"] == "Apache-2.0"
    assert meta["description"] == ("Checks a contract for risky terms and lists what to ask about. "
                                   "Use when the person shares a contract or an agreement.")
    assert body.startswith("# Contract review")
    meta, _ = skills.split_front('---\nname: "quoted-name"\ndescription: \'It\'\'s fine\'\nkeep: |\n  line one\n  line two\n---\nBody')
    assert meta == {"name": "quoted-name", "description": "It's fine", "keep": "line one\nline two"}
    assert skills.split_front("No front matter") == ({}, "No front matter")
    assert skills.slugify("Contract Review (v2)!") == "contract-review-v2"
    assert skills.valid_name("a-b-1") and not skills.valid_name("A_b") and not skills.valid_name("-x") and not skills.valid_name("a" * 65)


# From GitHub.


def test_github_links_are_read_as_owner_repo_ref_and_folder() -> None:
    parse = skills.parse_github
    assert parse("https://github.com/o/r") == skills.Source("o", "r", "", "")
    assert parse("github.com/o/r.git") == skills.Source("o", "r", "", "")
    assert parse("https://github.com/o/r/tree/main/skills/a") == skills.Source("o", "r", "main", "skills/a")
    assert parse("https://github.com/o/r/blob/dev/skills/a/SKILL.md") == skills.Source("o", "r", "dev", "skills/a")
    assert parse("https://raw.githubusercontent.com/o/r/main/a/SKILL.md") == skills.Source("o", "r", "main", "a")
    assert parse("https://raw.githubusercontent.com/o/r/refs/heads/main/a/SKILL.md") == skills.Source("o", "r", "main", "a")
    for bad in ("https://gitlab.example/o/r", "https://github.com/o", "https://github.com/o/r/issues/3",
                "https://github.com/o/r/tree/main/../../etc", "https://github.com/../r"):
        assert parse(bad) is None, bad


def test_a_skill_folder_on_github_is_read_and_installed_only_when_asked(db, env, github) -> None:
    bundle = fetch(db, LINK, github)
    assert bundle.name == "contract-review" and bundle.source == "github"
    assert sorted(bundle.files) == ["SKILL.md", "reference/terms.md", "scripts/score.py"]
    assert bundle.origin == LINK
    assert not (env["data"] / "skills").exists(), "reading installs nothing"
    staged = skills.stage(bundle)
    assert staged["skill"]["hasScripts"] is True and staged["skill"]["exists"] is False
    assert [f["path"] for f in staged["skill"]["files"]] == ["SKILL.md", "reference/terms.md", "scripts/score.py"]
    made = skills.install(db, staged["token"])
    folder = env["data"] / "skills" / "contract-review"
    assert (folder / "SKILL.md").read_bytes() == fake_github.CONTRACT
    assert (folder / "scripts" / "score.py").is_file() and not (folder / ".hidden").exists()
    assert made["enabled"] is True and made["source"] == "github" and made["origin"] == LINK and made["files"] == 3
    with pytest.raises(BadRequest, match="too old"):
        skills.install(db, staged["token"])
    assert all(u.startswith(("https://api.github.com/", "https://raw.githubusercontent.com/")) for u in github.seen)


def test_a_repository_with_several_skills_offers_a_choice(db, github) -> None:
    found = fetch(db, "https://github.com/example-owner/skills", github)
    assert isinstance(found, dict)
    assert [c["name"] for c in found["choices"]] == ["contract-review", "meeting-notes"]
    assert found["choices"][1]["link"] == "https://github.com/example-owner/skills/tree/main/skills/meeting-notes"
    one = fetch(db, "https://raw.githubusercontent.com/example-owner/skills/main/skills/meeting-notes/SKILL.md", github)
    assert one.name == "meeting-notes" and list(one.files) == ["SKILL.md"]


def test_what_is_not_a_skill_is_refused(db, github) -> None:
    github.repos[("o", "plain")] = {"default": "main", "files": {"README.md": b"# Hi"}}
    with pytest.raises(BadRequest, match="no SKILL.md"):
        fetch(db, "https://github.com/o/plain", github)
    with pytest.raises(NotFound, match="private repository"):
        fetch(db, "https://github.com/o/missing", github)
    with pytest.raises(BadRequest, match="GitHub link"):
        fetch(db, "https://gitlab.example/o/r", github)
    github.repos[("o", "nodesc")] = {"default": "main", "files": {"SKILL.md": b"---\nname: no-desc\n---\nBody"}}
    with pytest.raises(BadRequest, match="no description"):
        fetch(db, "https://github.com/o/nodesc", github)


def test_paths_that_leave_the_skill_are_refused(db, github) -> None:
    for bad in ("../escape.md", "a/../../escape.md", "/etc/passwd", "C:/Windows/x", "a\\b.md"):
        github.repos[("o", "evil")] = {"default": "main", "files": {"SKILL.md": SIMPLE, bad: b"x"}}
        with pytest.raises(BadRequest, match="not allowed"):
            fetch(db, "https://github.com/o/evil", github)


def test_huge_skills_are_refused_before_and_while_downloading(db, github, monkeypatch) -> None:
    github.repos[("o", "big")] = {"default": "main", "files": {"SKILL.md": SIMPLE, "data.bin": b"x" * 10}}
    github.sizes["data.bin"] = skills.MAX_FILE_BYTES + 1
    with pytest.raises(BadRequest, match="too big"):
        fetch(db, "https://github.com/o/big", github)
    assert not any("data.bin" in u for u in github.seen), "a file the list says is too big is never fetched"
    # The list lies: the file turns out bigger than it said.
    github.sizes.clear()
    github.repos[("o", "big")]["files"]["data.bin"] = b"x" * (skills.MAX_FILE_BYTES + 10)
    github.sizes["data.bin"] = 10
    with pytest.raises(BadRequest, match="too big"):
        fetch(db, "https://github.com/o/big", github)
    github.repos[("o", "many")] = {"default": "main", "files": {"SKILL.md": SIMPLE, **{f"f{i}.md": b"x" for i in range(skills.MAX_FILES + 1)}}}
    with pytest.raises(BadRequest, match="files"):
        fetch(db, "https://github.com/o/many", github)
    monkeypatch.setattr(skills, "MAX_TOTAL_BYTES", 100)
    github.repos[("o", "total")] = {"default": "main", "files": {"SKILL.md": SIMPLE, "a.md": b"x" * 90}}
    with pytest.raises(BadRequest, match="too big"):
        fetch(db, "https://github.com/o/total", github)


def test_a_redirect_is_checked_by_the_guard(db, github) -> None:
    github.redirect_raw_to = "http://169.254.169.254/latest/meta-data"
    from core.exceptions import EgressDenied

    with pytest.raises(EgressDenied):
        fetch(db, LINK, github)
    assert not any("169.254" in u for u in github.seen)


def test_github_is_reached_through_the_guard_and_logged(db, github) -> None:
    set_pref(db, "networkPolicy", "loopback")
    db.commit()
    from core.exceptions import EgressDenied

    with pytest.raises(EgressDenied):
        fetch(db, LINK, github)
    assert github.seen == []
    set_pref(db, "networkPolicy", "allowed")
    db.commit()
    # Pasting the link and pressing Learn turns GitHub on for that read.
    netlog.install()
    assert fetch(db, LINK, github).name == "contract-review"
    netlog.flush()
    rows = db.query(EgressEvent).filter(EgressEvent.purpose == "skill").all()
    assert {r.host for r in rows} == {"api.github.com", "raw.githubusercontent.com"}


def test_a_stand_in_github_can_be_named_for_trying_installs_offline(db, monkeypatch) -> None:
    server = fake_github.serve(0)
    port = server.server_address[1]
    monkeypatch.setenv("ATHENA_LITE_GITHUB_API", f"http://127.0.0.1:{port}/api")
    monkeypatch.setenv("ATHENA_LITE_GITHUB_RAW", f"http://127.0.0.1:{port}/raw")
    try:
        bundle = asyncio.run(skills.from_github(db, LINK))
        assert bundle.name == "contract-review" and len(bundle.files) == 3
    finally:
        server.shutdown()


# From a folder or a zip file.


def write_skill(folder: Path, body: bytes = SIMPLE) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_bytes(body)
    return folder


def test_a_folder_is_read_without_its_links_or_hidden_files(db, env, tmp_path) -> None:
    source = write_skill(tmp_path / "tidy")
    (source / "notes.md").write_text("More.")
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("x")
    outside = tmp_path / "outside.txt"
    outside.write_text("private")
    os.symlink(outside, source / "link.txt")
    os.symlink(tmp_path, source / "linked-folder")
    bundle = skills.from_folder(str(source))
    assert sorted(bundle.files) == ["SKILL.md", "notes.md"]
    assert set(bundle.skipped) >= {"link.txt", ".git/", "linked-folder/"}
    made = install(db, bundle)
    assert made["name"] == "tidy-notes" and made["source"] == "folder"
    with pytest.raises(BadRequest, match="full folder path"):
        skills.from_folder("relative/path")
    with pytest.raises(BadRequest, match="does not exist"):
        skills.from_folder(str(tmp_path / "nope"))
    with pytest.raises(BadRequest, match="where installed skills live"):
        skills.from_folder(str(env["data"] / "skills" / "tidy-notes"))


def test_a_folder_holding_one_skill_deeper_is_found(db, tmp_path) -> None:
    write_skill(tmp_path / "download" / "tidy")
    assert skills.from_folder(str(tmp_path / "download")).name == "tidy-notes"
    write_skill(tmp_path / "two" / "a")
    write_skill(tmp_path / "two" / "b")
    with pytest.raises(BadRequest, match="more than one skill"):
        skills.from_folder(str(tmp_path / "two"))


def make_zip(entries: dict[str, bytes], links: tuple[str, ...] = ()) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "/etc/passwd")
    return buffer.getvalue()


def test_a_zip_is_read_inside_its_top_folder(db, env) -> None:
    data = make_zip({"tidy/SKILL.md": SIMPLE, "tidy/ref.md": b"r", "__MACOSX/._x": b"junk"}, links=("tidy/link",))
    bundle = skills.from_zip(data, "tidy.zip")
    assert sorted(bundle.files) == ["SKILL.md", "ref.md"] and bundle.skipped == ["tidy/link"]
    made = install(db, bundle)
    assert made["source"] == "zip" and not (env["data"] / "skills" / "tidy-notes" / "link").exists()


def test_zip_slip_and_bombs_are_refused(monkeypatch) -> None:
    for bad in ("../evil.md", "tidy/../../evil.md", "/abs.md"):
        with pytest.raises(BadRequest, match="not allowed"):
            skills.from_zip(make_zip({"SKILL.md": SIMPLE, bad: b"x"}))
    with pytest.raises(BadRequest, match="too big"):
        skills.from_zip(make_zip({"SKILL.md": SIMPLE, "big.txt": b"0" * (skills.MAX_FILE_BYTES + 1)}))
    with pytest.raises(BadRequest, match="not a zip"):
        skills.from_zip(b"PK not really")
    monkeypatch.setattr(skills, "MAX_ZIP_BYTES", 10)
    with pytest.raises(BadRequest, match="too big"):
        skills.from_zip(b"x" * 11)


# Installed skills.


def test_replace_on_off_read_and_remove(db, env, tmp_path) -> None:
    install(db, skills.from_folder(str(write_skill(tmp_path / "a"))))
    again = skills.from_folder(str(write_skill(tmp_path / "b", SIMPLE.replace(b"Fix headings.", b"Fix everything."))))
    assert skills.stage(again)["skill"]["exists"] is True
    with pytest.raises(BadRequest, match="already here"):
        install(db, again)
    install(db, again, replace=True)
    assert "Fix everything." in skills.read(db, "tidy-notes")["text"]
    assert skills.set_enabled(db, "tidy-notes", False)["enabled"] is False
    assert skills.enabled(db) == []
    skills.set_enabled(db, "tidy-notes", True)
    assert [s["name"] for s in skills.enabled(db)] == ["tidy-notes"]
    with pytest.raises(BadRequest):
        skills.file_path("tidy-notes", "../../athena-lite.db")
    with pytest.raises(NotFound):
        skills.file_path("tidy-notes", "missing.md")
    with pytest.raises(NotFound):
        skills.read(db, "../etc")
    skills.remove(db, "tidy-notes")
    assert not (env["data"] / "skills" / "tidy-notes").exists() and skills.listing(db) == []


def test_the_routes_preview_install_and_never_install_on_preview(client, env, tmp_path) -> None:
    source = write_skill(tmp_path / "tidy")
    preview = client.post("/api/skills/preview", json={"folder": str(source)}).json()
    assert preview["skill"]["name"] == "tidy-notes" and not (env["data"] / "skills").exists()
    zipped = client.post("/api/skills/preview-zip", files={"file": ("tidy.zip", make_zip({"SKILL.md": SIMPLE}), "application/zip")}).json()
    assert zipped["skill"]["name"] == "tidy-notes"
    made = client.post("/api/skills/install", json={"token": preview["token"]}).json()["skill"]
    assert made["name"] == "tidy-notes"
    assert client.get("/api/skills").json()["skills"][0]["name"] == "tidy-notes"
    assert "Fix headings." in client.get("/api/skills/tidy-notes").json()["text"]
    assert client.patch("/api/skills/tidy-notes", json={"enabled": False}).json()["skill"]["enabled"] is False
    assert client.delete("/api/skills/tidy-notes").json() == {"ok": True}
    assert client.get("/api/skills/tidy-notes").status_code == 404
    bad = client.post("/api/skills/install", json={"token": "made-up"})
    assert bad.status_code == 400


# Chat and agents.


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def run_turn(session_id: str, text: str, fake: FakeModel) -> list[dict]:
    async def go() -> list[dict]:
        return [e async for e in chat.run_turn(session_id, text, transport=fake.transport)]

    return asyncio.run(go())


def test_chat_lists_enabled_skills_and_loads_one_with_skill_read(db, vault, github) -> None:
    install(db, fetch(db, LINK, github))
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_read", {"name": "contract-review"})],
                      [("call", "skill_read", {"name": "contract-review", "file": "reference/terms.md"})],
                      [("call", "skill_read", {"name": "contract-review", "file": "../../athena-lite.db"})],
                      [("text", "Done.")]])
    events = run_turn(session.id, "Review this contract", fake)
    system = fake.requests[0]["body"]["messages"][0]["content"]
    assert "- contract-review: Checks a contract for risky terms" in system and "skill_read" in system
    names = {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}
    assert "skill_read" in names
    first = fake.requests[1]["body"]["messages"][-1]["content"]
    assert "# Contract review" in first and "- scripts/score.py" in first
    assert 'skill_files ["contract-review/scripts/score.py"]' in first
    assert "auto-renew" in fake.requests[2]["body"]["messages"][-1]["content"]
    assert "Give a file of the skill" in fake.requests[3]["body"]["messages"][-1]["content"]
    steps = [e["label"] for e in events if e["type"] == "step" and e["status"] == "done"]
    assert steps[:2] == ["Loaded the skill contract-review", "Read reference/terms.md of the skill contract-review"]


def test_skill_read_is_not_offered_without_skills_and_refuses_ones_that_are_off(db, vault, github) -> None:
    ctx = chat.tool_context(db, chat.create_session(db), web=False, mode="auto")
    assert "skill_read" not in {t["name"] for t in chattools.definitions(ctx)}
    install(db, fetch(db, LINK, github))
    skills.set_enabled(db, "contract-review", False)
    ctx = chat.tool_context(db, chat.create_session(db), web=False, mode="auto")
    assert ctx.skills == [] and "Skills you can use" not in chat.system_prompt(ctx)
    out = asyncio.run(chattools.run("skill_read", {"name": "contract-review"}, ctx))
    assert out.ok is False


def test_a_skill_script_runs_only_in_the_python_sandbox(db, vault, github) -> None:
    install(db, fetch(db, LINK, github))
    ctx = chat.tool_context(db, chat.create_session(db), web=False, mode="auto")
    code = "import runpy, sys\nopen('c.txt', 'w').write('This will auto-renew and auto-renew.')\nsys.argv = ['score.py', 'c.txt']\nrunpy.run_path('score.py')\n"
    out = asyncio.run(chattools.run("run_python", {"code": code, "skill_files": ["contract-review/scripts/score.py"]}, ctx))
    assert out.ok and "risk score: 2" in out.content
    assert chattools.decide("run_python", {"code": "1", "skill_files": ["contract-review/scripts/score.py"]}, ctx).action == "allow"
    bad = asyncio.run(chattools.run("run_python", {"code": "1", "skill_files": ["contract-review/../../../athena-lite.db"]}, ctx))
    assert bad.ok is False
    other = asyncio.run(chattools.run("run_python", {"code": "1", "skill_files": ["not-installed/x.py"]}, ctx))
    assert other.ok is False and "no skill called not-installed" in other.content


def test_an_agent_from_a_skill_follows_it(db, vault, github) -> None:
    install(db, fetch(db, LINK, github))
    agent = agents.from_skill(db, "contract-review")
    data = agents.to_dict(agent, services=agents.services(db))
    assert data["name"] == "Contract review" and data["description"].startswith("Checks a contract")
    assert data["abilities"]["skills"] and data["abilities"]["python"] and data["abilities"]["vault_read"]
    assert 'Follow the skill "contract-review"' in data["instructions"]
    assert data["template"] == "skill:contract-review"
    assert "Follows the skills you turned on" in data["uses"]
    fake = FakeModel([[("text", "Read it.")]])
    run = agentrun.start(db, agent.id, "Check the lease", transport=fake.transport)
    assert agentrun.wait(run.id, 20)
    assert "skill_read" in {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}
    assert "contract-review" in fake.requests[0]["body"]["messages"][0]["content"]
    with pytest.raises(NotFound):
        agents.from_skill(db, "no-such-skill")


def test_an_agent_without_the_skills_ability_gets_no_skills(db, vault, github) -> None:
    install(db, fetch(db, LINK, github))
    agent = agents.create(db, {"name": "Plain"})
    fake = FakeModel([[("text", "Hi.")]])
    run = agentrun.start(db, agent.id, "Hello", transport=fake.transport)
    assert agentrun.wait(run.id, 20)
    assert "skill_read" not in {t["function"]["name"] for t in fake.requests[0]["body"].get("tools") or []}
    assert "contract-review" not in fake.requests[0]["body"]["messages"][0]["content"]


def test_the_agent_library_lists_skills_for_from_a_skill(client, db, vault, github) -> None:
    install(db, fetch(db, LINK, github))
    library = client.get("/api/agents").json()
    assert library["skills"] == [{"name": "contract-review", "title": "Contract review",
                                  "description": skills.listing(db)[0]["description"]}]
    assert "connectionNames" not in library["services"]
    made = client.post("/api/agents", json={"fromSkill": "contract-review"}).json()["agent"]
    assert made["name"] == "Contract review"


def test_skill_changes_are_a_live_topic(db, tmp_path) -> None:
    from src import live

    live.reset()
    install(db, skills.from_folder(str(write_skill(tmp_path / "a"))))
    assert any("event: skills" in frame for _, frame in live._ring)


def test_staged_previews_expire(db, tmp_path, monkeypatch) -> None:
    staged = skills.stage(skills.from_folder(str(write_skill(tmp_path / "a"))))
    monkeypatch.setattr(skills, "STAGE_SECONDS", -1)
    skills.stage(skills.from_folder(str(tmp_path / "a")))
    with pytest.raises(BadRequest, match="too old"):
        skills.install(db, staged["token"])


def test_no_file_outside_the_skill_is_ever_written(db, env, monkeypatch) -> None:
    bundle = skills.Bundle(name="tidy-notes", description="d", files={"SKILL.md": SIMPLE, "../../escape.md": b"x"}, origin="t", source="t")
    with pytest.raises(BadRequest):
        install(db, bundle)
    assert not (env["data"] / "escape.md").exists() and not (env["data"].parent / "escape.md").exists()
    assert json.dumps(skills.listing(db)) == "[]"
    assert httpx  # the import is used by the stand-in transport


def test_a_link_planted_in_an_installed_skill_is_never_followed(db, env, tmp_path) -> None:
    install(db, skills.from_folder(str(write_skill(tmp_path / "a"))))
    folder = env["data"] / "skills" / "tidy-notes"
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    os.symlink(secret, folder / "planted.md")
    with pytest.raises(NotFound):
        skills.file_path("tidy-notes", "planted.md")
    assert "planted.md" not in [f["path"] for f in skills.read(db, "tidy-notes")["files"]]
    os.symlink(folder, env["data"] / "skills" / "linked-skill")
    assert [s["name"] for s in skills.listing(db)] == ["tidy-notes"]


# Installing from a link pasted in chat.

FOLDER = "https://github.com/example-owner/skills/tree/main/skills"


def ask_turn(session_id: str, text: str, fake: FakeModel, *, answer: bool, mode: str = "auto") -> list[dict]:
    async def go() -> list[dict]:
        events = []
        async for event in chat.run_turn(session_id, text, transport=fake.transport, mode=mode):
            events.append(event)
            if event["type"] == "confirm":
                assert chat.answer_confirm(event["id"], answer)
        return events

    return asyncio.run(go())


@pytest.fixture
def gh_chat(github, monkeypatch) -> fake_github.FakeGitHub:
    monkeypatch.setattr(skills, "TRANSPORT", github.transport)
    chattools._BROWSED.clear()
    return github


def test_browse_lists_every_skill_at_a_link_with_its_description(db, env, gh_chat) -> None:
    found = asyncio.run(skills.browse(db, FOLDER))
    assert found["repo"] == "example-owner/skills" and found["more"] == 0
    assert [(s["name"], s["files"], s["hasScripts"], s["installed"]) for s in found["skills"]] == [
        ("contract-review", 3, True, False), ("meeting-notes", 1, False, False)]
    assert found["skills"][0]["description"].startswith("Checks a contract for risky terms")
    assert found["skills"][0]["link"] == f"{FOLDER}/contract-review"
    one = asyncio.run(skills.browse(db, LINK))
    assert [s["name"] for s in one["skills"]] == ["contract-review"]


def test_chat_installs_the_skills_the_model_picked_after_one_ok(db, vault, gh_chat) -> None:
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "skill_browse", {"link": FOLDER})],
        [("call", "skill_install", {"link": FOLDER, "skills": [{"name": "contract-review", "why": "you review supplier contracts"},
                                                              {"name": "meeting-notes", "why": "for the weekly site meetings"}]})],
        [("call", "skill_read", {"name": "meeting-notes"})],
        [("text", "Both are installed.")],
    ])
    events = ask_turn(session.id, f"Install the skills from {FOLDER} that make sense for me", fake, answer=True)
    listing = fake.requests[1]["body"]["messages"][-1]["content"]
    assert "2 skills at example-owner/skills:" in listing
    assert "- contract-review: Checks a contract for risky terms" in listing and "has scripts" in listing
    [card] = [e for e in events if e["type"] == "confirm"]
    assert card["title"] == "Install 2 skills?" and card["tool"] == "skill_install"
    assert card["detail"].startswith("- contract-review: you review supplier contracts\n- meeting-notes: for the weekly site meetings\n\n"
                                     "From github.com/example-owner/skills/skills")
    assert "scripts run only in the Python sandbox" in card["detail"]
    assert sorted(p.name for p in skills.root().iterdir() if not p.name.startswith(".")) == ["contract-review", "meeting-notes"]
    assert {s["name"] for s in skills.enabled(db)} == {"contract-review", "meeting-notes"}
    done = [e["label"] for e in events if e["type"] == "step" and e["status"] == "done"]
    assert done[:2] == ["Found 2 skills at example-owner/skills", "Installed 2 skills"]
    assert "skill_read" in {t["function"]["name"] for t in fake.requests[2]["body"]["tools"]}, "a skill installed now can be read now"
    assert "Write: who came" in fake.requests[3]["body"]["messages"][-1]["content"]
    running = [e for e in events if e["type"] == "step" and e["status"] == "running"]
    assert running[0]["label"] == "Reading the skills at example-owner/skills" and running[0]["tool"] == "skill_browse"
    turn = chat.transcript(db, session.id)[1]
    assert [s["tool"] for s in turn["steps"]][:2] == ["skill_browse", "skill_install"]


def test_the_skills_in_the_instructions_are_current_after_an_install_in_the_same_answer(db, vault, gh_chat) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_install", {"link": LINK})], [("text", "Installed.")]])
    ask_turn(session.id, f"Install {LINK}", fake, answer=True)
    assert "contract-review" not in fake.requests[0]["body"]["messages"][0]["content"]
    after = fake.requests[1]["body"]["messages"][0]["content"]
    assert "1 skill installed." in after and "- contract-review: Checks a contract for risky terms" in after


def test_skill_list_shows_every_installed_skill_on_or_off(db, vault, gh_chat, github) -> None:
    ctx = chat.tool_context(db, chat.create_session(db), web=False, mode="auto")
    assert "skill_list" in {t["name"] for t in chattools.definitions(ctx)}, "offered with no skills installed too"
    assert asyncio.run(chattools.run("skill_list", {}, ctx)).content == "No skills are installed."
    install(db, fetch(db, LINK, github))
    install(db, skills.from_folder(str(write_skill(vault.parent / "tidy"))))
    skills.set_enabled(db, "tidy-notes", False)
    ctx = chat.tool_context(db, chat.create_session(db), web=False, mode="auto")
    system = chat.system_prompt(ctx)
    assert "2 skills installed, 1 of them turned off (not listed here). skill_list shows every installed skill" in system
    assert "- contract-review:" in system and "- tidy-notes:" not in system
    out = asyncio.run(chattools.run("skill_list", {}, ctx))
    assert out.content.startswith("2 skills installed, 1 turned off (the person can turn them on in Settings, Skills):")
    assert "- contract-review [on, from https://github.com/example-owner/skills" in out.content
    assert "- tidy-notes [turned off" in out.content and "Tidies a note." in out.content
    assert out.step == "Listed 2 skills"
    only = asyncio.run(chattools.run("skill_list", {"query": "contract"}, ctx))
    assert "contract-review" in only.content and "tidy-notes" not in only.content
    assert chat._running_label("skill_list", {}) == "Looking at the installed skills"


def test_past_the_listed_number_the_instructions_say_how_many_more(monkeypatch) -> None:
    monkeypatch.setattr(skills, "PROMPT_SKILLS", 2)
    many = [{"name": f"s{i}", "description": f"Skill {i}"} for i in range(5)]
    block = skills.prompt_block(many)
    assert block.startswith("5 skills installed; 3 more turned on than listed here. skill_list shows every installed skill")
    assert "- s1: Skill 1" in block and "- s2:" not in block
    assert skills.prompt_block([], off=2).startswith("2 skills installed, 2 of them turned off")
    assert skills.prompt_block([]) == ""


def test_a_link_to_one_skill_installs_it_without_naming_it(db, vault, gh_chat) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_install", {"link": LINK})], [("text", "Installed.")]])
    events = ask_turn(session.id, f"install this skill {LINK}", fake, answer=True)
    assert next(e for e in events if e["type"] == "confirm")["title"] == "Install the skill contract-review?"
    assert (skills.root() / "contract-review" / "SKILL.md").is_file()


def test_saying_no_installs_nothing(db, vault, gh_chat) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_install", {"link": LINK})], [("text", "Ok.")]])
    events = ask_turn(session.id, "install it", fake, answer=False)
    assert not (skills.root() / "contract-review").exists()
    assert any(e["type"] == "step" and e["status"] == "skipped" and e["tool"] == "skill_install" for e in events)


def test_a_skill_already_here_is_named_on_the_card_and_replaced(db, vault, gh_chat) -> None:
    install(db, fetch(db, LINK, gh_chat))
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_install", {"link": FOLDER, "skills": ["contract-review"]})], [("text", "Ok.")]])
    events = ask_turn(session.id, "reinstall it", fake, answer=True)
    assert "Replaces what you have: contract-review." in next(e for e in events if e["type"] == "confirm")["detail"]
    assert any(e["type"] == "step" and e["label"] == "Installed 1 skill" for e in events)


def test_a_name_not_at_the_link_and_too_many_at_once_are_refused(db, vault, gh_chat) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_install", {"link": FOLDER, "skills": ["meeting-notes", "made-up"]})], [("text", "Ok.")]])
    ask_turn(session.id, "go", fake, answer=True)
    result = fake.requests[1]["body"]["messages"][-1]["content"]
    assert "Installed and turned on: meeting-notes" in result and "- made-up: not at that link" in result
    decision = chattools.install_decision({"link": FOLDER, "skills": [f"s{n}" for n in range(21)]})
    assert decision.action == "deny" and "up to 20" in decision.detail
    assert chattools.install_decision({"link": "https://example.com/x"}).action == "deny"


def test_in_ask_first_reading_the_link_asks_too(db, vault, gh_chat) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "skill_browse", {"link": FOLDER})], [("text", "Ok.")]])
    events = ask_turn(session.id, "what is there?", fake, answer=False, mode="ask")
    assert next(e for e in events if e["type"] == "confirm")["title"] == "Read the skills at this link?"
    assert not any(e["type"] == "step" and e["status"] == "done" for e in events)


def test_agents_never_install_skills(db, vault, gh_chat) -> None:
    agent = agents.create(db, {"name": "Helper", "abilities": {"vault_read": True, "web": True, "skills": True}})
    fake = FakeModel([[("call", "skill_install", {"link": LINK})], [("text", "Could not.")]])
    run = agentrun.start(db, agent.id, "install a skill", transport=fake.transport)
    assert agentrun.wait(run.id, 20)
    names = {t["function"]["name"] for t in fake.requests[0]["body"].get("tools") or []}
    assert not names & {"skill_browse", "skill_install"}
    assert not (skills.root() / "contract-review").exists()
