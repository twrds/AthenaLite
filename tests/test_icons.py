"""The vector mark and the icons made from it (tools/make_icons.py)."""

from __future__ import annotations

import re
import struct
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import make_icons  # noqa: E402

MARK = ROOT / "static" / "img" / "mark.svg"


def test_the_mark_is_one_clean_path() -> None:
    text = MARK.read_text(encoding="utf-8")
    assert text.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ')
    assert text.count("<path") == 1 and 'fill="currentColor"' in text and 'fill-rule="evenodd"' in text
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b|rgb\(", text), "no colour of its own: it follows the theme"
    assert "<image" not in text and "base64" not in text, "drawn, not a picture inside an SVG"
    assert len(text) < 40_000
    size, outlines = make_icons.read_mark(text)
    assert size[1] == 1000 and 500 < size[0] < 800
    assert len(outlines) >= 15, "owl, eye, head, hair, face and leaves"


def test_the_mark_matches_the_drawing_it_was_traced_from() -> None:
    source = Image.open(ROOT / "docs" / "mockups" / "assets" / "mark.png").getchannel("A")
    box = source.getbbox()
    traced = make_icons.coverage(*make_icons.read_mark(MARK.read_text(encoding="utf-8")), height=box[3] - box[1] + 4)
    traced = traced.crop((2, 2, traced.width - 2, traced.height - 2))
    original = source.crop(box).resize(traced.size)
    a = traced.point(lambda v: 255 if v >= 128 else 0)
    b = original.point(lambda v: 255 if v >= 128 else 0)
    both = ImageChops.multiply(a, b).histogram()[255]
    either = ImageChops.lighter(a, b).histogram()[255]
    assert both / either > 0.95


def test_the_reader_refuses_what_it_cannot_draw() -> None:
    with pytest.raises(ValueError):
        make_icons.read_mark('<svg viewBox="0 0 10 10"><path fill-rule="evenodd" d="M0 0Q1 1 2 2Z"/></svg>')
    with pytest.raises(ValueError):
        make_icons.read_mark('<svg viewBox="0 0 10 10"><path d="M0 0L5 5L0 5Z"/></svg>')
    with pytest.raises(ValueError):
        make_icons.read_mark("<svg><path/></svg>")


def test_even_odd_leaves_holes() -> None:
    square = 'M0 0L10 0L10 10L0 10Z'
    hole = 'M3 3L7 3L7 7L3 7Z'
    size, outlines = make_icons.read_mark(f'<svg viewBox="0 0 10 10"><path fill-rule="evenodd" d="{square}{hole}"/></svg>')
    mask = make_icons.coverage(size, outlines, 100)
    assert mask.getpixel((10, 10)) > 200 and mask.getpixel((50, 50)) < 50


def test_making_the_icons(tmp_path, monkeypatch) -> None:
    for name in ("STATIC", "MOCKUPS", "TAURI"):
        monkeypatch.setattr(make_icons, name, tmp_path / name.lower())
    make_icons.main()
    sizes = {"static/icon-64.png": 64, "static/icon-180.png": 180, "static/icon-512.png": 512,
             "static/icon-dark-180.png": 180, "mockups/icon-light.png": 1024, "mockups/icon-dark.png": 1024,
             "mockups/mark-512.png": 512, "tauri/32x32.png": 32, "tauri/128x128.png": 128,
             "tauri/128x128@2x.png": 256, "tauri/icon.png": 512}
    for name, px in sizes.items():
        with Image.open(tmp_path / name) as image:
            assert image.size == (px, px), name
    light = Image.open(tmp_path / "static/icon-512.png").convert("RGBA")
    assert light.getpixel((2, 2)) == make_icons.LIGHT["tile"], "the page's icons are full squares"
    app = Image.open(tmp_path / "tauri/icon.png").convert("RGBA")
    assert app.getpixel((2, 2))[3] == 0, "the app's icon has rounded corners"
    dark = Image.open(tmp_path / "static/icon-dark-180.png").convert("RGBA")
    assert dark.getpixel((2, 2)) == make_icons.DARK["tile"]
    with Image.open(tmp_path / "tauri/icon.ico") as ico:
        assert {(16, 16), (32, 32), (256, 256)} <= set(ico.info["sizes"])
    icns = (tmp_path / "tauri/icon.icns").read_bytes()
    assert icns[:4] == b"icns" and struct.unpack(">I", icns[4:8])[0] == len(icns)


def test_the_committed_icons_are_in_place() -> None:
    for path in ("static/img/icon-64.png", "static/img/icon-180.png", "static/img/icon-512.png",
                 "static/img/icon-dark-180.png", "desktop/src-tauri/icons/icon.icns", "desktop/src-tauri/icons/icon.ico",
                 "desktop/src-tauri/icons/32x32.png", "desktop/src-tauri/icons/128x128.png",
                 "desktop/src-tauri/icons/128x128@2x.png"):
        assert (ROOT / path).is_file(), path
    css = (ROOT / "static" / "css" / "athena.css").read_text(encoding="utf-8")
    assert "url(../img/mark.svg)" in css and "mark.png" not in css
