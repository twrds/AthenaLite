"""Office files for the chat's file tools.

Reads any common file as text a model can use, and creates or edits Word,
Excel, PowerPoint and CSV files.

- `read_file` turns PDF, Word, Excel, PowerPoint, CSV/TSV and plain text or
  code into one string: pages, sheets and slides are marked, tables come out
  as markdown tables, and big inputs are capped with a line that says so.
  Numbers with long fractions are rounded (`number_text`): a model counts
  every digit, and Excel keeps 15 or more behind a cell that shows two. For
  a model (`hints`), a sheet or CSV over `OUTLINE_AT` rows comes as its first
  `OUTLINE_ROWS` rows with the count, and `rows` reads another stretch.
- `write_*` create a file from simple input (markdown for Word, rows for
  Excel and CSV, titles and bullets for PowerPoint). They never replace an
  existing file unless `overwrite=True`.
- `edit_*` change an existing file in place: find and replace that keeps the
  formatting of the text around it, appended content, cells, rows, sheets and
  slides. New slides use the deck's own layouts.

Every write goes to a temp file in the same folder first and is then moved
over the target, so a failed save never leaves half a file. The caller has
already checked that the path is allowed. Bad input raises `BadRequest` with
a short message the model can act on. Macros are never run: `.xlsm` files
are read for values and saved with their VBA left as it was.
"""

from __future__ import annotations

import copy
import csv
import datetime as dt
import io
import json
import os
import re
import tempfile
import warnings
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from core.exceptions import BadRequest

# ─────────────────────────────── Limits ───────────────────────────────

#: The largest file read or edited at all.
MAX_BYTES = 50 * 1024 * 1024
MAX_PAGES = 500
MAX_SLIDES = 1000
MAX_SHEETS = 50
#: Rows and columns shown per sheet or CSV table. The full counts still go in `meta`.
MAX_TABLE_ROWS = 1000
MAX_TABLE_COLS = 50
#: For a model: a table with more rows than this (after its header) is shown
#: as its first OUTLINE_ROWS rows; `rows` reads others, at most
#: MAX_ROWS_PER_READ at a time.
OUTLINE_AT = 200
OUTLINE_ROWS = 20
MAX_ROWS_PER_READ = 200
#: Office files are zip files. One that claims more than this unpacked, or
#: packs tighter than this ratio, is refused before anything is inflated.
MAX_ZIP_UNCOMPRESSED = 400 * 1024 * 1024
MAX_ZIP_RATIO = 200

TEXT_SUFFIXES: frozenset[str] = frozenset(
    {
        # documents and data
        ".txt", ".text", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".ndjson",
        ".yaml", ".yml", ".xml", ".html", ".htm", ".xhtml", ".svg", ".log", ".ini", ".cfg", ".conf",
        ".toml", ".properties", ".env", ".tex", ".bib", ".srt", ".vtt", ".ics", ".vcf",
        # code
        ".py", ".pyi", ".ipynb", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
        ".css", ".scss", ".sass", ".less", ".java", ".kt", ".kts", ".scala", ".groovy", ".gradle",
        ".go", ".rs", ".rb", ".php", ".pl", ".pm", ".lua", ".r", ".jl", ".dart", ".swift", ".m",
        ".mm", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".cs", ".fs", ".vb", ".sh",
        ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd", ".sql", ".graphql", ".gql", ".proto",
        ".tf", ".hcl", ".nix", ".ex", ".exs", ".erl", ".hs", ".ml", ".clj", ".elm", ".zig",
        ".asm", ".s", ".make", ".mk", ".cmake", ".dockerfile", ".gitignore", ".editorconfig",
    }
)
#: Files people keep without a suffix that are text.
TEXT_NAMES = frozenset(
    {
        "makefile", "dockerfile", "containerfile", "readme", "license", "licence", "notice",
        "changelog", "authors", "procfile", "gemfile", "rakefile", "vagrantfile", ".gitignore",
        ".gitattributes", ".dockerignore", ".editorconfig", ".env", ".env.example", ".npmrc",
        ".prettierrc", ".eslintrc", ".bashrc", ".zshrc", ".profile",
    }
)
#: Formats people have that are not read, with what to do instead.
LEGACY = {
    ".doc": "Old Word files (.doc) can't be read. Save it as .docx first.",
    ".xls": "Old Excel files (.xls) can't be read. Save it as .xlsx first.",
    ".ppt": "Old PowerPoint files (.ppt) can't be read. Save it as .pptx first.",
    ".pages": "Pages files can't be read. Export it as .docx or .pdf first.",
    ".numbers": "Numbers files can't be read. Export it as .xlsx or .csv first.",
    ".key": "Keynote files can't be read. Export it as .pptx or .pdf first.",
    ".odt": "OpenDocument text can't be read. Save it as .docx first.",
    ".ods": "OpenDocument spreadsheets can't be read. Save it as .xlsx first.",
    ".odp": "OpenDocument slides can't be read. Save it as .pptx first.",
    ".rtf": "RTF files can't be read. Save it as .docx or .txt first.",
}

_KIND_LABEL = {"docx": "Word", "xlsx": "Excel", "pptx": "PowerPoint"}


# ─────────────────────────────── Reading ───────────────────────────────


def read_file(path: Path, *, max_chars: int = 60000, hints: bool = False,
              sheet: str | None = None, rows: str | None = None) -> dict:
    """A file as text: `{"kind", "text", "truncated", "meta"}`.

    `kind` is text, pdf, docx, xlsx, pptx or csv. When the text is longer
    than `max_chars` it is cut there, a line saying so is added, and
    `truncated` is true. With `hints` (text a model reads), a PDF also names
    its pages with drawings, charts or images, and a long sheet or CSV shows
    its first rows and says how to read more.

    For a workbook or CSV, `rows` ("21-120") reads those rows after the
    header instead, and `sheet` reads one sheet of a workbook.
    """
    path = Path(path)
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
        raise BadRequest("max_chars must be a positive whole number.")
    window = parse_rows(rows)
    _check_readable(path)
    suffix = path.suffix.lower()
    if suffix in LEGACY:
        raise BadRequest(LEGACY[suffix])

    if suffix == ".pdf":
        kind, text, meta = "pdf", *_read_pdf(path, max_chars, hints)
    elif suffix == ".docx":
        _check_zip(path, "docx")
        kind, text, meta = "docx", *_read_docx(path)
    elif suffix in {".xlsx", ".xlsm"}:
        _check_zip(path, "xlsx")
        kind, text, meta = "xlsx", *_read_xlsx(path, outline=hints, window=window, sheet=sheet)
    elif suffix == ".pptx":
        _check_zip(path, "pptx")
        kind, text, meta = "pptx", *_read_pptx(path, max_chars)
    elif suffix in {".csv", ".tsv"}:
        kind, text, meta = "csv", *_read_csv(path, "\t" if suffix == ".tsv" else ",", outline=hints, window=window)
    elif _is_text_name(path):
        kind, text, meta = "text", *_read_text(path)
    else:
        shown = suffix or path.name
        raise BadRequest(f"Can't read {shown} files as text.")

    if (sheet or window) and kind not in {"xlsx", "csv"}:
        raise BadRequest("sheet and rows are for Excel and CSV files.")
    truncated = bool(meta.pop("_stopped", False))
    if len(text) > max_chars:
        truncated = True
        text = text[:max_chars]
    if truncated:
        text = text.rstrip() + f"\n\n[Truncated: showing the first {max_chars:,} characters.]"
    if hints and meta.get("partial"):
        shown = [entry["shown"] for entry in meta.get("sheets", [meta]) if entry.get("shown")]
        after = max(last for _first, last in shown) + 1
        sheets = " (and sheet, for one sheet)" if len(meta.get("sheets") or []) > 1 else ""
        text += (
            f"\n\n[To see other rows, read the file again with rows, like {after}-{after + 99}{sheets}; at most "
            f"{MAX_ROWS_PER_READ} rows at a time. To work with every row (totals, forecasts, comparisons), use "
            f"run_python with the file in input_files and {'openpyxl' if kind == 'xlsx' else 'the csv module'}.]"
        )
    return {"kind": kind, "text": text, "truncated": truncated, "meta": meta}


def parse_rows(raw: Any) -> tuple[int, int] | None:
    """`"21-120"`, `"21"` or `"21-"` as (first, last), counted after the
    header row; None for nothing. A stretch is at most MAX_ROWS_PER_READ long."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    match = re.fullmatch(r"\s*(\d+)\s*(?:(-|to)\s*(\d*)\s*)?", str(raw))
    if not match or int(match.group(1)) < 1:
        raise BadRequest("rows looks like 21-120: the first and last row, counted after the header row.")
    first = int(match.group(1))
    last = int(match.group(3)) if match.group(3) else (first + MAX_ROWS_PER_READ - 1 if match.group(2) else first)
    if last < first:
        raise BadRequest("In rows, the last row comes after the first, like 21-120.")
    return first, min(last, first + MAX_ROWS_PER_READ - 1)


def _check_readable(path: Path) -> None:
    if not path.exists():
        raise BadRequest(f"No file named {path.name}.")
    if not path.is_file():
        raise BadRequest(f"{path.name} is a folder, not a file.")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise BadRequest(f"{path.name} is {size / (1024 * 1024):.0f} MB. Files over {MAX_BYTES // (1024 * 1024)} MB are not read.")


def _is_text_name(path: Path) -> bool:
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES or path.name.lower() in TEXT_NAMES:
        return True
    if suffix:
        return False
    # No suffix at all: read it when it looks like text.
    with path.open("rb") as handle:
        head = handle.read(8192)
    return b"\0" not in head


def _check_zip(path: Path, kind: str) -> None:
    """Refuse an Office file that is not a zip, or that would inflate past
    reason. Only the zip's directory is read for this."""
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise BadRequest(f"{path.name} is not a valid {_KIND_LABEL[kind]} file.") from exc
    declared = sum(max(0, m.file_size) for m in members)
    packed = max(1, sum(max(0, m.compress_size) for m in members))
    if declared > MAX_ZIP_UNCOMPRESSED or declared / packed > MAX_ZIP_RATIO:
        raise BadRequest(f"{path.name} claims to unpack to {declared / (1024 * 1024):,.0f} MB, so it is not opened.")


def _open_failed(path: Path, kind: str, exc: BaseException) -> BadRequest:
    reason = str(exc).strip() or exc.__class__.__name__
    return BadRequest(f"Could not open {path.name} as a {_KIND_LABEL.get(kind, kind)} file: {reason.rstrip('.')}.")


def _read_pdf(path: Path, max_chars: int, hints: bool = False) -> tuple[str, dict]:
    from pypdf import PdfReader

    from src import pageview

    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            # An empty password is common ("no copying" PDFs); a real one is not guessed.
            try:
                opened = reader.decrypt("")
            except Exception:  # noqa: BLE001
                opened = 0
            if not opened:
                raise BadRequest(f"{path.name} is password-protected, so its text can't be read.")
        pages = list(reader.pages)
    except BadRequest:
        raise
    except Exception as exc:  # noqa: BLE001
        raise BadRequest(f"Could not open {path.name} as a PDF: {str(exc).strip().rstrip('.') or 'unreadable'}.") from exc

    parts: list[str] = []
    used = 0
    read = 0
    with_text = 0
    stopped = False
    drawn: list[int] = []
    for index, page in enumerate(pages[:MAX_PAGES]):
        if hints and index < pageview.SCAN_PAGES and pageview.drawn(page):
            drawn.append(index + 1)
        if used > max_chars:
            stopped = True
            break
        try:
            text = _tidy(page.extract_text() or "")
        except Exception:  # noqa: BLE001
            text = ""
        read += 1
        if text:
            with_text += 1
        part = f"--- Page {index + 1} ---\n{text or '(no text on this page)'}"
        parts.append(part)
        used += len(part) + 2
    meta: dict[str, Any] = {"pages": len(pages), "pages_read": read}
    notes = []
    if len(pages) > MAX_PAGES and not stopped:
        notes.append(f"Only the first {MAX_PAGES} of {len(pages)} pages were read.")
    if pages and not with_text:
        notes.append("This PDF has no text layer (most likely a scan), so there is no text to read. Look at its pages with look_at.")
    if drawn and with_text:
        # A drawing, chart or timeline has no text to read: the model is told where to look.
        meta["drawn_pages"] = drawn
        notes.append(f"Pages with drawings, charts or images: {pageview.page_list(drawn)}. Their text does not show what is drawn; "
                     "look at a page with look_at when the answer depends on it.")
    if notes:
        meta["note"] = " ".join(notes)
        parts.append("[" + " ".join(notes) + "]")
    meta["_stopped"] = stopped
    return "\n\n".join(parts), meta


def _read_docx(path: Path) -> tuple[str, dict]:
    import docx
    from docx.table import Table

    try:
        document = docx.Document(str(path))
    except Exception as exc:  # noqa: BLE001
        raise _open_failed(path, "docx", exc) from exc

    blocks: list[str] = []
    counts = {"paragraphs": 0, "headings": 0, "tables": 0}
    # Body order, so a table sits where the document has it.
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            rows = _table_rows(item)
            if rows:
                counts["tables"] += 1
                blocks.append(_md_table(rows))
            continue
        text = item.text.strip()
        if not text:
            continue
        style = _style_name(item)
        heading = re.fullmatch(r"heading (\d)", style)
        if style == "title":
            blocks.append(f"# {text}")
            counts["headings"] += 1
        elif heading:
            blocks.append("#" * min(6, int(heading.group(1))) + " " + text)
            counts["headings"] += 1
        elif style.startswith("list number"):
            blocks.append(_list_indent(style) + "1. " + text)
            counts["paragraphs"] += 1
        elif style in {"quote", "intense quote"}:
            blocks.append("> " + text)
            counts["paragraphs"] += 1
        elif style.startswith("list bullet") or _has_numbering(item):
            blocks.append(_list_indent(style) + "- " + text)
            counts["paragraphs"] += 1
        else:
            blocks.append(text)
            counts["paragraphs"] += 1
    # Consecutive list items read better without blank lines between them.
    text = ""
    for i, block in enumerate(blocks):
        if i:
            both_lists = _is_list_line(block) and _is_list_line(blocks[i - 1])
            text += "\n" if both_lists else "\n\n"
        text += block
    return text, counts


def _style_name(paragraph: Any) -> str:
    try:
        return (paragraph.style.name or "").strip().lower()
    except Exception:  # noqa: BLE001
        return ""


def _has_numbering(paragraph: Any) -> bool:
    try:
        ppr = paragraph._p.pPr
        return ppr is not None and ppr.numPr is not None
    except AttributeError:
        return False


def _list_indent(style: str) -> str:
    level = re.search(r"(\d)$", style)
    return "  " * (int(level.group(1)) - 1) if level else ""


def _is_list_line(block: str) -> bool:
    return bool(re.match(r"\s*(- |1\. )", block))


def _table_rows(table: Any) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.rows:
        seen: set[int] = set()
        cells = []
        for cell in row.cells:
            # A merged cell shows up once per grid column; show its text once.
            key = id(cell._tc)
            cells.append("" if key in seen else cell.text.strip())
            seen.add(key)
        rows.append(cells)
    return _trim_rows(rows)


#: openpyxl's warning for an Excel feature it cannot keep (slicers, data
#: validation lists, some conditional formats). Reading is unaffected;
#: saving would drop the feature, so `edit_xlsx` writes a copy instead.
_DROPPED = re.compile(r"^(?P<what>.+?) extension is not supported and will be removed")
#: openpyxl's notes for a workbook saved without styles (files exported by other
#: programs or written by a script): it uses its own defaults and reads the values
#: the same, so the notes are kept off the console.
ROUTINE_WARNINGS = r"Workbook contains no (default style|stylesheet)"


def _load_xlsx(path: Path, **options: Any) -> tuple[Any, list[str]]:
    """The workbook, and the Excel features openpyxl would drop on saving it."""
    import openpyxl

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        book = openpyxl.load_workbook(str(path), **options)
    dropped: list[str] = []
    for warning in caught:
        match = _DROPPED.match(str(warning.message))
        if match and match.group("what").lower() not in dropped:
            dropped.append(match.group("what").lower())
        elif not match and not re.match(ROUTINE_WARNINGS, str(warning.message)):
            warnings.warn_explicit(warning.message, warning.category, warning.filename, warning.lineno)
    return book, dropped


def _read_xlsx(path: Path, *, outline: bool = False, window: tuple[int, int] | None = None,
               sheet: str | None = None) -> tuple[str, dict]:
    # Read-only sheets are parsed while their rows are read, so the warning
    # for a feature openpyxl cannot carry comes then. Reading loses nothing.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=r".* extension is not supported and will be removed", category=UserWarning)
        return _read_xlsx_quietly(path, outline=outline, window=window, sheet=sheet)


def _read_xlsx_quietly(path: Path, *, outline: bool, window: tuple[int, int] | None,
                       sheet: str | None) -> tuple[str, dict]:
    try:
        # Two read-only passes in step: the values Excel last computed (with
        # each cell's number format), and the formulas, for cells that were
        # never computed (a file a script wrote).
        values, _ = _load_xlsx(path, read_only=True, data_only=True)
        formulas, _ = _load_xlsx(path, read_only=True, data_only=False)
    except Exception as exc:  # noqa: BLE001
        raise _open_failed(path, "xlsx", exc) from exc

    parts: list[str] = []
    sheets_meta: list[dict[str, Any]] = []
    names = values.sheetnames
    partial = False
    try:
        if sheet is not None and str(sheet).strip():
            wanted = next((n for n in names if n.casefold() == str(sheet).strip().casefold()), None)
            if wanted is None:
                raise BadRequest(f"{path.name} has no sheet called {sheet}. Its sheets: {', '.join(names)}.")
            chosen = [wanted]
        else:
            chosen = names[:MAX_SHEETS]
        for name in chosen:
            table = _Table(window)
            value_rows = values[name].iter_rows()
            formula_rows = formulas[name].iter_rows(values_only=True)
            for row, frow in zip(value_rows, formula_rows, strict=False):
                table.add([_cell_text(_value(c) if _value(c) is not None else f, _format(c)) for c, f in _pairs(row, frow)])
            shown, note = table.render(outline)
            entry: dict[str, Any] = {"name": name, "rows": table.total, "cols": table.cols}
            if table.shown:
                entry["shown"] = list(table.shown)
                partial = True
            sheets_meta.append(entry)
            part = f"## Sheet: {name}\n\n" + (shown or "(empty sheet)")
            if note:
                part += f"\n\n{note}"
            parts.append(part)
    finally:
        values.close()
        formulas.close()
    meta: dict[str, Any] = {"sheets": sheets_meta, "sheet_count": len(names)}
    if partial:
        meta["partial"] = True
    if not (sheet and str(sheet).strip()) and len(names) > MAX_SHEETS:
        note = f"Only the first {MAX_SHEETS} of {len(names)} sheets were read."
        meta["note"] = note
        parts.append(f"[{note}]")
    return "\n\n".join(parts), meta


def _value(cell: Any) -> Any:
    return getattr(cell, "value", None)


def _format(cell: Any) -> str:
    return getattr(cell, "number_format", None) or "General"


class _Table:
    """The rows of one sheet or CSV as they are read: the header, then the
    rows shown. `window` (first, last) picks rows after the header; without
    one the first MAX_TABLE_ROWS are kept, and `render(outline=True)` shows
    only OUTLINE_ROWS of a table over OUTLINE_AT."""

    def __init__(self, window: tuple[int, int] | None) -> None:
        self.window = window
        self.header: list[str] | None = None
        self.rows: list[list[str]] = []
        self.total = 0
        self.cols = 0
        #: (first, last) of the rows shown, when that is not all of them.
        self.shown: tuple[int, int] | None = None

    def add(self, cells: list[str]) -> None:
        width = _width(cells)
        if not width:
            return
        self.total += 1
        self.cols = max(self.cols, width)
        if self.header is None:
            self.header = cells[:MAX_TABLE_COLS]
            return
        number = self.total - 1
        if self.window is not None:
            keep = self.window[0] <= number <= self.window[1]
        else:
            keep = len(self.rows) + 1 < MAX_TABLE_ROWS
        if keep:
            self.rows.append(cells[:MAX_TABLE_COLS])

    def render(self, outline: bool) -> tuple[str, str]:
        """The markdown table and the line under it ("" for none)."""
        if self.header is None:
            return "", ""
        count = self.total - 1
        rows = self.rows
        if self.window is not None:
            first, last = self.window
            if first > count:
                self.shown = (first, first)
                return _md_table(_trim_rows([self.header])), f"[There are {count:,} rows after the header row, so none from row {first}.]"
            last = min(last, count)
            self.shown = (first, last)
            note = f"[Rows {first:,} to {last:,} of {count:,}, counted after the header row.]"
        elif outline and count > OUTLINE_AT:
            rows = rows[:OUTLINE_ROWS]
            self.shown = (1, OUTLINE_ROWS)
            note = f"[Rows 1 to {OUTLINE_ROWS} of {count:,}, counted after the header row.]"
        else:
            note = _capped_line(self.total, self.cols)
        if self.cols > MAX_TABLE_COLS and self.shown:
            note = note[:-2] + f"; the first {MAX_TABLE_COLS} of {self.cols} columns.]"
        return _md_table(_trim_rows([self.header, *rows])), note


def _pairs(row: tuple, frow: tuple) -> Iterable[tuple[Any, Any]]:
    width = max(len(row), len(frow))
    row = tuple(row) + (None,) * (width - len(row))
    frow = tuple(frow) + (None,) * (width - len(frow))
    return zip(row, frow, strict=True)


def _capped_line(total_rows: int, total_cols: int) -> str:
    bits = []
    if total_rows > MAX_TABLE_ROWS:
        bits.append(f"the first {MAX_TABLE_ROWS:,} of {total_rows:,} rows")
    if total_cols > MAX_TABLE_COLS:
        bits.append(f"the first {MAX_TABLE_COLS} of {total_cols} columns")
    return f"[Showing {' and '.join(bits)}.]" if bits else ""


def _read_pptx(path: Path, max_chars: int) -> tuple[str, dict]:
    from pptx import Presentation

    try:
        deck = Presentation(str(path))
    except Exception as exc:  # noqa: BLE001
        raise _open_failed(path, "pptx", exc) from exc

    slides = list(deck.slides)
    parts: list[str] = []
    used = 0
    read = 0
    stopped = False
    for index, slide in enumerate(slides[:MAX_SLIDES]):
        if used > max_chars:
            stopped = True
            break
        read += 1
        lines = [f"--- Slide {index + 1} ---"]
        title_shape = None
        try:
            title_shape = slide.shapes.title
        except Exception:  # noqa: BLE001
            title_shape = None
        if title_shape is not None and title_shape.has_text_frame and title_shape.text_frame.text.strip():
            lines.append("Title: " + _tidy(title_shape.text_frame.text).replace("\n", " "))
        for shape in slide.shapes:
            if title_shape is not None and shape.shape_id == title_shape.shape_id:
                continue
            lines.extend(_shape_lines(shape))
        notes = ""
        try:
            if slide.has_notes_slide:
                notes = _tidy(slide.notes_slide.notes_text_frame.text or "")
        except Exception:  # noqa: BLE001
            notes = ""
        if notes:
            lines.append("Notes: " + notes)
        part = "\n".join(lines)
        parts.append(part)
        used += len(part) + 2
    meta: dict[str, Any] = {"slides": len(slides), "slides_read": read}
    if len(slides) > MAX_SLIDES and not stopped:
        meta["note"] = f"Only the first {MAX_SLIDES} of {len(slides)} slides were read."
        parts.append(f"[{meta['note']}]")
    meta["_stopped"] = stopped
    return "\n\n".join(parts), meta


def _shape_lines(shape: Any) -> list[str]:
    """Text, tables and grouped shapes, in the order the slide has them."""
    lines: list[str] = []
    try:
        if hasattr(shape, "shapes") and getattr(shape, "shape_type", None) == 6:  # a group
            for inner in shape.shapes:
                lines.extend(_shape_lines(inner))
            return lines
        if getattr(shape, "has_table", False):
            rows = _trim_rows([[cell.text.strip() for cell in row.cells] for row in shape.table.rows])
            if rows:
                lines.append(_md_table(rows))
            return lines
        if getattr(shape, "has_text_frame", False):
            for paragraph in shape.text_frame.paragraphs:
                text = "".join(run.text for run in paragraph.runs).strip()
                if text:
                    lines.append("  " * int(paragraph.level or 0) + "- " + text)
    except Exception:  # noqa: BLE001
        return lines
    return lines


def _read_csv(path: Path, delimiter: str, *, outline: bool = False,
              window: tuple[int, int] | None = None) -> tuple[str, dict]:
    text, encoding = _decode(path.read_bytes(), path.name)
    table = _Table(window)
    try:
        for row in csv.reader(io.StringIO(text), delimiter=delimiter):
            table.add([_csv_cell(c) for c in row])
    except csv.Error as exc:
        raise BadRequest(f"{path.name} is not a valid CSV file: {exc}.") from exc
    shown, note = table.render(outline)
    out = shown or "(empty table)"
    if note:
        out += f"\n\n{note}"
    meta: dict[str, Any] = {"rows": table.total, "cols": table.cols, "encoding": encoding}
    if table.shown:
        meta["shown"] = list(table.shown)
        meta["partial"] = True
    return out, meta


#: A plain decimal with more fraction digits than anyone types: a computed
#: value exported at full precision. Shorter ones ("3.10", "19.99") stay as written.
_LONG_DECIMAL = re.compile(r"-?\d+\.\d{5,}")


def _csv_cell(raw: str) -> str:
    cell = raw.strip()
    return number_text(float(cell)) if _LONG_DECIMAL.fullmatch(cell) else cell


def _read_text(path: Path) -> tuple[str, dict]:
    text, encoding = _decode(path.read_bytes(), path.name)
    # Windows (\r\n) and old Mac (\r) line endings read as \n, as on every other system.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, {"encoding": encoding, "lines": text.count("\n") + (1 if text and not text.endswith("\n") else 0)}


def _decode(data: bytes, name: str) -> tuple[str, str]:
    """Bytes to text: a BOM, then UTF-8, then charset-normalizer's best guess."""
    for bom, encoding in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(bom):
            return data.decode(encoding, errors="replace"), encoding.replace("-sig", "")
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    from charset_normalizer import from_bytes

    best = from_bytes(data).best()
    if best is None:
        raise BadRequest(f"{name} looks like a binary file, not text.")
    return str(best), best.encoding


# ─────────────────────────────── Shared helpers ───────────────────────────────


def _cell_text(value: Any, number_format: str = "General") -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return number_text(value, number_format)
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time() else value.isoformat(sep=" ")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    return str(value).strip()


#: Fraction digits kept for a number of 1 or more, and significant digits
#: for one below 1, when its format asks for no more.
NUMBER_DECIMALS = 2
SMALL_NUMBER_DIGITS = 4
#: The most fraction digits shown at all.
MAX_DECIMALS = 10


def number_text(value: float | int, number_format: str = "General") -> str:
    """A number as a model should read it: no longer than it needs to be.

    Excel keeps 15 to 17 digits behind a cell that shows two, and a model
    counts every digit (Qwen and Llama tokenizers take digits one by one), so
    a sheet of computed values read at full precision fills the context. A
    number of 1 or more keeps NUMBER_DECIMALS fraction digits and one below 1
    SMALL_NUMBER_DIGITS significant digits, or more when the cell's format
    shows more. A percent format shows a percent, as Excel does. Whole
    numbers are written whole; trailing zeros go.
    """
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    percent, wanted = _format_shape(number_format)
    if isinstance(value, int) and not percent:
        return str(value)
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return str(value)
    if percent:
        number *= 100
    if number.is_integer():
        text = str(int(number))
    else:
        size = abs(number)
        if size >= 1:
            decimals = NUMBER_DECIMALS
        else:
            decimals = SMALL_NUMBER_DIGITS - 1 - _magnitude(size)
        decimals = min(MAX_DECIMALS, max(decimals, wanted))
        text = f"{number:.{decimals}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        if text in ("-0", ""):
            text = "0"
    return f"{text}%" if percent else text


def _magnitude(size: float) -> int:
    """The power of ten of a positive number below 1 (0.042 gives -2)."""
    import math

    return math.floor(math.log10(size)) if size > 0 else 0


def _format_shape(number_format: str | None) -> tuple[bool, int]:
    """Whether a number format shows a percent, and how many fraction digits
    it shows (0 for none or for General)."""
    section = str(number_format or "General").split(";")[0]
    # Quoted text, [colors] and [conditions], and escaped characters are not digits.
    section = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", section)
    if section.strip().lower() in ("", "general", "@"):
        return False, 0
    fraction = re.search(r"\.([0#?]+)", section)
    return "%" in section, len(fraction.group(1)) if fraction else 0


def _width(cells: list[str]) -> int:
    for index in range(len(cells) - 1, -1, -1):
        if cells[index]:
            return index + 1
    return 0


def _trim_rows(rows: list[list[str]]) -> list[list[str]]:
    """Drop wholly empty rows and empty trailing columns; pad to one width."""
    rows = [row for row in rows if any(row)]
    if not rows:
        return []
    width = max(_width(row) for row in rows)
    return [row[:width] + [""] * (width - len(row[:width])) for row in rows]


def _md_cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _md_table(rows: list[list[str]]) -> str:
    """Rows as a markdown table; the first row is the header."""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(_md_cell(c) for c in rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(_md_cell(c) for c in row) + " |" for row in rows[1:]]
    return "\n".join(lines)


_BLANK_RUNS = re.compile(r"\n{3,}")
_SPACE_RUNS = re.compile(r"[ \t]{2,}")


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n")
    text = _SPACE_RUNS.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANK_RUNS.sub("\n\n", text).strip()


def _plural(count: int, word: str, plural: str | None = None) -> str:
    return f"{count:,} {word if count == 1 else (plural or word + 's')}"


def _join_words(bits: list[str]) -> str:
    if len(bits) <= 1:
        return "".join(bits)
    return ", ".join(bits[:-1]) + " and " + bits[-1]


def _sentences(bits: list[str]) -> str:
    """Short clauses as sentences: "Replaced 2 matches. Added 1 table." """
    return " ".join(bit[:1].upper() + bit[1:] + "." for bit in bits if bit)


# ─────────────────────────────── Saving ───────────────────────────────


def _target(path: Path, suffixes: set[str], label: str, overwrite: bool) -> Path:
    """Check a new file's name and that it may be written; make its folder."""
    path = Path(path)
    if path.suffix.lower() not in suffixes:
        wanted = " or ".join(sorted(suffixes))
        raise BadRequest(f"A {label} file name must end in {wanted}.")
    if path.exists():
        if path.is_dir():
            raise BadRequest(f"{path.name} is a folder, not a file.")
        if not overwrite:
            raise BadRequest(f"{path.name} already exists. Pass overwrite=True to replace it.")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _existing(path: Path, suffixes: set[str], label: str) -> Path:
    path = Path(path)
    if path.suffix.lower() not in suffixes:
        wanted = " or ".join(sorted(suffixes))
        raise BadRequest(f"Only {wanted} files can be edited as {label}.")
    _check_readable(path)
    return path


def _atomic_save(path: Path, save: Callable[[str], None]) -> None:
    """Save to a temp file beside `path`, then move it over `path`."""
    old_mode = path.stat().st_mode & 0o777 if path.exists() else None
    fd, temp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=path.suffix + ".tmp", dir=str(path.parent))
    os.close(fd)
    try:
        save(temp)
        os.chmod(temp, old_mode if old_mode is not None else 0o644)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _copy_name(path: Path) -> Path:
    """`Budget (edited).xlsx`, or `Budget (edited 2).xlsx` when that is taken."""
    for number in range(1, 100):
        label = "edited" if number == 1 else f"edited {number}"
        candidate = path.with_name(f"{path.stem} ({label}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise BadRequest("Too many edited copies of this workbook already. Tidy them up first.")


def _listing(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _result(path: Path, kind: str, summary: str, **extra: Any) -> dict:
    return {"path": str(path), "kind": kind, "summary": summary, **extra}


def _need_list(value: Any, what: str) -> list:
    if not isinstance(value, list):
        raise BadRequest(f"{what} must be a list.")
    return value


# ─────────────────────────────── Inline markdown ───────────────────────────────

_INLINE = re.compile(
    r"\*\*\*(?=\S)(?P<bi>.+?)(?<=\S)\*\*\*"
    r"|\*\*(?=\S)(?P<b>.+?)(?<=\S)\*\*"
    r"|__(?=\S)(?P<b2>.+?)(?<=\S)__"
    r"|(?<![\w*])\*(?=[^\s*])(?P<i>.+?)(?<=[^\s*])\*(?![\w*])"
    r"|`(?P<code>[^`]+)`"
    r"|\[(?P<label>[^\]]+)\]\((?P<url>[^)\s]+)\)"
)


def _inline(text: str) -> list[tuple[str, bool, bool, bool]]:
    """Markdown emphasis to `(text, bold, italic, code)` pieces."""
    pieces: list[tuple[str, bool, bool, bool]] = []
    pos = 0
    for match in _INLINE.finditer(text):
        if match.start() > pos:
            pieces.append((text[pos:match.start()], False, False, False))
        groups = match.groupdict()
        if groups["bi"] is not None:
            pieces.append((groups["bi"], True, True, False))
        elif groups["b"] is not None or groups["b2"] is not None:
            pieces.append((groups["b"] or groups["b2"], True, False, False))
        elif groups["i"] is not None:
            pieces.append((groups["i"], False, True, False))
        elif groups["code"] is not None:
            pieces.append((groups["code"], False, False, True))
        else:
            label, url = groups["label"], groups["url"]
            pieces.append((label if label == url else f"{label} ({url})", False, False, False))
        pos = match.end()
    if pos < len(text):
        pieces.append((text[pos:], False, False, False))
    return [p for p in pieces if p[0]]


# ─────────────────────────────── Word ───────────────────────────────

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^(\s*)\d{1,3}[.)]\s+(.*)$")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells = re.split(r"(?<!\\)\|", line)
    return [c.strip().replace("\\|", "|") for c in cells]


def _docx_runs(paragraph: Any, text: str) -> None:
    for piece, bold, italic, code in _inline(text):
        run = paragraph.add_run(piece)
        if bold:
            run.bold = True
        if italic:
            run.italic = True
        if code:
            run.font.name = "Courier New"


def _docx_style(document: Any, wanted: str, fallback: str) -> str:
    names = {s.name for s in document.styles}
    return wanted if wanted in names else (fallback if fallback in names else "Normal")


def _render_markdown(document: Any, markdown: str) -> dict[str, int]:
    """Markdown into a python-docx document. Returns what was added."""
    counts = {"headings": 0, "paragraphs": 0, "tables": 0}
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            _docx_runs(document.add_paragraph(), " ".join(buffer))
            counts["paragraphs"] += 1
            buffer.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```"):
            flush()
            code: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            run = document.add_paragraph().add_run("\n".join(code))
            run.font.name = "Courier New"
            counts["paragraphs"] += 1
            i += 1
            continue
        if not stripped:
            flush()
        elif heading := _HEADING.match(stripped):
            flush()
            paragraph = document.add_heading("", level=len(heading.group(1)))
            _docx_runs(paragraph, heading.group(2))
            counts["headings"] += 1
        elif stripped.startswith("|") and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            rows = [_split_row(stripped)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            _docx_table(document, rows)
            counts["tables"] += 1
            continue
        elif _RULE.match(stripped):
            flush()
        elif bullet := _BULLET.match(line):
            flush()
            level = min(3, len(bullet.group(1).expandtabs(4)) // 2 + 1)
            style = _docx_style(document, "List Bullet" + ("" if level == 1 else f" {level}"), "List Bullet")
            _docx_runs(document.add_paragraph(style=style), bullet.group(2).strip())
            counts["paragraphs"] += 1
        elif numbered := _NUMBERED.match(line):
            flush()
            level = min(3, len(numbered.group(1).expandtabs(4)) // 2 + 1)
            style = _docx_style(document, "List Number" + ("" if level == 1 else f" {level}"), "List Number")
            _docx_runs(document.add_paragraph(style=style), numbered.group(2).strip())
            counts["paragraphs"] += 1
        elif stripped.startswith(">"):
            flush()
            style = _docx_style(document, "Quote", "Normal")
            _docx_runs(document.add_paragraph(style=style), stripped.lstrip(">").strip())
            counts["paragraphs"] += 1
        else:
            buffer.append(stripped)
        i += 1
    flush()
    return counts


def _docx_table(document: Any, rows: list[list[str]]) -> None:
    cols = max(len(r) for r in rows)
    table = document.add_table(rows=len(rows), cols=cols)
    names = {s.name for s in document.styles}
    if "Table Grid" in names:
        table.style = "Table Grid"
    for r, row in enumerate(rows):
        for c in range(cols):
            paragraph = table.cell(r, c).paragraphs[0]
            _docx_runs(paragraph, row[c] if c < len(row) else "")
            if r == 0:
                for run in paragraph.runs:
                    run.bold = True


def _docx_summary(counts: dict[str, int]) -> list[str]:
    bits = []
    if counts["headings"]:
        bits.append(_plural(counts["headings"], "heading"))
    if counts["paragraphs"]:
        bits.append(_plural(counts["paragraphs"], "paragraph"))
    if counts["tables"]:
        bits.append(_plural(counts["tables"], "table"))
    return bits


def write_docx(path: Path, markdown: str, *, title: str | None = None, overwrite: bool = False) -> dict:
    """A Word document from markdown: headings (# to ###), paragraphs,
    **bold**, *italic*, `code`, bullet and numbered lists, quotes, code
    blocks and tables."""
    import docx

    if not isinstance(markdown, str):
        raise BadRequest("The document text must be a string.")
    if title is not None and not isinstance(title, str):
        raise BadRequest("The title must be a string.")
    path = _target(path, {".docx"}, "Word", overwrite)
    document = docx.Document()
    counts = {"headings": 0, "paragraphs": 0, "tables": 0}
    if title and title.strip():
        document.core_properties.title = title.strip()
        # Models often repeat the title as the first heading; write it once.
        first = next((line.strip() for line in (markdown or "").splitlines() if line.strip()), "")
        if first.lstrip("#").strip().lower() != title.strip().lower():
            document.add_heading(title.strip(), level=0)
            counts["headings"] += 1
    added = _render_markdown(document, markdown)
    for key, value in added.items():
        counts[key] += value
    _atomic_save(path, document.save)
    bits = _docx_summary(counts)
    summary = f"Created a document with {_join_words(bits)}." if bits else "Created an empty document."
    return _result(path, "docx", summary, **counts)


def edit_docx(path: Path, *, replace: list[dict] | None = None, append_markdown: str | None = None) -> dict:
    """Find and replace in a Word document (body, tables, headers and
    footers), keeping the formatting where the match starts, and/or append
    markdown at the end."""
    import docx

    if not replace and not append_markdown:
        raise BadRequest("Nothing to change: give replace or append_markdown.")
    pairs = _replace_pairs(replace)
    if append_markdown is not None and not isinstance(append_markdown, str):
        raise BadRequest("append_markdown must be a string.")
    path = _existing(path, {".docx"}, "a Word document")
    _check_zip(path, "docx")
    try:
        document = docx.Document(str(path))
    except Exception as exc:  # noqa: BLE001
        raise _open_failed(path, "docx", exc) from exc

    found = {find: 0 for find, _ in pairs}
    if pairs:
        for paragraph in _docx_paragraphs(document):
            for find, new in pairs:
                found[find] += _replace_in_runs(paragraph.runs, find, new)
    added = _render_markdown(document, append_markdown) if append_markdown else {"headings": 0, "paragraphs": 0, "tables": 0}
    _atomic_save(path, document.save)
    total = sum(found.values())
    bits = []
    if pairs:
        bits.append(f"replaced {_plural(total, 'match', 'matches')}" if total else "found no matches to replace")
    added_bits = _docx_summary(added)
    if added_bits:
        bits.append("added " + _join_words(added_bits))
    return _result(
        path, "docx", _sentences(bits),
        replacements=[{"find": f, "count": n} for f, n in found.items()],
        replaced=total, added=added,
    )


def _replace_pairs(replace: list[dict] | None) -> list[tuple[str, str]]:
    if not replace:
        return []
    pairs = []
    for item in _need_list(replace, "replace"):
        if not isinstance(item, dict) or not isinstance(item.get("find"), str) or not item.get("find"):
            raise BadRequest('Each replace item needs a non-empty "find" string.')
        new = item.get("replace", "")
        if new is None:
            new = ""
        if not isinstance(new, str):
            new = str(new)
        pairs.append((item["find"], new))
    return pairs


def _docx_paragraphs(document: Any) -> Iterable[Any]:
    """Every paragraph: body, tables (nested too), headers and footers."""

    def walk(container: Any, seen: set[int]) -> Iterable[Any]:
        yield from container.paragraphs
        for table in container.tables:
            for row in table.rows:
                for cell in row.cells:
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    yield from walk(cell, seen)

    seen: set[int] = set()
    yield from walk(document, seen)
    parts_seen: set[int] = set()
    for section in document.sections:
        for part in (section.header, section.footer, section.first_page_header, section.first_page_footer,
                     section.even_page_header, section.even_page_footer):
            try:
                if part.is_linked_to_previous:
                    continue
                key = id(part._element)
            except Exception:  # noqa: BLE001
                continue
            if key in parts_seen:
                continue
            parts_seen.add(key)
            yield from walk(part, seen)


def _replace_in_runs(runs: list[Any], find: str, new: str) -> int:
    """Replace `find` across a paragraph's runs. The replacement takes the
    formatting of the run where the match starts. Returns the count."""
    runs = list(runs)
    if not runs:
        return 0
    texts = [run.text for run in runs]
    full = "".join(texts)
    starts = []
    index = full.find(find)
    while index != -1:
        starts.append(index)
        index = full.find(find, index + len(find))
    if not starts:
        return 0
    for start in reversed(starts):
        end = start + len(find)
        pos = 0
        first = True
        for i, text in enumerate(texts):
            run_start, run_end = pos, pos + len(text)
            pos = run_end
            if run_end <= start or run_start >= end:
                continue
            a, b = max(start, run_start) - run_start, min(end, run_end) - run_start
            texts[i] = text[:a] + (new if first else "") + text[b:]
            first = False
    for run, text in zip(runs, texts, strict=True):
        if run.text != text:
            run.text = text
    return len(starts)


# ─────────────────────────────── Excel ───────────────────────────────

_INVALID_SHEET = re.compile(r"[\\/?*\[\]:]")
_CELL_REF = re.compile(r"[A-Z]{1,3}[1-9]\d{0,6}")
_NUMBER = re.compile(r"-?(0|[1-9]\d{0,14})(\.\d{1,15})?")


def _xlsx_value(value: Any) -> Any:
    """What goes in a cell: numbers stay numbers (number-looking strings
    become numbers, but not ones with leading zeros like ZIP codes), "=..."
    stays a formula, lists and dicts become JSON text."""
    if value is None or isinstance(value, (bool, int, float, dt.date, dt.datetime, dt.time)):
        return value
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    text = str(value)
    stripped = text.strip()
    if _NUMBER.fullmatch(stripped):
        return float(stripped) if "." in stripped else int(stripped)
    return text


def _sheet_name(name: Any, taken: set[str], index: int) -> str:
    base = _INVALID_SHEET.sub("-", str(name or "").strip()).strip("'") or f"Sheet{index}"
    base = base[:31]
    candidate, n = base, 2
    while candidate.lower() in taken:
        suffix = f" ({n})"
        candidate = base[: 31 - len(suffix)] + suffix
        n += 1
    taken.add(candidate.lower())
    return candidate


def _sheet_specs(sheets: Any) -> list[dict]:
    specs = _need_list(sheets, "sheets")
    if not specs:
        raise BadRequest("Give at least one sheet.")
    for spec in specs:
        if not isinstance(spec, dict):
            raise BadRequest('Each sheet must be an object like {"name": ..., "rows": [[...]]}.')
        rows = spec.get("rows", [])
        if not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
            raise BadRequest("A sheet's rows must be a list of lists.")
    return specs


def _fill_sheet(ws: Any, rows: list[list], header: bool) -> None:
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    widths: dict[int, int] = {}
    for r, row in enumerate(rows, start=1):
        for c, raw in enumerate(row, start=1):
            value = _xlsx_value(raw)
            cell = ws.cell(row=r, column=c, value=value)
            if header and r == 1:
                cell.font = Font(bold=True)
            if isinstance(value, str) and value.startswith("="):
                shown = 10
            else:
                shown = max((len(line) for line in _cell_text(value).split("\n")), default=0)
            widths[c] = max(widths.get(c, 0), shown)
    for c, width in widths.items():
        ws.column_dimensions[get_column_letter(c)].width = max(8, min(60, width + 2))
    if header and rows:
        ws.freeze_panes = "A2"


def write_xlsx(path: Path, sheets: list[dict], *, overwrite: bool = False) -> dict:
    """An Excel workbook: `[{"name", "rows": [[...]], "header": True}]`.
    The header row is bold and frozen; columns are sized to their content."""
    import openpyxl

    specs = _sheet_specs(sheets)
    path = _target(path, {".xlsx"}, "Excel", overwrite)
    book = openpyxl.Workbook()
    book.remove(book.active)
    taken: set[str] = set()
    names = []
    total_rows = 0
    for index, spec in enumerate(specs, start=1):
        name = _sheet_name(spec.get("name"), taken, index)
        ws = book.create_sheet(name)
        rows = spec.get("rows") or []
        _fill_sheet(ws, rows, bool(spec.get("header", True)))
        names.append(name)
        total_rows += len(rows)
    _atomic_save(path, book.save)
    summary = f"Created a workbook with {_plural(len(names), 'sheet')} and {_plural(total_rows, 'row')}."
    return _result(path, "xlsx", summary, sheets=names, rows=total_rows)


def edit_xlsx(
    path: Path,
    *,
    sheet: str | None = None,
    cells: dict[str, object] | None = None,
    append_rows: list[list] | None = None,
    add_sheets: list[dict] | None = None,
) -> dict:
    """Set cells (`{"B2": 5, "C2": "=B2*2"}`), append rows to a sheet (the
    first one unless `sheet` is given) and/or add new sheets."""
    if not cells and not append_rows and not add_sheets:
        raise BadRequest("Nothing to change: give cells, append_rows or add_sheets.")
    if cells is not None and not isinstance(cells, dict):
        raise BadRequest('cells must be an object like {"A1": "value"}.')
    if append_rows is not None and (not isinstance(append_rows, list) or not all(isinstance(r, list) for r in append_rows)):
        raise BadRequest("append_rows must be a list of lists.")
    specs = _sheet_specs(add_sheets) if add_sheets else []
    path = _existing(path, {".xlsx", ".xlsm"}, "a workbook")
    _check_zip(path, "xlsx")
    try:
        book, dropped = _load_xlsx(path, keep_vba=path.suffix.lower() == ".xlsm")
    except Exception as exc:  # noqa: BLE001
        raise _open_failed(path, "xlsx", exc) from exc
    original = path
    if dropped:
        # Saving over it would remove those features: the changes go to a copy.
        path = _copy_name(path)

    if sheet is not None and sheet not in book.sheetnames:
        raise BadRequest(f'No sheet named "{sheet}". Sheets: {", ".join(book.sheetnames)}.')
    ws = book[sheet] if sheet is not None else book.worksheets[0]

    set_count = 0
    for ref, raw in (cells or {}).items():
        coordinate = str(ref).strip().upper().replace("$", "")
        if not _CELL_REF.fullmatch(coordinate):
            raise BadRequest(f'"{ref}" is not a cell like A1.')
        ws[coordinate] = _xlsx_value(raw)
        set_count += 1

    for row in append_rows or []:
        ws.append([_xlsx_value(v) for v in row])

    taken = {name.lower() for name in book.sheetnames}
    added = []
    for index, spec in enumerate(specs, start=len(book.sheetnames) + 1):
        wanted = str(spec.get("name") or "").strip()
        if wanted and wanted.lower() in taken:
            raise BadRequest(f'A sheet named "{wanted}" already exists.')
        name = _sheet_name(wanted, taken, index)
        _fill_sheet(book.create_sheet(name), spec.get("rows") or [], bool(spec.get("header", True)))
        added.append(name)

    _atomic_save(path, book.save)
    bits = []
    if dropped:
        bits.append(f"{original.name} uses Excel features that would be lost on saving ({_listing(dropped)}), "
                    f"so the changes are in a copy, {path.name}, and the original is unchanged")
    if set_count:
        bits.append(f"set {_plural(set_count, 'cell')} in {ws.title}")
    if append_rows:
        bits.append(f"added {_plural(len(append_rows), 'row')} to {ws.title}")
    if added:
        bits.append(f"added {_plural(len(added), 'sheet')} ({', '.join(added)})")
    return _result(
        path, "xlsx", _sentences(bits),
        cells_set=set_count, rows_added=len(append_rows or []), sheets_added=added, sheets=book.sheetnames,
    )


# ─────────────────────────────── PowerPoint ───────────────────────────────

WIDE_W = 12192000  # 13.333 in, 16:9
WIDE_H = 6858000


def _slide_specs(slides: Any, what: str) -> list[dict]:
    specs = _need_list(slides, what)
    for spec in specs:
        if not isinstance(spec, dict):
            raise BadRequest('Each slide must be an object like {"title": ..., "bullets": [...]}.')
        bullets = spec.get("bullets", [])
        if bullets is not None and not isinstance(bullets, list):
            raise BadRequest("A slide's bullets must be a list of strings.")
    return specs


def _widescreen(prs: Any) -> None:
    """The default template is 4:3. Make it 16:9 and stretch its master and
    layouts to match, so placeholders sit where they should."""
    from pptx.oxml.ns import qn

    factor = WIDE_W / int(prs.slide_width)
    prs.slide_width, prs.slide_height = WIDE_W, WIDE_H
    for master in prs.slide_masters:
        for element in [master._element] + [layout._element for layout in master.slide_layouts]:
            for xfrm in element.iter(qn("a:xfrm")):
                off, ext = xfrm.find(qn("a:off")), xfrm.find(qn("a:ext"))
                if off is not None:
                    off.set("x", str(int(int(off.get("x")) * factor)))
                if ext is not None:
                    ext.set("cx", str(int(int(ext.get("cx")) * factor)))


def _ph_type(ph: Any) -> str:
    try:
        kind = ph.placeholder_format.type
    except Exception:  # noqa: BLE001
        return ""
    return str(getattr(kind, "name", "") or "").upper()


def _layout_types(layout: Any) -> set[str]:
    return {_ph_type(ph) for ph in layout.placeholders}


def _deck_layouts(prs: Any) -> dict[str, Any]:
    """The deck's own layouts for a title slide, a content slide and a
    title-only slide, by name first and by placeholders second."""
    layouts = list(prs.slide_layouts)
    by_name = {layout.name.strip().lower(): layout for layout in layouts}

    def first(names: tuple[str, ...], test: Callable[[set[str]], bool]) -> Any:
        for name in names:
            if name in by_name:
                return by_name[name]
        return next((layout for layout in layouts if test(_layout_types(layout))), None)

    content = first(("title and content", "content", "title, content"),
                    lambda t: "TITLE" in t and bool(t & {"BODY", "OBJECT"}))
    used = [s.slide_layout for s in prs.slides]
    fallback = content or (used[-1] if used else layouts[min(1, len(layouts) - 1)])
    title = first(("title slide", "title"), lambda t: "CENTER_TITLE" in t) or fallback
    title_only = first(("title only",), lambda t: "TITLE" in t and not t & {"BODY", "OBJECT"}) or fallback
    return {"content": content or fallback, "title": title, "title_only": title_only}


def _title_style_of(prs: Any) -> dict[str, Any]:
    """How the deck's own titles are set by hand: the first run of the first
    titled slide."""
    for slide in prs.slides:
        for ph in slide.placeholders:
            if _ph_type(ph) not in {"TITLE", "CENTER_TITLE"} or not ph.has_text_frame:
                continue
            for paragraph in ph.text_frame.paragraphs:
                for run in paragraph.runs:
                    if not run.text.strip():
                        continue
                    font = run.font
                    try:
                        rgb = font.color.rgb if font.color and font.color.type is not None else None
                    except AttributeError:
                        rgb = None
                    return {"size": font.size, "bold": font.bold, "name": font.name, "rgb": rgb}
    return {}


def _set_runs(paragraph: Any, text: str) -> None:
    for piece, bold, italic, code in _inline(text):
        run = paragraph.add_run()
        run.text = piece
        if bold:
            run.font.bold = True
        if italic:
            run.font.italic = True
        if code:
            run.font.name = "Courier New"


def _bullet_items(bullets: list) -> list[tuple[int, str]]:
    items = []
    for raw in bullets or []:
        if raw is None:
            continue
        text = str(raw).replace("\t", "  ")
        indent = len(text) - len(text.lstrip(" "))
        text = text.strip()
        text = re.sub(r"^([-*+]|\d{1,3}[.)])\s+", "", text)
        if text:
            items.append((min(4, indent // 2), text))
    return items


def _fill_text_frame(frame: Any, items: list[tuple[int, str]]) -> None:
    from pptx.enum.text import MSO_AUTO_SIZE

    frame.clear()
    frame.word_wrap = True
    for i, (level, text) in enumerate(items):
        paragraph = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        paragraph.level = level
        _set_runs(paragraph, text)
    frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE


def _add_slide(prs: Any, layouts: dict[str, Any], spec: dict, *, title_style: dict | None = None, numbered: bool = False) -> Any:
    title = str(spec.get("title") or "").strip()
    subtitle = str(spec.get("subtitle") or "").strip()
    items = _bullet_items(spec.get("bullets") or [])
    is_title = spec.get("layout") == "title" or (bool(subtitle) and not items)
    layout = layouts["title"] if is_title else (layouts["content"] if items else layouts["title_only"])
    slide = prs.slides.add_slide(layout)

    title_ph = body_ph = None
    for ph in slide.placeholders:
        kind = _ph_type(ph)
        if kind in {"TITLE", "CENTER_TITLE"} and title_ph is None:
            title_ph = ph
        elif kind in {"BODY", "OBJECT", "SUBTITLE"} and body_ph is None:
            body_ph = ph

    if title_ph is not None and title:
        title_ph.text_frame.text = ""
        _set_runs(title_ph.text_frame.paragraphs[0], title)
        for run in title_ph.text_frame.paragraphs[0].runs:
            style = title_style or {}
            if style.get("size"):
                run.font.size = style["size"]
            if style.get("bold") is not None:
                run.font.bold = style["bold"]
            if style.get("name"):
                run.font.name = style["name"]
            if style.get("rgb") is not None:
                run.font.color.rgb = style["rgb"]
    elif title:
        _textbox(prs, slide, int(prs.slide_height * 0.06), int(prs.slide_height * 0.14), [(0, title)], size=32)

    body_items = [(0, subtitle)] if is_title and subtitle else items
    if body_items:
        if body_ph is not None:
            _fill_text_frame(body_ph.text_frame, body_items)
        else:
            top = int(title_ph.top + title_ph.height) if title_ph is not None and title_ph.top is not None else int(prs.slide_height * 0.22)
            top += int(prs.slide_height * 0.03)
            _textbox(prs, slide, top, int(prs.slide_height * 0.92) - top, body_items, size=20, bullets=True)

    # Placeholders left empty would show "Click to add text" in the editor.
    for ph in list(slide.placeholders):
        if ph.has_text_frame and not ph.text_frame.text.strip():
            ph._element.getparent().remove(ph._element)

    if numbered:
        # The deck's own slide number, as its other slides show it.
        for ph in layout.placeholders:
            if _ph_type(ph) == "SLIDE_NUMBER":
                slide.shapes._spTree.append(copy.deepcopy(ph._element))
                break

    notes = str(spec.get("notes") or "").strip()
    if notes:
        slide.notes_slide.notes_text_frame.text = notes
    return slide


def _textbox(prs: Any, slide: Any, top: int, height: int, items: list[tuple[int, str]], *, size: int, bullets: bool = False) -> None:
    from pptx.util import Pt

    margin = int(prs.slide_width * 0.06)
    box = slide.shapes.add_textbox(margin, top, int(prs.slide_width) - 2 * margin, max(height, Pt(size * 2)))
    shown = [(level, ("\u2022 " + text) if bullets else text) for level, text in items]
    _fill_text_frame(box.text_frame, shown)
    for paragraph in box.text_frame.paragraphs:
        for run in paragraph.runs:
            run.font.size = Pt(size)


def write_pptx(path: Path, slides: list[dict], *, title: str | None = None, overwrite: bool = False) -> dict:
    """A 16:9 deck: `[{"title", "bullets": [...], "notes"}]`. `title` adds
    an opening title slide; a slide with a `subtitle` and no bullets (or
    `"layout": "title"`) is a title slide too. Indent a bullet with two
    spaces per level."""
    from pptx import Presentation

    specs = _slide_specs(slides, "slides")
    if title is not None and not isinstance(title, str):
        raise BadRequest("The title must be a string.")
    if not specs and not (title and title.strip()):
        raise BadRequest("Give at least one slide.")
    path = _target(path, {".pptx"}, "PowerPoint", overwrite)
    prs = Presentation()
    _widescreen(prs)
    layouts = _deck_layouts(prs)
    if title and title.strip():
        _add_slide(prs, layouts, {"title": title.strip(), "layout": "title"})
        prs.core_properties.title = title.strip()
    for spec in specs:
        _add_slide(prs, layouts, spec)
    _atomic_save(path, prs.save)
    count = len(prs.slides)
    return _result(path, "pptx", f"Created a {count}-slide deck.", slides=count)


def edit_pptx(path: Path, *, add_slides: list[dict] | None = None, replace: list[dict] | None = None) -> dict:
    """Add slides at the end using the deck's own layouts and title style,
    and/or find and replace across slides, tables and notes."""
    from pptx import Presentation

    if not add_slides and not replace:
        raise BadRequest("Nothing to change: give add_slides or replace.")
    specs = _slide_specs(add_slides, "add_slides") if add_slides else []
    pairs = _replace_pairs(replace)
    path = _existing(path, {".pptx"}, "a deck")
    _check_zip(path, "pptx")
    try:
        prs = Presentation(str(path))
    except Exception as exc:  # noqa: BLE001
        raise _open_failed(path, "pptx", exc) from exc

    found = {find: 0 for find, _ in pairs}
    if pairs:
        for paragraph in _pptx_paragraphs(prs):
            for find, new in pairs:
                found[find] += _replace_in_runs(paragraph.runs, find, new)

    if specs:
        layouts = _deck_layouts(prs)
        style = _title_style_of(prs)
        numbered = any(_ph_type(ph) == "SLIDE_NUMBER" for s in prs.slides for ph in s.placeholders)
        for spec in specs:
            _add_slide(prs, layouts, spec, title_style=style, numbered=numbered)

    _atomic_save(path, prs.save)
    total = sum(found.values())
    bits = []
    if specs:
        bits.append(f"added {_plural(len(specs), 'slide')}")
    if pairs:
        bits.append(f"replaced {_plural(total, 'match', 'matches')}" if total else "found no matches to replace")
    count = len(prs.slides)
    bits.append(f"the deck has {_plural(count, 'slide')}")
    return _result(
        path, "pptx", _sentences(bits),
        slides_added=len(specs), replacements=[{"find": f, "count": n} for f, n in found.items()],
        replaced=total, slides=count,
    )


def _pptx_paragraphs(prs: Any) -> Iterable[Any]:
    def walk(shapes: Any) -> Iterable[Any]:
        for shape in shapes:
            if getattr(shape, "shape_type", None) == 6 and hasattr(shape, "shapes"):
                yield from walk(shape.shapes)
            elif getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    for cell in row.cells:
                        yield from cell.text_frame.paragraphs
            elif getattr(shape, "has_text_frame", False):
                yield from shape.text_frame.paragraphs

    for slide in prs.slides:
        yield from walk(slide.shapes)
        if slide.has_notes_slide:
            yield from slide.notes_slide.notes_text_frame.paragraphs


# ─────────────────────────────── CSV ───────────────────────────────


def write_csv(path: Path, rows: list[list], *, overwrite: bool = False) -> dict:
    """A CSV file (or TSV, by its name), UTF-8 with a BOM so Excel opens
    accented text correctly."""
    rows = _need_list(rows, "rows")
    if not all(isinstance(r, list) for r in rows):
        raise BadRequest("rows must be a list of lists.")
    path = _target(path, {".csv", ".tsv"}, "CSV", overwrite)
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","

    def save(temp: str) -> None:
        with open(temp, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=delimiter)
            for row in rows:
                writer.writerow(["" if v is None else _csv_value(v) for v in row])

    _atomic_save(path, save)
    label = "TSV" if delimiter == "\t" else "CSV"
    return _result(path, "csv", f"Created a {label} file with {_plural(len(rows), 'row')}.", rows=len(rows))


def _csv_value(value: Any) -> str:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


__all__ = [
    "TEXT_SUFFIXES",
    "edit_docx",
    "edit_pptx",
    "edit_xlsx",
    "read_file",
    "write_csv",
    "write_docx",
    "write_pptx",
    "write_xlsx",
]
