"""Render every Project Athena icon from the vector mark, `static/img/mark.svg`.

    python tools/make_icons.py

Run by hand when the mark changes; nothing at run time imports it. Needs only
Pillow (in the venv) and, for the macOS `.icns`, the system's `iconutil`
(without it, Pillow writes the `.icns`).

The SVG is read by a small renderer here, not a library: the mark is one path
of moves, lines and cubic curves with the even-odd fill rule, which is what
tools/trace_logo.py writes and all this reads. Curves are flattened, each
outline is filled and combined by exclusive or (that is the even-odd rule),
at four times the size, then scaled down for smooth edges.

What it writes:

static/img/icon-64.png, icon-180.png, icon-512.png, icon-dark-180.png
    The page's icons (favicon, home-screen icon, the Claude Desktop
    extension's icon): the ink mark on a light square, or the reverse.
docs/mockups/assets/icon-light.png, icon-dark.png, mark-512.png
    The same for the README and the mockups.
desktop/src-tauri/icons/
    The installed app's icons. macOS (`icon.icns`) puts the tile on Apple's
    grid (an 824 px tile in a 1024 px square) so it sits right in the Dock;
    Windows (`icon.ico`) and Linux (the PNGs) get a tile that fills more.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
MARK = ROOT / "static" / "img" / "mark.svg"
STATIC = ROOT / "static" / "img"
MOCKUPS = ROOT / "docs" / "mockups" / "assets"
TAURI = ROOT / "desktop" / "src-tauri" / "icons"

#: The app's own colours (static/css/athena.css: --bg and --ink in light and dark).
LIGHT = {"tile": (250, 250, 249, 255), "ink": (25, 25, 24, 255)}
DARK = {"tile": (23, 23, 23, 255), "ink": (237, 237, 234, 255)}
#: Corner radius as a share of the tile's side (Apple's is about 22.4%).
RADIUS = 0.2237
#: How much of the tile's height the mark fills.
MARK_SHARE = 0.68
SUPERSAMPLE = 4
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
#: name in an .iconset folder -> pixels
ICONSET = {"icon_16x16.png": 16, "icon_16x16@2x.png": 32, "icon_32x32.png": 32, "icon_32x32@2x.png": 64,
           "icon_128x128.png": 128, "icon_128x128@2x.png": 256, "icon_256x256.png": 256,
           "icon_256x256@2x.png": 512, "icon_512x512.png": 512, "icon_512x512@2x.png": 1024}

Point = tuple[float, float]


# ─────────────────────────────── Reading the mark ───────────────────────────────


def read_mark(text: str) -> tuple[tuple[float, float], list[list[Point]]]:
    """The view box size and the outlines (each a flattened, closed polygon).
    Takes absolute M, L, C and Z only, as tools/trace_logo.py writes them."""
    box = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', text)
    path = re.search(r'<path[^>]*\sd="([^"]+)"', text)
    if not box or not path:
        raise ValueError("The mark needs a viewBox from 0 0 and one path.")
    if 'fill-rule="evenodd"' not in text:
        raise ValueError("The mark's path must use the even-odd fill rule.")
    tokens = re.findall(r"[MLCZ]|-?\d*\.?\d+(?:e-?\d+)?", path.group(1))
    if re.search(r"[A-BD-KN-Ya-z]", path.group(1)):
        raise ValueError("The mark's path may only use M, L, C and Z.")
    outlines: list[list[Point]] = []
    current: list[Point] = []
    i = 0

    def numbers(count: int) -> list[float]:
        nonlocal i
        values = [float(v) for v in tokens[i:i + count]]
        i += count
        return values

    while i < len(tokens):
        command = tokens[i]
        i += 1
        if command == "M":
            if current:
                outlines.append(current)
            current = [tuple(numbers(2))]  # type: ignore[list-item]
        elif command == "L":
            current.append(tuple(numbers(2)))  # type: ignore[arg-type]
        elif command == "C":
            x1, y1, x2, y2, x3, y3 = numbers(6)
            x0, y0 = current[-1]
            steps = 12
            for k in range(1, steps + 1):
                t = k / steps
                m = 1 - t
                current.append((m**3 * x0 + 3 * m * m * t * x1 + 3 * m * t * t * x2 + t**3 * x3,
                                m**3 * y0 + 3 * m * m * t * y1 + 3 * m * t * t * y2 + t**3 * y3))
        elif command == "Z":
            if current:
                outlines.append(current)
            current = []
        else:
            raise ValueError(f"Unexpected {command!r} in the mark's path.")
    if current:
        outlines.append(current)
    return (float(box.group(1)), float(box.group(2))), outlines


# ─────────────────────────────── Drawing ───────────────────────────────


def coverage(size: tuple[float, float], outlines: list[list[Point]], height: int) -> Image.Image:
    """The mark as an 8-bit mask `height` pixels tall (its width follows)."""
    scale = height * SUPERSAMPLE / size[1]
    big = (max(1, round(size[0] * scale)), height * SUPERSAMPLE)
    acc = Image.new("1", big, 0)
    for outline in outlines:
        points = [(x * scale, y * scale) for x, y in outline]
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        box = (max(0, int(min(xs)) - 1), max(0, int(min(ys)) - 1), min(big[0], int(max(xs)) + 2), min(big[1], int(max(ys)) + 2))
        piece = Image.new("1", (box[2] - box[0], box[3] - box[1]), 0)
        ImageDraw.Draw(piece).polygon([(x - box[0], y - box[1]) for x, y in points], fill=1)
        acc.paste(ImageChops.logical_xor(acc.crop(box), piece), box[:2])
    return acc.convert("L").resize((round(big[0] / SUPERSAMPLE), height), Image.LANCZOS)


def tile(mark: tuple, size: int, colours: dict, *, share: float = 1.0, rounded: bool = True) -> Image.Image:
    """The mark on a tile `share` of `size`, on a transparent square. Square
    corners for the page's icons: browsers and phones round them themselves."""
    view, outlines = mark
    big = size * SUPERSAMPLE
    side = round(big * share)
    inset = (big - side) // 2
    canvas = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    shape = Image.new("L", (big, big), 0)
    ImageDraw.Draw(shape).rounded_rectangle((inset, inset, inset + side - 1, inset + side - 1),
                                            radius=round(side * RADIUS) if rounded else 0, fill=255)
    canvas.paste(Image.new("RGBA", (big, big), colours["tile"]), (0, 0), shape)
    canvas = canvas.resize((size, size), Image.LANCZOS)
    height = round(size * share * MARK_SHARE)
    mask = coverage(view, outlines, height)
    ink = Image.new("RGBA", mask.size, colours["ink"])
    left = (size - mask.size[0]) // 2
    top = (size - height) // 2
    canvas.paste(ink, (left, top), mask)
    return canvas


def bare(mark: tuple, size: int, colour: tuple) -> Image.Image:
    """The mark alone, centred on a transparent square."""
    view, outlines = mark
    mask = coverage(view, outlines, round(size * 0.98))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(Image.new("RGBA", mask.size, colour), ((size - mask.size[0]) // 2, (size - mask.size[1]) // 2), mask)
    return out


def save_png(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, optimize=True)


def icns(master: tuple, path: Path) -> None:
    """With macOS iconutil when it is here, else Pillow."""
    images = {name: tile(master, px, LIGHT, share=824 / 1024) for name, px in ICONSET.items()}
    tool = shutil.which("iconutil")
    if tool:
        with tempfile.TemporaryDirectory() as folder:
            iconset = Path(folder) / "icon.iconset"
            iconset.mkdir()
            for name, image in images.items():
                image.save(iconset / name)
            subprocess.run([tool, "-c", "icns", str(iconset), "-o", str(path)], check=True)
    else:
        images["icon_512x512@2x.png"].save(path)


def main() -> None:
    mark = read_mark(MARK.read_text(encoding="utf-8"))
    for size in (64, 180, 512):
        save_png(tile(mark, size, LIGHT, rounded=False), STATIC / f"icon-{size}.png")
    save_png(tile(mark, 180, DARK, rounded=False), STATIC / "icon-dark-180.png")
    save_png(tile(mark, 1024, LIGHT, rounded=False), MOCKUPS / "icon-light.png")
    save_png(tile(mark, 1024, DARK, rounded=False), MOCKUPS / "icon-dark.png")
    save_png(bare(mark, 512, (0, 0, 0, 255)), MOCKUPS / "mark-512.png")

    TAURI.mkdir(parents=True, exist_ok=True)
    wide = 15 / 16  # Windows and Linux: little margin around the tile
    save_png(tile(mark, 32, LIGHT, share=wide), TAURI / "32x32.png")
    save_png(tile(mark, 128, LIGHT, share=wide), TAURI / "128x128.png")
    save_png(tile(mark, 256, LIGHT, share=wide), TAURI / "128x128@2x.png")
    save_png(tile(mark, 512, LIGHT, share=wide), TAURI / "icon.png")
    big = tile(mark, 256, LIGHT, share=wide)
    buffer = io.BytesIO()
    big.save(buffer, format="ICO", sizes=ICO_SIZES)
    (TAURI / "icon.ico").write_bytes(buffer.getvalue())
    icns(mark, TAURI / "icon.icns")
    print("icons written")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(__doc__)
    main()
