"""Pictures of PDF pages and image files, for a model that can see.

A PDF's text says nothing about a drawing, a chart or a timeline: a bar that
ends under OCT is a shape on a grid. `render` turns pages into pictures the
model looks at (chattools `look_at`), and `drawn_pages` names the pages that
have drawings, charts or images, so the text a model reads says where to look.

PDF pages are drawn with PDFium (pypdfium2, Apache-2.0 or BSD-3-Clause).
Pictures are JPEG, at most `MAX_SIDE` pixels on the long side: sharp enough
to read small labels, small enough to send several in one message.
"""

from __future__ import annotations

import base64
import io
import logging
import re
from pathlib import Path
from typing import Any

from core.exceptions import BadRequest

log = logging.getLogger("athena.pageview")

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
#: Pages one look may show.
MAX_PAGES = 4
#: Pixels on the long side of a picture.
MAX_SIDE = 1600
#: Pages `drawn_pages` checks, from the start.
SCAN_PAGES = 200
#: Shapes on a page above which it counts as a drawing or chart.
DRAWN_PATHS = 25
#: Image files above this are refused before they are opened.
MAX_IMAGE_BYTES = 40_000_000


def can_look(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_SUFFIXES | {".pdf"}


def parse_pages(raw: Any, count: int) -> list[int]:
    """Page numbers (from 1) from 3, "3", "3-5", "2, 4" or [2, 4]."""
    items: list[Any] = raw if isinstance(raw, list) else [raw] if raw not in (None, "") else [1]
    out: list[int] = []
    for item in items:
        text = str(item).strip()
        for part in re.split(r"[,\s]+", text):
            if not part:
                continue
            found = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part) or re.fullmatch(r"(\d+)", part)
            if not found:
                raise BadRequest(f"Pages are numbers like 3, 3-5 or 2, 4; not {part[:20]}.")
            low = int(found.group(1))
            high = int(found.group(2)) if found.lastindex == 2 else low
            for n in range(low, min(high, low + MAX_PAGES) + 1):
                if n not in out:
                    out.append(n)
    bad = [n for n in out if n < 1 or n > count]
    if bad:
        raise BadRequest(f"This PDF has {count} page{'s' if count != 1 else ''}; there is no page {bad[0]}.")
    if len(out) > MAX_PAGES:
        raise BadRequest(f"Look at up to {MAX_PAGES} pages at a time.")
    return out


def _jpeg(image: Any) -> dict[str, Any]:
    from PIL import Image

    if image.mode not in ("RGB", "L"):
        background = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.split()[-1])
        image = background
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88, optimize=True)
    return {"mime": "image/jpeg", "data": base64.b64encode(buffer.getvalue()).decode("ascii"),
            "width": image.width, "height": image.height}


def _open_pdf(path: Path) -> Any:
    import pypdfium2 as pdfium

    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        message = str(exc).lower()
        if "password" in message:
            raise BadRequest(f"{path.name} is password-protected, so its pages can't be shown.") from exc
        raise BadRequest(f"Could not open {path.name} as a PDF.") from exc


def render(path: Path, pages: Any = None) -> tuple[list[dict[str, Any]], int]:
    """([{mime, data, width, height, label}], page count). An image file is one picture."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        from PIL import Image, UnidentifiedImageError

        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise BadRequest(f"{path.name} is too big to look at (over 40 MB).")
        try:
            with Image.open(path) as image:
                image.seek(0)
                picture = _jpeg(image.copy())
        except (UnidentifiedImageError, OSError) as exc:
            raise BadRequest(f"{path.name} could not be opened as an image.") from exc
        return [{**picture, "label": path.name}], 1
    if suffix != ".pdf":
        raise BadRequest("look_at shows PDF pages and images (PNG, JPEG, WebP, GIF, BMP, TIFF).")
    doc = _open_pdf(path)
    try:
        count = len(doc)
        out = []
        for number in parse_pages(pages, count):
            page = doc[number - 1]
            try:
                width, height = page.get_size()
                scale = min(MAX_SIDE / max(width, height, 1), 4.0)
                bitmap = page.render(scale=scale)
                out.append({**_jpeg(bitmap.to_pil()), "label": f"page {number} of {path.name}", "page": number})
            finally:
                page.close()
        return out, count
    finally:
        doc.close()


def drawn_pages(path: Path, limit: int = SCAN_PAGES) -> list[int]:
    """Pages (from 1) with images, or with enough shapes to be a drawing or chart."""
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
    except ImportError:
        return []
    try:
        doc = pdfium.PdfDocument(str(path))
    except Exception:  # noqa: BLE001  the text reader reports a broken PDF itself
        return []
    found = []
    try:
        for index in range(min(len(doc), limit)):
            page = doc[index]
            try:
                images = paths = 0
                for obj in page.get_objects(max_depth=2):
                    if obj.type == raw.FPDF_PAGEOBJ_IMAGE:
                        images += 1
                    elif obj.type == raw.FPDF_PAGEOBJ_PATH:
                        paths += 1
                if images or paths >= DRAWN_PATHS:
                    found.append(index + 1)
            finally:
                page.close()
    except Exception:  # noqa: BLE001  a hint is never worth failing a read
        log.debug("drawn pages not found in %s", path, exc_info=True)
    finally:
        doc.close()
    return found


def page_list(numbers: list[int], limit: int = 30) -> str:
    shown = ", ".join(str(n) for n in numbers[:limit])
    return shown + (f" and {len(numbers) - limit} more" if len(numbers) > limit else "")
