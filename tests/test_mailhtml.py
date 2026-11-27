"""The mail sanitiser (what comes in) and the compose cleaner (what goes out)."""

from __future__ import annotations

import base64
import json

import pytest

from core.exceptions import BadRequest
from src import mailcompose, mailhtml


def _walk(nodes):
    for node in nodes:
        yield node
        if isinstance(node, dict):
            yield from _walk(node.get("c") or [])


def _tags(tree) -> list[str]:
    return [n["t"] for n in _walk(tree["nodes"]) if isinstance(n, dict)]


def _text(tree) -> str:
    return "".join(n for n in _walk(tree["nodes"]) if isinstance(n, str))


HOSTILE = """<html><head><style>body{background:url(https://t.example/x.png)}</style>
<script>steal()</script><meta http-equiv="refresh" content="0;url=https://t.example"></head>
<body onload="steal()"><div onclick="steal()" style="color: red; position: fixed; background: url(https://t.example/a)">Hello</div>
<form action="https://t.example/f"><input name="password"><button>Go</button></form>
<iframe src="https://t.example/frame"></iframe><svg><script>x()</script></svg>
<a href="javascript:steal()">bad link</a> <a href="https://shop.example/a?b=1">good link</a> <a href="//cdn.example/p">relative</a>
<a href="mailto:hello@shop.example">mail</a> <a href="data:text/html,hi">data link</a>
<img src="https://img.example/hero.jpg" width="600" height="300" alt="Hero">
<img src="https://img.example/open/abc.gif" width="1" height="1">
<img src="https://img.example/spacer.gif" style="display:none">
<img src="cid:logo@x.example" alt="Logo"><img src="cid:missing@x.example">
<foo>unknown tags keep their words</foo></body></html>"""


def test_scripts_handlers_forms_and_frames_are_gone() -> None:
    tree = mailhtml.sanitise(HOSTILE, inline={"logo@x.example": 0})
    tags = set(_tags(tree))
    assert not tags & {"script", "style", "form", "input", "button", "iframe", "svg", "meta", "head", "html", "body", "foo"}
    dumped = json.dumps(tree)
    assert "steal" not in dumped and "onclick" not in dumped and "onload" not in dumped and "url(" not in dumped
    assert "position" not in dumped
    assert "Hello" in _text(tree) and "unknown tags keep their words" in _text(tree)


def test_links_are_made_safe() -> None:
    tree = mailhtml.sanitise(HOSTILE)
    hrefs = [n["a"]["href"] for n in _walk(tree["nodes"]) if isinstance(n, dict) and n["t"] == "a"]
    assert hrefs == ["https://shop.example/a?b=1", "https://cdn.example/p", "mailto:hello@shop.example"]
    assert "bad link" in _text(tree) and "data link" in _text(tree), "a refused link keeps its words"


def test_remote_images_go_behind_the_proxy_and_pixels_are_dropped() -> None:
    tree = mailhtml.sanitise(HOSTILE, inline={"logo@x.example": 0})
    images = [n["a"] for n in _walk(tree["nodes"]) if isinstance(n, dict) and n["t"] == "img"]
    assert {"data-remote": "0", "width": "600", "height": "300", "alt": "Hero"}.items() <= images[0].items()
    assert "src" not in images[0], "no remote address reaches the page"
    assert tree["remote"] == ["https://img.example/hero.jpg"]
    assert tree["blocked"] == 1 and tree["pixels"] == 2
    assert images[1] == {"alt": "Logo", "data-inline": "0"}
    assert len(images) == 2, "a cid: image that did not arrive is dropped"


def test_a_light_background_gets_dark_text() -> None:
    tree = mailhtml.sanitise('<td bgcolor="#ffffff">x</td><div style="background-color: #111">y</div>')
    styles = [n.get("a", {}).get("style", "") for n in _walk(tree["nodes"]) if isinstance(n, dict)]
    assert any("color: #16161a" in s for s in styles) and any("color: #f2f2f5" in s for s in styles)


def test_deep_and_huge_markup_is_capped() -> None:
    deep = mailhtml.sanitise("<div>" * 500 + "x" + "</div>" * 500)
    assert deep["truncated"]
    many = mailhtml.sanitise("<p>x</p>" * (mailhtml.MAX_NODES + 50))
    assert many["truncated"]


def test_compose_cleaning_keeps_formatting_and_writes_a_text_twin() -> None:
    cleaned = mailcompose.clean(
        '<p class="x" onclick="a()" style="color: red; position: absolute">Hi <b>Lena</b></p>'
        '<ul><li>one</li><li>two</li></ul><a href="https://shop.example/a">the shop</a>'
        '<script>bad()</script><section>kept words</section>'
        '<img src="https://img.example/track.png" width="40" height="40">'
        '<img src="https://img.example/open/p.gif" width="1" height="1">'
    )
    html = cleaned["html"]
    assert '<p style="color: red">Hi <b>Lena</b></p>' in html
    assert "<ul><li>one</li><li>two</li></ul>" in html and "kept words" in html
    assert "script" not in html and "onclick" not in html and "class=" not in html and "img.example" not in html
    assert cleaned["droppedImages"] == 2
    assert "- one" in cleaned["text"] and "the shop <https://shop.example/a>" in cleaned["text"]


def test_compose_inline_images_become_cid_parts() -> None:
    cleaned = mailcompose.clean('<p>Logo:</p><img src="cid:cid0" alt="logo"><img src="cid:cid1">',
                                cids={0: "a@athena-lite.invalid", 1: "b@athena-lite.invalid"})
    assert 'src="cid:a@athena-lite.invalid"' in cleaned["html"] and cleaned["used"] == [0, 1]


def test_compose_embeds_a_small_data_image() -> None:
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
    cleaned = mailcompose.clean(f'<p>Sara</p><img src="data:image/png;base64,{png}" alt="sig">')
    assert len(cleaned["embedded"]) == 1 and cleaned["embedded"][0]["content_type"] == "image/png"
    assert "data:" not in cleaned["html"] and 'src="cid:embedded0@athena-lite.invalid"' in cleaned["html"]
    kept = mailcompose.clean(f'<img src="data:image/png;base64,{png}">', embed=False)
    assert "data:image/png" in kept["html"], "a stored signature keeps its image"


def test_compose_limits() -> None:
    with pytest.raises(BadRequest):
        mailcompose.clean("x" * (mailcompose.MAX_HTML_CHARS + 1))
    with pytest.raises(BadRequest):
        mailcompose.check_size([mailcompose.MAX_TOTAL_BYTES, 1])
    assert mailcompose.document("<p>x</p>").startswith("<!DOCTYPE html>")
