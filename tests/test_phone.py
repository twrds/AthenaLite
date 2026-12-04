"""The phone (0.7.0): the page can be added to a home screen, files can be uploaded into
the Vault from a phone, and app pages are checked for a narrow screen, with a
"Fits a phone" mark in Apps and a note to the model when a page does not fit."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from core.database import set_pref
from src import apppage, apps, chattools

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    (folder / "Inbox").mkdir()
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder.resolve()


# ─────────────────────────── Home screen ───────────────────────────


def test_the_page_can_be_added_to_a_home_screen(client) -> None:
    res = client.get("/manifest.webmanifest")
    assert res.status_code == 200 and res.headers["content-type"].startswith("application/manifest+json")
    data = res.json()
    assert data["display"] == "standalone" and data["start_url"] == "/#/chat" and data["scope"] == "/"
    assert data["name"] == "Project Athena"
    for item in data["icons"]:
        assert client.get(item["src"]).status_code == 200, item["src"]


# ─────────────────────────── Upload from a phone ───────────────────────────


def test_a_file_is_uploaded_into_a_vault_folder_and_never_replaces_one(client, vault) -> None:
    first = client.post("/api/vault/upload?folder=Inbox", files={"file": ("receipt.jpg", b"one", "image/jpeg")})
    assert first.status_code == 200, first.text
    assert first.json() == {"path": "Inbox/receipt.jpg", "name": "receipt.jpg", "size": 3}
    again = client.post("/api/vault/upload?folder=Inbox", files={"file": ("receipt.jpg", b"two!", "image/jpeg")})
    assert again.json()["path"] == "Inbox/receipt 2.jpg"
    assert (vault / "Inbox" / "receipt.jpg").read_bytes() == b"one"
    assert (vault / "Inbox" / "receipt 2.jpg").read_bytes() == b"two!"
    top = client.post("/api/vault/upload", files={"file": ("a:b?.txt", b"x", "text/plain")})
    assert top.json()["path"] == "a_b_.txt"


@pytest.mark.parametrize("folder", ["../outside", ".obsidian", "No such folder"])
def test_an_upload_stays_in_the_vault(client, vault, folder) -> None:
    res = client.post(f"/api/vault/upload?folder={folder}", files={"file": ("x.txt", b"x", "text/plain")})
    assert res.status_code >= 400
    assert not (vault.parent / "outside").exists()
    assert not (vault / ".obsidian" / "x.txt").exists()


def test_an_upload_over_the_limit_is_refused_and_not_kept(client, vault, monkeypatch) -> None:
    from routes import vault_routes

    monkeypatch.setattr(vault_routes, "UPLOAD_LIMIT", 10)
    res = client.post("/api/vault/upload?folder=Inbox", files={"file": ("big.bin", b"x" * 11, "application/octet-stream")})
    assert res.status_code == 400 and "50 MB" in res.json()["error"]["message"]
    assert not (vault / "Inbox" / "big.bin").exists()


# ─────────────────────────── App pages on a phone ───────────────────────────

FITS = """<main class="app"><header class="app-head"><div><h1>Books</h1></div></header>
<div class="cols"><section class="card"><div class="table-wrap"><table class="table"><tr><td>Dune</td></tr></table></div></section></div></main>
<style>.side { max-width: 900px; } .x:hover { background: var(--hover); } @media (min-width: 900px) { .wide { width: 1200px; } }
.g { grid-template-columns: repeat(auto-fit, minmax(min(240px, 100%), 1fr)); }</style>
<script>athena.onData(function () { h("div", { style: { width: "320px", maxWidth: "1200px" } }); });</script>"""


@pytest.mark.parametrize("kind", ["dashboard", "tasks", "notes", "tracker", "docs"])
def test_the_templates_fit_a_phone(kind) -> None:
    assert apppage.phone_check(apppage.template(kind)) == []


def test_a_page_that_fits_has_nothing_to_fix() -> None:
    assert apppage.phone_check(FITS) == []
    assert apppage.phone_check("") == [] and apppage.phone_check(apppage.empty_page("Soon")) == []


@pytest.mark.parametrize("page, says", [
    ('<main class="app" style="width: 960px"></main><script></script>', "A fixed width wider than a phone (width: 960px)"),
    ("<main></main><style>.board { min-width: 1100px }</style><script></script>", "(min-width: 1100px)"),
    ('<main></main><script>h("div", { style: { minWidth: "640px" } });</script>', "(min-width: 640px)"),
    ("<main></main><style>.g { grid-template-columns: 280px 280px 1fr }</style><script></script>", "Grid columns with fixed widths"),
    ("<main></main><style>.g { grid-template-columns: repeat(3, 200px) }</style><script></script>", "Grid columns with fixed widths"),
    ("<main></main><style>.row:hover .actions { opacity: 1 }</style><script></script>", "only shows on hover"),
    ("<main></main><style>.row:hover .menu { display: flex }</style><script></script>", "only shows on hover"),
    ("<main><table><tr><td>1</td></tr></table></main><script></script>", "A table with no table-wrap"),
    ('<main></main><script>document.body.appendChild(h("table", null));</script>', "A table with no table-wrap"),
])
def test_what_breaks_a_page_on_a_phone_is_named(page, says) -> None:
    found = apppage.phone_check(page)
    assert len(found) == 1 and says in found[0], found


def test_hover_rules_for_a_mouse_only_and_small_widths_pass() -> None:
    page = ("<main></main><style>@media (hover: hover) { .row:hover .actions { opacity: 1 } } .row:hover { opacity: .8 }"
            " .narrow { width: 400px } .g { grid-template-columns: 120px 1fr }</style><script></script>")
    assert apppage.phone_check(page) == []


def test_apps_carry_the_fits_a_phone_mark(vault) -> None:
    apps.create_app(vault, "Books", "tracker", FITS)
    apps.create_app(vault, "Board", "custom", "<main class=\"app\" style=\"width: 1400px\"><p>Wide</p></main>\n<script>athena.onData(function () {});</script>")
    marks = {a["id"]: a["fitsPhone"] for a in apps.list_apps(vault)}
    assert marks == {"Books": True, "Board": False}
    assert apps.get_app(vault, "Board")["fitsPhone"] is False


def test_saving_a_page_tells_the_model_what_to_fix_for_a_phone(vault) -> None:
    ctx = chattools.ToolContext(vault=vault, mode="auto", turn="t1")
    run = lambda name, args: asyncio.run(chattools.run(name, args, ctx))  # noqa: E731
    made = run("app_create", {"name": "Board", "kind": "custom",
                              "page": "<main class=\"app\"><div class=\"lane\"></div></main><style>.lane { width: 900px }</style>\n<script>athena.onData(function () {});</script>"})
    assert made.ok and "On a phone: A fixed width wider than a phone (width: 900px)." in made.content
    assert made.content.endswith("Fix with app_page_edit.")
    fixed = run("app_page_edit", {"app": "Board", "edits": [{"find": "width: 900px", "replace": "max-width: 900px"}]})
    assert fixed.ok and "On a phone" not in fixed.content
    wrote = run("app_page_write", {"app": "Board", "page": "<main class=\"app\"><table><tr><td>1</td></tr></table></main>\n<script>athena.onData(function () {});</script>"})
    assert wrote.ok and "On a phone: A table with no table-wrap" in wrote.content


def test_the_guide_has_a_section_for_phones() -> None:
    guide = Path(apppage.ROOT / "src" / "prompts" / "apps.md").read_text(encoding="utf-8")
    section = guide.split("# On a phone", 1)[1].split("\n# ", 1)[0]
    for words in ("360 px", "max-width", "no hover", "table-wrap", "16 px", "app_page_edit"):
        assert words in section, words
    assert "`cols`" in guide and "`table-wrap`" in guide


def test_the_kit_has_the_phone_classes() -> None:
    css = apppage.KIT_CSS.read_text(encoding="utf-8")
    assert ".app-content .cols {" in css and ".app-content .table-wrap {" in css
    phone = css.split("@media (max-width: 600px)", 1)[1]
    assert "height: 44px" in phone and "font-size: 16px" in phone
    # The phone rules come last, so they win over the rules for wider screens.
    assert css.rstrip().endswith("}") and css.index("@media (max-width: 600px)") > css.index(".app-content .input {")


# ─────────────────────────── Home on a phone: recent work (docs/PLAN-mobile.md) ───────────────────────────


def test_home_shows_nothing_on_a_new_install(client, vault) -> None:
    assert client.get("/api/recent").json() == {"items": []}


def test_home_shows_the_latest_chat_run_and_app_newest_first(client, db, vault) -> None:
    import time

    from core.database import AgentRun, WorkflowRun
    from src import chat

    now = int(time.time() * 1000)
    talk = chat.create_session(db, "Trip plan")
    talk.updated_at = now - 60_000
    db.add(AgentRun(agent_id="a1", agent_name="Reader", session_id="s-agent", status="done", created_at=now - 5_000, ended_at=now + 5_000))
    # A step of a workflow shows as its workflow, never on its own.
    db.add(AgentRun(agent_id="a2", agent_name="Step", session_id="s-step", status="done", created_at=now, ended_at=now + 9_000, workflow_run_id="w0"))
    db.add(AgentRun(agent_id="a3", agent_name="Busy", status="working", created_at=now + 1_000))
    db.commit()
    apps.create_app(vault, "Books", "tracker", FITS)
    items = client.get("/api/recent").json()["items"]
    assert [i["kind"] for i in items] == ["run", "app", "chat"]
    assert items[0] == {"kind": "run", "runKind": "agent", "name": "Reader", "status": "done", "at": now + 5_000, "href": "#/chat/s-agent"}
    assert items[1]["title"] == "Books" and items[1]["href"] == "#/apps/Books"
    assert items[2] == {"kind": "chat", "title": "Trip plan", "at": now - 60_000, "running": False, "href": f"#/chat/{talk.id}"}

    # A later workflow run opens its answer in the Vault, or its folder before there is one.
    folder = "Workflows/Weekly digest/2026-12-04 0900"
    db.add(WorkflowRun(workflow_id="w1", workflow_name="Weekly digest", status="needs_you", folder=folder, created_at=now + 20_000))
    db.commit()
    run = client.get("/api/recent").json()["items"][0]
    assert run["runKind"] == "workflow" and run["status"] == "needs_you"
    assert run["href"] == "#/vault/Workflows/Weekly%20digest/2026-12-04%200900"
    (vault / folder).mkdir(parents=True)
    (vault / folder / "Answer.md").write_text("Done.", encoding="utf-8")
    assert client.get("/api/recent").json()["items"][0]["href"] == "#/vault/Workflows/Weekly%20digest/2026-12-04%200900/Answer.md"


def test_home_still_shows_chats_without_a_vault(client, db, env) -> None:
    from src import chat

    chat.create_session(db, "Hello")
    db.commit()
    assert [i["kind"] for i in client.get("/api/recent").json()["items"]] == ["chat"]


def test_the_session_names_the_computer(client, monkeypatch) -> None:
    import socket
    import sys

    from src import remote

    assert isinstance(client.get("/api/session").json()["computer"], str)
    monkeypatch.setattr(remote, "_computer", None)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(socket, "gethostname", lambda: "mini.example.lan")
    assert remote.computer_name() == "mini"
    monkeypatch.setattr(socket, "gethostname", lambda: "other")
    assert remote.computer_name() == "mini", "read once"


# ─────────────────────────── Where an app fits (docs/PLAN-mobile.md, stage 3) ───────────────────────────


@pytest.mark.parametrize("page, fit", [
    (FITS, "fits"),
    ("", "fits"),
    ('<main class="app" style="width: 960px"></main><script></script>', "no"),
    ("<main></main><style>.g { grid-template-columns: repeat(3, 200px) }</style><script></script>", "no"),
    ("<main></main><style>.row:hover .actions { opacity: 1 }</style><script></script>", "maybe"),
    ("<main><table><tr><td>1</td></tr></table></main><script></script>", "maybe"),
    ("<main><table></table></main><style>.board { min-width: 1100px }</style><script></script>", "no"),
])
def test_a_page_fits_a_phone_may_fit_or_does_not(page, fit) -> None:
    assert apppage.phone_fit(page) == fit


@pytest.mark.parametrize("page, fits", [
    (FITS, True),
    ("<main class=\"app\"></main><style>main.app { max-width: 420px; margin: 0 auto }</style><script></script>", False),
    ("<style>.app { max-width: 480px }</style><main class=\"app\"></main><script></script>", False),
    ('<main class="app" style="max-width: 390px"></main><script></script>', False),
    ("<style>.app { max-width: 1100px }</style><main class=\"app\"></main><script></script>", True),
    ("<style>.card { max-width: 300px } .app-head { max-width: 320px }</style><main class=\"app\"></main><script></script>", True),
])
def test_only_a_page_written_for_a_phone_does_not_fit_a_computer(page, fits) -> None:
    assert apppage.fits_computer(page) is fits


@pytest.mark.parametrize("kind", ["dashboard", "tasks", "notes", "tracker", "docs"])
def test_the_templates_fit_a_computer_and_a_phone(kind) -> None:
    page = apppage.template(kind)
    assert apppage.fits_computer(page) and apppage.phone_fit(page) == "fits"


def test_apps_say_where_they_fit(vault) -> None:
    apps.create_app(vault, "Books", "tracker", FITS)
    apps.create_app(vault, "Board", "custom", "<main class=\"app\" style=\"width: 1400px\"><p>Wide</p></main>\n<script>athena.onData(function () {});</script>")
    apps.create_app(vault, "Rows", "custom", "<main class=\"app\"><style>.r:hover .x { display: block }</style></main>\n<script>athena.onData(function () {});</script>")
    apps.create_app(vault, "Habits", "custom", "<style>main.app { max-width: 420px }</style><main class=\"app\"></main>\n<script>athena.onData(function () {});</script>")
    fits = {a["id"]: (a["fits"], a["fitsPhone"]) for a in apps.list_apps(vault)}
    assert fits == {
        "Books": ({"computer": True, "phone": "fits"}, True),
        "Board": ({"computer": True, "phone": "no"}, False),
        "Rows": ({"computer": True, "phone": "maybe"}, False),
        "Habits": ({"computer": False, "phone": "fits"}, True),
    }
    assert apps.get_app(vault, "Rows")["fits"] == {"computer": True, "phone": "maybe"}
