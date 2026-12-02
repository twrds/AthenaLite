"""web_download: a file from a link saved in the Vault, in chats with the web on
and in agents with "Download files" on (src/chattools.py, src/reader.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.database import AgentRun, set_pref
from core.egress import Guard
from core.exceptions import BadRequest, EgressDenied, NetworkFailure
from src import agentrun, agents, chat, chattools, claudeserver, helpers, reader, toolareas
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
BOOK = b"PK\x03\x04 a workbook " * 150
LINK = "https://grist.example.com/api/docs/abc/download/xlsx?auth=short-lived"


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Campaigns").mkdir()
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


class Files:
    """A file server for the tools' own requests: the address decides the answer."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        path = request.url.path
        if path.endswith("/download/xlsx"):
            return httpx.Response(200, content=BOOK, headers={
                "content-type": XLSX, "content-disposition": "attachment; filename*=UTF-8''Campaign%20Planner.xlsx"})
        if path.endswith("/report.pdf"):
            return httpx.Response(200, content=b"%PDF-1.7 report", headers={"content-type": "application/pdf"})
        if path.endswith("/expired"):
            return httpx.Response(200, content=b"<html><body>Sign in</body></html>", headers={"content-type": "text/html"})
        if path.endswith("/big"):
            return httpx.Response(200, content=b"x" * 5_000, headers={"content-type": "application/octet-stream"})
        return httpx.Response(404, text="Not found")


@pytest.fixture
def files(monkeypatch) -> Files:
    server = Files()
    real = reader.make_client
    monkeypatch.setattr(reader, "make_client", lambda transport=None: real(transport or httpx.MockTransport(server.handler)))
    return server


def run(session_id: str, text: str, fake: FakeModel, *, answer: bool | None = None, **kwargs: Any) -> list[dict]:
    async def go() -> list[dict]:
        events = []
        async for event in chat.run_turn(session_id, text, transport=fake.transport, **kwargs):
            events.append(event)
            if event["type"] == "confirm" and answer is not None:
                assert chat.answer_confirm(event["id"], answer)
        return events

    return asyncio.run(go())


def names(request: dict[str, Any]) -> set[str]:
    return {t["function"]["name"] for t in request["body"].get("tools") or []}


def result_of(fake: FakeModel) -> str:
    return fake.requests[-1]["body"]["messages"][-1]["content"].replace("\\", "/")


def download(path: str, url: str = LINK) -> FakeModel:
    return FakeModel([[("call", "web_download", {"url": url, "path": path})], [("text", "Saved it.")]])


# Fetching.


def test_a_file_is_fetched_with_the_name_the_server_gives() -> None:
    server = Files()
    fetched = asyncio.run(reader.fetch_file(LINK, transport=httpx.MockTransport(server.handler)))
    assert fetched.body == BOOK and fetched.mime == XLSX
    assert reader.file_name(fetched) == "Campaign Planner.xlsx"
    pdf = asyncio.run(reader.fetch_file("https://files.example.com/docs/report.pdf", transport=httpx.MockTransport(server.handler)))
    assert reader.file_name(pdf) == "report.pdf"


def test_a_file_over_the_limit_an_error_and_a_blocked_address_are_refused() -> None:
    transport = httpx.MockTransport(Files().handler)
    with pytest.raises(BadRequest, match="bigger than"):
        asyncio.run(reader.fetch_file("https://files.example.com/big", max_bytes=1024 * 1024 // 512, transport=transport))
    with pytest.raises(NetworkFailure, match="HTTP 404"):
        asyncio.run(reader.fetch_file("https://files.example.com/missing.csv", transport=transport))
    with pytest.raises(EgressDenied):
        asyncio.run(reader.fetch_file("http://169.254.169.254/latest/meta-data", guard=Guard(), transport=transport))


# In a chat.


def test_the_downloads_area_opens_when_the_message_asks_and_saves_the_file(db, vault, files) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Hi.")]])
    run(session.id, "Hello", fake)
    assert "web_download" not in names(fake.requests[0])
    assert "downloads (save a file from a link in the Vault)" in str(fake.requests[0]["body"]["tools"])

    fake = download("Campaigns/planner.xlsx")
    events = run(session.id, "Download the Campaign Planner from Grist as an Excel file", fake)
    assert "web_download" in names(fake.requests[0])
    assert (vault / "Campaigns" / "planner.xlsx").read_bytes() == BOOK
    assert files.asked == [LINK]
    assert result_of(fake) == "Saved Vault/Campaigns/planner.xlsx (2 KB) from grist.example.com. Read it with read_file."
    steps = [e for e in events if e["type"] == "step" and e.get("tool") == "web_download"]
    assert [(s["status"], s["label"].replace("\\", "/")) for s in steps] == [
        ("running", "Downloading planner.xlsx"), ("done", "Downloaded Vault/Campaigns/planner.xlsx from grist.example.com")]
    cards = [f for e in events if e["type"] == "files" for f in e["files"]]
    assert [(c["name"], c["action"], c["summary"]) for c in cards] == [("planner.xlsx", "created", "2 KB from grist.example.com")]


def test_a_folder_keeps_the_servers_name_and_a_taken_name_gets_a_number(db, vault, files) -> None:
    (vault / "Campaigns" / "Campaign Planner.xlsx").write_bytes(b"older")
    session = chat.create_session(db)
    run(session.id, "Download it", download("Campaigns/"))
    assert (vault / "Campaigns" / "Campaign Planner 2.xlsx").read_bytes() == BOOK
    assert (vault / "Campaigns" / "Campaign Planner.xlsx").read_bytes() == b"older"


def test_programs_and_web_pages_are_not_saved(db, vault, files) -> None:
    session = chat.create_session(db)
    fake = download("Tools/setup.exe", url="https://files.example.com/setup.exe")
    run(session.id, "Download it", fake)
    assert "setup.exe was not downloaded: programs, scripts, web pages and Office files with macros" in result_of(fake)
    assert files.asked == [] and not (vault / "Tools").exists()

    fake = download("Campaigns/planner.xlsx", url="https://grist.example.com/expired")
    run(session.id, "Download it", fake)
    assert result_of(fake).endswith("The link gave a web page, not a file: it may need signing in, or have run out. "
                                    "Nothing was saved to Vault/Campaigns/planner.xlsx.")
    assert not (vault / "Campaigns" / "planner.xlsx").exists()


def test_ask_mode_asks_before_downloading(db, vault, files) -> None:
    session = chat.create_session(db)
    events = run(session.id, "Download it", download("Campaigns/planner.xlsx"), mode="ask", answer=False)
    confirm = next(e for e in events if e["type"] == "confirm")
    assert confirm["title"].replace("\\", "/") == "Download a file to Vault/Campaigns/planner.xlsx?"
    assert confirm["detail"] == LINK
    assert files.asked == [] and not (vault / "Campaigns" / "planner.xlsx").exists()


def test_with_the_web_off_a_chat_cannot_download(db, vault, files) -> None:
    session = chat.create_session(db)
    fake = download("Campaigns/planner.xlsx")
    run(session.id, "Download it from this link", fake, web=False)
    assert "web_download" not in names(fake.requests[0])
    assert "Downloading is off here." in result_of(fake)
    assert files.asked == []
    ctx = chattools.ToolContext(vault=vault, web=False)
    assert "downloads" not in toolareas.available(ctx)


def test_a_page_that_is_a_file_points_to_web_download(db, vault, files) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("call", "web_fetch", {"url": "https://files.example.com/docs/report.pdf"})], [("text", "Ok.")]])
    run(session.id, "Read this", fake)
    assert result_of(fake) == ("This page is application/pdf, which cannot be read as text. To use it, save it with web_download, "
                               "then read it with read_file.")


def test_run_python_says_to_download_first() -> None:
    assert "No web access (save a file at a link with web_download)." in chattools.TOOLS["run_python"]["description"]


# In agents.


def test_web_brings_download_with_it_and_download_stands_on_its_own() -> None:
    assert agents.clean_abilities({"web": True})["download"] is True
    assert agents.clean_abilities({"download": True})["web"] is False
    both = agents.tools_for({"web": True, "vault_write": True})
    assert {"web_search", "web_fetch", "web_download"} <= set(both)
    alone = agents.tools_for({"download": True, "vault_write": True})
    assert "web_download" in alone and "web_search" not in alone and "web_fetch" not in alone
    # Saving needs somewhere to write.
    assert "web_download" not in agents.tools_for({"download": True, "vault_read": True})
    assert "web_download" not in agents.tools_for({"web": True, "vault_read": True})


def test_the_library_says_what_download_does(db) -> None:
    alone = agents.create(db, {"name": "Fetcher", "abilities": {"download": True, "vault_write": True}})
    assert "Downloads files from links into the Vault, such as a link a connection gives it" in agents.uses(alone)
    nowhere = agents.create(db, {"name": "Reader", "abilities": {"download": True}})
    assert "Downloads need Write in the Vault or a folder" in agents.uses(nowhere)
    web = agents.create(db, {"name": "Researcher", "abilities": {"web": True}})
    assert agents.uses(web) == ["Searches the web, reads pages and downloads files"]


def test_an_agent_with_only_download_on_downloads_but_does_not_search(db, vault, files) -> None:
    agent = agents.create(db, {"name": "Fetcher", "abilities": {"download": True, "vault_write": True}})
    fake = FakeModel([[("call", "web_search", {"query": "campaign planner"})],
                      [("call", "web_download", {"url": LINK, "path": "Campaigns/planner.xlsx"})], [("text", "Saved it.")]])
    run = agentrun.start(db, agent.id, "Download the planner", transport=fake.transport)
    assert agentrun.wait(run.id, 20)
    db.expire_all()
    assert db.get(AgentRun, run.id).status == "done"
    offered = names(fake.requests[0])
    assert "web_download" in offered and "web_search" not in offered and "web_fetch" not in offered
    assert "This agent may not use web_search." in fake.requests[1]["body"]["messages"][-1]["content"]
    assert (vault / "Campaigns" / "planner.xlsx").read_bytes() == BOOK


def test_a_helper_gets_download_from_its_agent() -> None:
    parent = chattools.ToolContext(vault=None, web=False, download=True)
    child = chattools.ToolContext(vault=None)
    helpers.shaper(parent, None)(child)
    assert child.web is False and child.download is True


def test_claude_desktop_can_set_download() -> None:
    schema = claudeserver._abilities_schema()
    assert schema["properties"]["download"]["description"].startswith("Downloads files from links into the Vault")
