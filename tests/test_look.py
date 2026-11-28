"""Looking at PDF pages and images (src/pageview.py, chattools `look_at`): the
pages with drawings named when a PDF is read, pictures sent to each kind of
model server, only the newest pictures sent again, and a model that cannot see."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from core.database import ChatMessage, get_pref, set_pref
from core.exceptions import BadRequest
from src import agentrun, agents, chat, office, pageview, providers
from tests.fakemodel import FakeModel

LOCAL = {"kind": "local", "provider": "lmstudio", "label": "LM Studio", "baseUrl": "http://127.0.0.1:1234/v1", "model": "local-model"}


def make_pdf(path: Path) -> Path:
    """Page 1: text only. Page 2: a title and a timeline drawn as 30 bars, no text for the dates."""
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    font_ref = writer._add_object(font)
    for content in (b"BT /F1 14 Tf 72 720 Td (Product roadmap 2026) Tj ET",
                    b"BT /F1 14 Tf 72 720 Td (Release timeline VM670 VM640) Tj ET 0 0.4 0.8 rg "
                    + b"".join(f"{72 + i * 15} 500 12 {20 + i * 3} re f ".encode() for i in range(30))):
        page = writer.add_blank_page(612, 792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})})
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


@pytest.fixture
def vault(env, db) -> Path:
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    make_pdf(folder / "plan.pdf")
    Image.new("RGBA", (2400, 1200), (20, 120, 200, 128)).save(folder / "chart.png")
    set_pref(db, "vaultPath", str(folder))
    set_pref(db, "model", LOCAL)
    db.commit()
    return folder


def run(session_id: str, text: str, fake: FakeModel, **kwargs: Any) -> list[dict]:
    async def go() -> list[dict]:
        return [e async for e in chat.run_turn(session_id, text, transport=fake.transport, **kwargs)]

    return asyncio.run(go())


def picture_parts(request: dict[str, Any]) -> list[dict[str, Any]]:
    return [part for m in request["body"]["messages"] if isinstance(m.get("content"), list) for part in m["content"]]


# ───────────────────────────── Pages and pictures ─────────────────────────────


def test_reading_a_pdf_names_the_pages_with_drawings(vault) -> None:
    read = office.read_file(vault / "plan.pdf", hints=True)
    assert read["meta"]["drawn_pages"] == [2]
    plain = office.read_file(vault / "plan.pdf")
    assert "drawn_pages" not in plain["meta"] and "look_at" not in plain["text"], "the search index does not need it"
    assert "Pages with drawings, charts or images: 2. Their text does not show what is drawn; look at a page with look_at" in read["text"]
    assert "Release timeline VM670 VM640" in read["text"]


def test_a_chart_in_a_form_counts_text_does_not(tmp_path) -> None:
    from pypdf import PdfReader

    path = make_pdf(tmp_path / "p.pdf")
    pages = PdfReader(str(path)).pages
    assert [pageview.drawn(p) for p in pages] == [False, True]
    assert pageview._paints(b"BT (S s f F B b) Tj ET <0F3B> Tj /F1 12 Tf") == 0, "letters in text and names are not shapes"
    assert pageview._paints(b"0 0 10 10 re f 1 1 m 2 2 l S 3 3 4 4 re B*") == 3


def test_pdfium_is_used_by_one_thread_at_a_time(vault) -> None:
    import threading

    order: list[str] = []
    real = pageview._render_pdf

    def slow(path, pages):
        order.append("in")
        result = real(path, pages)
        order.append("out")
        return result

    pageview._render_pdf = slow
    try:
        threads = [threading.Thread(target=pageview.render, args=(vault / "plan.pdf", "2")) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        pageview._render_pdf = real
    assert order == ["in", "out"] * 4, "never two renders at once"


def test_a_scan_says_to_look_at_its_pages(tmp_path) -> None:
    path = tmp_path / "scan.pdf"
    Image.new("RGB", (800, 1000), (250, 250, 250)).save(path, "PDF")
    read = office.read_file(path, hints=True)
    assert "no text layer" in read["text"] and "Look at its pages with look_at." in read["text"]
    assert pageview.drawn_pages(path) == [1]


def test_pages_render_as_pictures_no_bigger_than_the_limit(vault) -> None:
    pictures, count = pageview.render(vault / "plan.pdf", "2")
    assert count == 2 and len(pictures) == 1
    picture = pictures[0]
    assert picture["mime"] == "image/jpeg" and picture["label"] == "page 2 of plan.pdf" and picture["page"] == 2
    assert max(picture["width"], picture["height"]) == pageview.MAX_SIDE
    image = Image.open(io.BytesIO(base64.b64decode(picture["data"])))
    assert image.format == "JPEG"
    # Something was drawn: the page is not blank.
    low, high = image.convert("L").getextrema()
    assert high - low > 100


def test_an_image_file_is_one_picture_with_its_transparency_flattened(vault) -> None:
    pictures, count = pageview.render(vault / "chart.png")
    assert count == 1 and pictures[0]["label"] == "chart.png"
    assert (pictures[0]["width"], pictures[0]["height"]) == (1600, 800)


@pytest.mark.parametrize("raw, want", [(None, [1]), (2, [2]), ("1-2", [1, 2]), ("2, 1", [2, 1]), ([1, "2"], [1, 2])])
def test_page_numbers_are_read_in_every_form(raw: Any, want: list[int]) -> None:
    assert pageview.parse_pages(raw, 12) == want


@pytest.mark.parametrize("raw, words", [("13", "there is no page 13"), ("1-9", "up to 4 pages"), ("first", "Pages are numbers"), ("0", "no page 0")])
def test_page_numbers_that_cannot_be_shown_are_refused(raw: str, words: str) -> None:
    with pytest.raises(BadRequest, match=words):
        pageview.parse_pages(raw, 12)


# ───────────────────────────── In chat ─────────────────────────────


def test_the_model_looks_at_a_page_and_the_picture_follows_the_tool_result(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "read_file", {"path": "plan.pdf"})],
        [("call", "look_at", {"path": "plan.pdf", "pages": "2"})],
        [("text", "VM670 is released in October 2026.")],
    ])
    events = run(session.id, "When is VM670 released?", fake)
    assert "look_at" in {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}
    assert "look at those pages with look_at" in fake.requests[0]["body"]["messages"][0]["content"]
    messages = fake.requests[2]["body"]["messages"]
    assert messages[-2]["role"] == "tool" and messages[-2]["content"].startswith("Here is page 2 of plan.pdf (2 pages), as a picture.")
    last = messages[-1]
    assert last["role"] == "user" and last["content"][0] == {"type": "text", "text": "The pictures from the tool above: page 2 of plan.pdf."}
    assert last["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/")
    steps = [(e["status"], e["label"]) for e in events if e["type"] == "step" and e["tool"] == "look_at"]
    assert steps == [("running", "Looking at plan.pdf"), ("done", "Looked at page 2 of plan.pdf (2 pages)")]
    saved = db.query(ChatMessage).filter(ChatMessage.session_id == session.id, ChatMessage.role == "tool").all()
    assert all("base64" not in row.content and len(row.content) < 70_000 for row in saved), "pictures are never saved"
    # The next message does not send the picture again.
    fake2 = FakeModel([[("text", "Yes.")]])
    run(session.id, "Sure?", fake2)
    assert picture_parts(fake2.requests[0]) == []


def test_only_the_newest_pictures_are_sent_again(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([
        [("call", "look_at", {"path": "plan.pdf", "pages": "1"})],
        [("call", "look_at", {"path": "chart.png"})],
        [("text", "Done.")],
    ])
    run(session.id, "Look at both", fake)
    third = fake.requests[2]["body"]["messages"]
    assert [p["type"] for p in picture_parts(fake.requests[2])] == ["text", "image_url"]
    assert picture_parts(fake.requests[2])[0]["text"] == "The pictures from the tool above: chart.png."
    first_result = next(m for m in third if m["role"] == "tool")
    assert first_result["content"].endswith("(These pictures were shown in an earlier step.)")


def test_a_model_that_cannot_see_is_told_once_and_not_offered_look_at_again(db, vault) -> None:
    class Blind(FakeModel):
        def handler(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content or b"{}")
            if any(isinstance(m.get("content"), list) for m in body.get("messages", [])):
                self.requests.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
                return httpx.Response(400, text='{"error": "This model does not support image input"}')
            return super().handler(request)

    session = chat.create_session(db)
    fake = Blind([[("call", "look_at", {"path": "plan.pdf", "pages": "2"})], [("text", "unused")], [("text", "I could not see the drawing.")]])
    events = run(session.id, "When is VM670 released?", fake)
    notes = [e["text"] for e in events if e["type"] == "notice"]
    assert notes == ["local-model can't see images. Pick a model that can for drawings and charts."]
    retried = fake.requests[2]["body"]
    assert picture_parts(fake.requests[2]) == []
    assert "This model cannot see pictures, so they were not shown." in next(m for m in retried["messages"] if m["role"] == "tool")["content"]
    assert "look_at" not in {t["function"]["name"] for t in retried.get("tools") or []}
    assert "".join(e["text"] for e in events if e["type"] == "text") == "I could not see the drawing."
    db.expire_all()
    assert get_pref(db, "noVision") == ["http://127.0.0.1:1234/v1 local-model"]
    fake2 = FakeModel([[("text", "Ok.")]])
    run(session.id, "And VM640?", fake2)
    assert "look_at" not in {t["function"]["name"] for t in fake2.requests[0]["body"]["tools"]}
    assert chat.transcript(db, session.id)[1]["notices"] == notes


def test_an_attached_image_points_the_model_to_look_at(db, vault) -> None:
    session = chat.create_session(db)
    fake = FakeModel([[("text", "Ok.")]])
    run(session.id, "What does this show?", fake, attachments=[{"path": str(vault / "chart.png"), "name": "chart.png", "display": "Vault/chart.png"}])
    user = fake.requests[0]["body"]["messages"][-1]["content"]
    assert f"(An image. To see it, use look_at with the path {vault / 'chart.png'}.)" in user


def test_agents_that_read_the_vault_can_look(db, vault) -> None:
    agent = agents.create(db, {"name": "Reader", "abilities": {"vault_read": True}})
    fake = FakeModel([[("text", "Ok.")]])
    run_ = agentrun.start(db, agent.id, "Check the plan", transport=fake.transport)
    assert agentrun.wait(run_.id, 20)
    assert "look_at" in {t["function"]["name"] for t in fake.requests[0]["body"]["tools"]}


def test_look_at_refuses_other_files_and_missing_ones(db, vault) -> None:
    (vault / "notes.md").write_text("# Notes", encoding="utf-8")
    session = chat.create_session(db)
    fake = FakeModel([[("call", "look_at", {"path": "notes.md"})], [("call", "look_at", {"path": "gone.pdf"})], [("text", "Ok.")]])
    run(session.id, "look", fake)
    assert "look_at shows PDF pages and images" in fake.requests[1]["body"]["messages"][-1]["content"]
    assert "There is no file at" in fake.requests[2]["body"]["messages"][-1]["content"]


# ───────────────────────────── Each kind of server ─────────────────────────────

PICTURE = {"mime": "image/jpeg", "data": "QUJD", "label": "page 2 of plan.pdf"}
HISTORY = [
    {"role": "system", "content": "Be brief."},
    {"role": "user", "content": "When?"},
    {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "look_at", "arguments": {"path": "plan.pdf"}},
                                                        {"id": "c2", "name": "read_file", "arguments": {"path": "x.md"}}]},
    {"role": "tool", "content": "Here is page 2.", "tool_call_id": "c1", "name": "look_at", "images": [PICTURE]},
    {"role": "tool", "content": "text of x", "tool_call_id": "c2", "name": "read_file"},
]


def test_openai_servers_get_the_pictures_after_all_the_tool_results() -> None:
    wire = providers.openai_messages(HISTORY)
    assert [m["role"] for m in wire] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert wire[-1]["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}


def test_anthropic_gets_the_pictures_inside_the_tool_result() -> None:
    _system, wire = providers.anthropic_messages(HISTORY)
    result = wire[-1]["content"][0]
    assert result["type"] == "tool_result" and result["content"][0] == {"type": "text", "text": "Here is page 2."}
    assert result["content"][1] == {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}}


def test_ollama_gets_the_pictures_in_its_images_field() -> None:
    wire = providers.ollama_messages(HISTORY)
    assert [m["role"] for m in wire] == ["system", "user", "assistant", "tool", "tool", "user"]
    assert wire[-1]["images"] == ["QUJD"] and wire[-1]["content"] == "The pictures from the tool above: page 2 of plan.pdf."


def test_a_refused_picture_is_its_own_error() -> None:
    target = providers.Target(provider="lmstudio", base_url="http://127.0.0.1:1234/v1", model="m")
    for body in ("image input is not supported - hint: provide the mmproj", "m is not a multimodal model", "Model does not support images"):
        assert isinstance(providers._error_from(400, body, target), providers.ImagesUnsupported)
    assert not isinstance(providers._error_from(400, "context length exceeded", target), providers.ImagesUnsupported)
