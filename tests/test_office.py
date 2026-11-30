"""Office files: read every format, create and edit Word, Excel, PowerPoint
and CSV, round trip in a temp folder. No network."""

from __future__ import annotations

import io
import os
import warnings
import zipfile
from pathlib import Path

import pytest

from core.exceptions import BadRequest
from src import office

# ─────────────────────────────── helpers ───────────────────────────────


def _text_pdf(line: str) -> bytes:
    """A one-page PDF with one line of Helvetica text, offsets computed."""
    stream = f"BT /F1 24 Tf 72 720 Td ({line}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def _two_page_pdf(path: Path, line: str) -> Path:
    """A blank page made by pypdf, then a page with text."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.add_page(PdfReader(io.BytesIO(_text_pdf(line))).pages[0])
    with path.open("wb") as handle:
        writer.write(handle)
    return path


# ─────────────────────────────── reading ───────────────────────────────


def test_text_suffixes_cover_documents_and_code() -> None:
    for suffix in (".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".htm", ".log", ".ini", ".toml",
                   ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".java", ".go", ".rs", ".rb", ".php", ".c", ".h", ".cpp",
                   ".cs", ".swift", ".kt", ".sh", ".sql"):
        assert suffix in office.TEXT_SUFFIXES, suffix
    assert isinstance(office.TEXT_SUFFIXES, frozenset)


def test_read_plain_text_and_code(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("# Hello\n\nSome notes.\n", encoding="utf-8")
    out = office.read_file(tmp_path / "notes.md")
    assert out["kind"] == "text"
    assert out["text"] == "# Hello\n\nSome notes.\n"
    assert out["truncated"] is False
    assert out["meta"]["encoding"] == "utf-8"
    assert out["meta"]["lines"] == 3

    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    assert office.read_file(tmp_path / "app.py")["text"] == "print('hi')\n"
    (tmp_path / "Makefile").write_text("all:\n\techo ok\n", encoding="utf-8")
    assert "echo ok" in office.read_file(tmp_path / "Makefile")["text"]


def test_read_non_utf8_text(tmp_path: Path) -> None:
    words = "Le café était crème, la tête légère et le cœur à l'été. Déjà vu, naïve façade, très élégant. " * 6
    (tmp_path / "old.txt").write_bytes(words.encode("cp1252"))
    out = office.read_file(tmp_path / "old.txt")
    assert "café" in out["text"] and "élégant" in out["text"]
    assert "�" not in out["text"]
    assert out["meta"]["encoding"] != "utf-8"


def test_read_utf16_with_bom(tmp_path: Path) -> None:
    (tmp_path / "wide.txt").write_bytes("Grüße aus Köln".encode("utf-16"))
    assert office.read_file(tmp_path / "wide.txt")["text"] == "Grüße aus Köln"


def test_truncation(tmp_path: Path) -> None:
    (tmp_path / "long.txt").write_text("abcdefghij" * 100, encoding="utf-8")
    out = office.read_file(tmp_path / "long.txt", max_chars=50)
    assert out["truncated"] is True
    assert out["text"].startswith("abcdefghij" * 5)
    assert "[Truncated: showing the first 50 characters.]" in out["text"]
    assert len(out["text"]) < 120
    assert office.read_file(tmp_path / "long.txt", max_chars=5000)["truncated"] is False
    with pytest.raises(BadRequest):
        office.read_file(tmp_path / "long.txt", max_chars=0)


def test_read_pdf_pages(tmp_path: Path) -> None:
    path = _two_page_pdf(tmp_path / "doc.pdf", "Hello from the PDF")
    out = office.read_file(path)
    assert out["kind"] == "pdf"
    assert out["meta"]["pages"] == 2
    assert "--- Page 1 ---\n(no text on this page)" in out["text"]
    assert "--- Page 2 ---\nHello from the PDF" in out["text"]
    assert out["truncated"] is False


def test_read_pdf_without_text_says_so(tmp_path: Path) -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with (tmp_path / "scan.pdf").open("wb") as handle:
        writer.write(handle)
    out = office.read_file(tmp_path / "scan.pdf")
    assert "no text layer" in out["meta"]["note"]


def test_read_pdf_page_cap_and_early_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PdfReader, PdfWriter

    page = PdfReader(io.BytesIO(_text_pdf("Same line on every page"))).pages[0]
    writer = PdfWriter()
    for _ in range(6):
        writer.add_page(page)
    with (tmp_path / "many.pdf").open("wb") as handle:
        writer.write(handle)

    monkeypatch.setattr(office, "MAX_PAGES", 3)
    out = office.read_file(tmp_path / "many.pdf")
    assert out["meta"]["pages"] == 6 and out["meta"]["pages_read"] == 3
    assert "Only the first 3 of 6 pages were read." in out["text"]

    monkeypatch.setattr(office, "MAX_PAGES", 500)
    out = office.read_file(tmp_path / "many.pdf", max_chars=40)
    assert out["truncated"] is True
    assert out["meta"]["pages_read"] < 6


def test_broken_pdf_is_a_bad_request(tmp_path: Path) -> None:
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf at all")
    with pytest.raises(BadRequest):
        office.read_file(tmp_path / "bad.pdf")


def test_unsupported_and_missing(tmp_path: Path) -> None:
    (tmp_path / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0")
    with pytest.raises(BadRequest, match=r"Can't read \.png files"):
        office.read_file(tmp_path / "photo.png")
    (tmp_path / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(BadRequest, match=r"Save it as \.docx"):
        office.read_file(tmp_path / "old.doc")
    (tmp_path / "blob").write_bytes(b"\0\1\2\3binary")
    with pytest.raises(BadRequest):
        office.read_file(tmp_path / "blob")
    with pytest.raises(BadRequest, match="No file named"):
        office.read_file(tmp_path / "nope.txt")
    with pytest.raises(BadRequest, match="folder"):
        office.read_file(tmp_path)
    (tmp_path / "fake.docx").write_text("plain text", encoding="utf-8")
    with pytest.raises(BadRequest, match="not a valid Word file"):
        office.read_file(tmp_path / "fake.docx")


def test_zip_bomb_is_refused(tmp_path: Path) -> None:
    import zipfile

    path = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"0" * (5 * 1024 * 1024))
    with pytest.raises(BadRequest, match="unpack"):
        office.read_file(path)


# ─────────────────────────────── Word ───────────────────────────────

MARKDOWN = """# Plan

Intro with **bold** and *italic* text
that wraps onto a second line.

## Steps

- first point
- second point
  - nested point
1. one
2. two

| Item | Cost |
| --- | --- |
| Paper | 4 |
| Pens | 12 |

> A quoted line.

```
code line
```
"""


def test_write_and_read_docx(tmp_path: Path) -> None:
    path = tmp_path / "out" / "deep" / "plan.docx"
    result = office.write_docx(path, MARKDOWN, title="Quarter plan")
    assert result["path"] == str(path) and result["kind"] == "docx"
    assert result["summary"] == "Created a document with 3 headings, 8 paragraphs and 1 table."
    assert path.is_file()

    import docx

    document = docx.Document(str(path))
    bold = [r.text for p in document.paragraphs for r in p.runs if r.bold]
    italic = [r.text for p in document.paragraphs for r in p.runs if r.italic]
    assert "bold" in bold and "italic" in italic
    styles = [p.style.name for p in document.paragraphs]
    assert "List Bullet" in styles and "List Bullet 2" in styles and "List Number" in styles
    assert document.core_properties.title == "Quarter plan"

    out = office.read_file(path)
    assert out["kind"] == "docx"
    text = out["text"]
    assert text.startswith("# Quarter plan\n\n# Plan")
    assert "## Steps" in text
    assert "Intro with bold and italic text that wraps onto a second line." in text
    assert "- first point\n- second point\n  - nested point\n1. one\n1. two" in text
    assert "| Item | Cost |\n| --- | --- |\n| Paper | 4 |\n| Pens | 12 |" in text
    assert "> A quoted line." in text
    assert "code line" in text
    assert out["meta"] == {"paragraphs": 8, "headings": 3, "tables": 1}


def test_docx_table_order_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "order.docx"
    office.write_docx(path, "Before\n\n| A | B |\n| - | - |\n| 1 | 2 |\n\nAfter")
    text = office.read_file(path)["text"]
    assert text.index("Before") < text.index("| A | B |") < text.index("After")


def test_overwrite_refusal(tmp_path: Path) -> None:
    path = tmp_path / "a.docx"
    office.write_docx(path, "first")
    with pytest.raises(BadRequest, match="already exists"):
        office.write_docx(path, "second")
    assert "first" in office.read_file(path)["text"]
    office.write_docx(path, "second", overwrite=True)
    assert "second" in office.read_file(path)["text"]

    for writer, name, payload in (
        (office.write_xlsx, "a.xlsx", [{"name": "S", "rows": [[1]]}]),
        (office.write_pptx, "a.pptx", [{"title": "T"}]),
        (office.write_csv, "a.csv", [["x"]]),
    ):
        writer(tmp_path / name, payload)
        with pytest.raises(BadRequest, match="already exists"):
            writer(tmp_path / name, payload)
        writer(tmp_path / name, payload, overwrite=True)


def test_wrong_suffix_for_writer(tmp_path: Path) -> None:
    with pytest.raises(BadRequest, match=r"\.docx"):
        office.write_docx(tmp_path / "a.txt", "x")
    with pytest.raises(BadRequest, match=r"\.xlsx"):
        office.write_xlsx(tmp_path / "a.csv", [{"rows": []}])
    with pytest.raises(BadRequest, match=r"\.pptx"):
        office.write_pptx(tmp_path / "a.docx", [{"title": "x"}])
    with pytest.raises(BadRequest, match=r"\.csv"):
        office.write_csv(tmp_path / "a.xlsx", [["x"]])


def test_atomic_write_leaves_no_temp_and_keeps_old_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "keep.csv"
    office.write_csv(path, [["old"]])
    assert sorted(os.listdir(tmp_path)) == ["keep.csv"]

    def boom(temp: str) -> None:
        Path(temp).write_text("half", encoding="utf-8")
        raise OSError("disk full")

    with pytest.raises(OSError):
        office._atomic_save(path, boom)
    assert sorted(os.listdir(tmp_path)) == ["keep.csv"]
    assert "old" in office.read_file(path)["text"]


def test_edit_docx_replace_across_runs_and_append(tmp_path: Path) -> None:
    import docx

    path = tmp_path / "letter.docx"
    document = docx.Document()
    paragraph = document.add_paragraph()
    paragraph.add_run("Dear Ms. ")
    paragraph.add_run("Ex").bold = True
    paragraph.add_run("ample, thanks.")
    table = document.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "Total for Example Co"
    document.sections[0].header.paragraphs[0].text = "Example header"
    document.save(str(path))

    result = office.edit_docx(
        path,
        replace=[{"find": "Example", "replace": "Sample"}, {"find": "missing", "replace": "x"}],
        append_markdown="## Next\n\nMore text.",
    )
    assert result["replaced"] == 3
    assert result["replacements"] == [{"find": "Example", "count": 3}, {"find": "missing", "count": 0}]
    assert result["summary"] == "Replaced 3 matches. Added 1 heading and 1 paragraph."

    document = docx.Document(str(path))
    first = document.paragraphs[0]
    assert first.text == "Dear Ms. Sample, thanks."
    assert first.runs[1].bold and first.runs[1].text == "Sample"
    assert document.tables[0].cell(0, 0).text == "Total for Sample Co"
    assert document.sections[0].header.paragraphs[0].text == "Sample header"
    text = office.read_file(path)["text"]
    assert "## Next" in text and text.rstrip().endswith("More text.")


def test_edit_docx_input_checks(tmp_path: Path) -> None:
    path = tmp_path / "x.docx"
    office.write_docx(path, "hello")
    with pytest.raises(BadRequest, match="Nothing to change"):
        office.edit_docx(path)
    with pytest.raises(BadRequest, match="find"):
        office.edit_docx(path, replace=[{"find": "", "replace": "y"}])
    with pytest.raises(BadRequest, match="No file named"):
        office.edit_docx(tmp_path / "missing.docx", append_markdown="x")
    result = office.edit_docx(path, replace=[{"find": "absent", "replace": "y"}])
    assert result["summary"] == "Found no matches to replace."


# ─────────────────────────────── Excel ───────────────────────────────


def test_write_and_read_xlsx(tmp_path: Path) -> None:
    path = tmp_path / "book.xlsx"
    result = office.write_xlsx(path, [
        {"name": "Budget", "rows": [["Item", "Cost", "Double"], ["Paper", 4, "=B2*2"], ["Pens", "12", "=B3*2"], ["Code", "00123", None]]},
        {"name": "Notes", "rows": [["just text"]], "header": False},
    ])
    assert result["summary"] == "Created a workbook with 2 sheets and 5 rows."
    assert result["sheets"] == ["Budget", "Notes"]

    import openpyxl

    book = openpyxl.load_workbook(str(path))
    ws = book["Budget"]
    assert ws["B2"].value == 4 and ws["B3"].value == 12 and isinstance(ws["B3"].value, int)
    assert ws["C2"].value == "=B2*2"
    assert ws["B4"].value == "00123"
    assert ws["A1"].font.bold and not ws["A2"].font.bold
    assert ws.freeze_panes == "A2"
    assert 8 <= ws.column_dimensions["A"].width <= 60
    assert book["Notes"].freeze_panes is None and not book["Notes"]["A1"].font.bold

    out = office.read_file(path)
    assert out["kind"] == "xlsx"
    assert "## Sheet: Budget\n\n| Item | Cost | Double |\n| --- | --- | --- |\n| Paper | 4 | =B2*2 |" in out["text"]
    assert "## Sheet: Notes" in out["text"]
    assert out["meta"]["sheets"] == [{"name": "Budget", "rows": 4, "cols": 3}, {"name": "Notes", "rows": 1, "cols": 1}]


def test_xlsx_sheet_names_are_cleaned(tmp_path: Path) -> None:
    result = office.write_xlsx(tmp_path / "n.xlsx", [{"name": "Q1/Q2: [draft]", "rows": [[1]]}, {"name": "q1-q2- -draft-", "rows": [[2]]}, {"rows": [[3]]}])
    assert result["sheets"][0] == "Q1-Q2- -draft-"
    assert result["sheets"][1] == "q1-q2- -draft- (2)"
    assert result["sheets"][2] == "Sheet3"


def test_xlsx_caps_rows_and_cols(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [[f"c{c}" for c in range(8)]] + [[r * 10 + c for c in range(8)] for r in range(1, 20)]
    office.write_xlsx(tmp_path / "big.xlsx", [{"name": "Data", "rows": rows}])
    monkeypatch.setattr(office, "MAX_TABLE_ROWS", 5)
    monkeypatch.setattr(office, "MAX_TABLE_COLS", 3)
    out = office.read_file(tmp_path / "big.xlsx")
    assert "[Showing the first 5 of 20 rows and the first 3 of 8 columns.]" in out["text"]
    assert "| c0 | c1 | c2 |" in out["text"] and "c3" not in out["text"]
    assert out["meta"]["sheets"] == [{"name": "Data", "rows": 20, "cols": 8}]


def test_edit_xlsx(tmp_path: Path) -> None:
    path = tmp_path / "edit.xlsx"
    office.write_xlsx(path, [{"name": "Data", "rows": [["Name", "Qty"], ["A", 1]]}, {"name": "Other", "rows": [["x"]]}])
    result = office.edit_xlsx(
        path,
        cells={"c1": "Total", "C2": "=B2*3"},
        append_rows=[["B", "2"], ["C", 3.5]],
        add_sheets=[{"name": "Summary", "rows": [["Key", "Value"], ["rows", 3]]}],
    )
    assert result["summary"] == "Set 2 cells in Data. Added 2 rows to Data. Added 1 sheet (Summary)."
    assert result["sheets"] == ["Data", "Other", "Summary"]

    import openpyxl

    book = openpyxl.load_workbook(str(path))
    ws = book["Data"]
    assert ws["C1"].value == "Total" and ws["C2"].value == "=B2*3"
    assert ws["A3"].value == "B" and ws["B3"].value == 2 and ws["B4"].value == 3.5
    assert book["Summary"]["A1"].font.bold

    office.edit_xlsx(path, sheet="Other", append_rows=[["y"]])
    assert openpyxl.load_workbook(str(path))["Other"]["A2"].value == "y"


def test_edit_xlsx_input_checks(tmp_path: Path) -> None:
    path = tmp_path / "e.xlsx"
    office.write_xlsx(path, [{"name": "Data", "rows": [["a"]]}])
    with pytest.raises(BadRequest, match="Nothing to change"):
        office.edit_xlsx(path)
    with pytest.raises(BadRequest, match='No sheet named "Nope"'):
        office.edit_xlsx(path, sheet="Nope", cells={"A1": 1})
    with pytest.raises(BadRequest, match="not a cell"):
        office.edit_xlsx(path, cells={"11A": 1})
    with pytest.raises(BadRequest, match="already exists"):
        office.edit_xlsx(path, add_sheets=[{"name": "data", "rows": []}])
    with pytest.raises(BadRequest, match="list of lists"):
        office.write_xlsx(tmp_path / "f.xlsx", [{"name": "S", "rows": ["not a row"]}])


# ─────────────────────────────── PowerPoint ───────────────────────────────


def test_write_and_read_pptx(tmp_path: Path) -> None:
    path = tmp_path / "deck.pptx"
    result = office.write_pptx(path, [
        {"title": "Agenda", "bullets": ["First **point**", "  a detail", "Second"], "notes": "Keep it short."},
        {"title": "Questions"},
        {"title": "Part two", "subtitle": "What comes next"},
    ], title="Team update")
    assert result["summary"] == "Created a 4-slide deck."

    from pptx import Presentation

    prs = Presentation(str(path))
    assert prs.slide_width == office.WIDE_W and prs.slide_height == office.WIDE_H
    for slide in prs.slides:
        for shape in slide.shapes:
            assert shape.left + shape.width <= prs.slide_width
            if shape.is_placeholder:
                assert shape.text_frame.text.strip(), "no empty placeholders"
    agenda = prs.slides[1]
    body = [s for s in agenda.placeholders if s.placeholder_format.idx != 0][0]
    assert [p.level for p in body.text_frame.paragraphs] == [0, 1, 0]
    assert any(r.font.bold and r.text == "point" for r in body.text_frame.paragraphs[0].runs)
    assert prs.slides[0].slide_layout.name == "Title Slide"
    assert prs.slides[2].slide_layout.name == "Title Only"

    out = office.read_file(path)
    assert out["kind"] == "pptx"
    assert out["meta"]["slides"] == 4
    assert "--- Slide 1 ---\nTitle: Team update" in out["text"]
    assert "--- Slide 2 ---\nTitle: Agenda\n- First point\n  - a detail\n- Second\nNotes: Keep it short." in out["text"]
    assert "--- Slide 4 ---\nTitle: Part two\n- What comes next" in out["text"]


def test_pptx_slide_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    office.write_pptx(tmp_path / "many.pptx", [{"title": f"Slide {n}"} for n in range(5)])
    monkeypatch.setattr(office, "MAX_SLIDES", 2)
    out = office.read_file(tmp_path / "many.pptx")
    assert out["meta"]["slides_read"] == 2
    assert "Only the first 2 of 5 slides were read." in out["text"]


def test_edit_pptx_uses_the_decks_layouts(tmp_path: Path) -> None:
    from pptx import Presentation
    from pptx.util import Pt

    # A deck of its own: 4:3 default template, a hand-set title style and
    # renamed layouts, so new slides must find layouts by their placeholders.
    prs = Presentation()
    for layout in prs.slide_layouts:
        layout.name = "Custom " + layout.name
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Existing Agenda"
    run = slide.shapes.title.text_frame.paragraphs[0].runs[0]
    run.font.size = Pt(40)
    run.font.name = "Georgia"
    slide.placeholders[1].text_frame.text = "Old point about Agenda"
    slide.notes_slide.notes_text_frame.text = "Agenda notes"
    path = tmp_path / "theirs.pptx"
    prs.save(str(path))

    result = office.edit_pptx(
        path,
        add_slides=[{"title": "Added", "bullets": ["new point"], "notes": "n"}, {"title": "Just a title"}],
        replace=[{"find": "Agenda", "replace": "Plan"}],
    )
    assert result["summary"] == "Added 2 slides. Replaced 3 matches. The deck has 3 slides."
    assert result["slides"] == 3 and result["slides_added"] == 2

    prs = Presentation(str(path))
    assert prs.slide_width == 9144000  # the deck's own size is kept
    added = prs.slides[1]
    assert added.slide_layout.name == "Custom Title and Content"
    assert prs.slides[2].slide_layout.name == "Custom Title Only"
    title_run = added.shapes.title.text_frame.paragraphs[0].runs[0]
    assert title_run.font.size == Pt(40) and title_run.font.name == "Georgia"
    text = office.read_file(path)["text"]
    assert "Title: Existing Plan" in text and "Old point about Plan" in text and "Notes: Plan notes" in text
    assert "--- Slide 2 ---\nTitle: Added\n- new point\nNotes: n" in text


def test_edit_pptx_input_checks(tmp_path: Path) -> None:
    path = tmp_path / "d.pptx"
    office.write_pptx(path, [{"title": "One"}])
    with pytest.raises(BadRequest, match="Nothing to change"):
        office.edit_pptx(path)
    with pytest.raises(BadRequest, match="bullets"):
        office.edit_pptx(path, add_slides=[{"title": "x", "bullets": "not a list"}])
    with pytest.raises(BadRequest, match="at least one slide"):
        office.write_pptx(tmp_path / "e.pptx", [])


# ─────────────────────────────── CSV ───────────────────────────────


def test_write_and_read_csv(tmp_path: Path) -> None:
    path = tmp_path / "data" / "people.csv"
    result = office.write_csv(path, [["Name", "Note"], ["Ann Example", "likes, commas"], ["Zoë", None], ["Pipe", "a|b"]])
    assert result == {"path": str(path), "kind": "csv", "summary": "Created a CSV file with 4 rows.", "rows": 4}
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")

    out = office.read_file(path)
    assert out["kind"] == "csv"
    assert out["text"].startswith("| Name | Note |\n| --- | --- |\n| Ann Example | likes, commas |\n| Zoë |  |")
    assert "| Pipe | a\\|b |" in out["text"]
    assert out["meta"]["rows"] == 4 and out["meta"]["cols"] == 2


def test_tsv_and_csv_caps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    office.write_csv(tmp_path / "t.tsv", [["a", "b"], ["1", "2"]])
    assert "\t" in (tmp_path / "t.tsv").read_text(encoding="utf-8-sig")
    assert "| a | b |" in office.read_file(tmp_path / "t.tsv")["text"]

    office.write_csv(tmp_path / "big.csv", [[str(n), "x"] for n in range(30)])
    monkeypatch.setattr(office, "MAX_TABLE_ROWS", 10)
    out = office.read_file(tmp_path / "big.csv")
    assert "[Showing the first 10 of 30 rows.]" in out["text"]
    assert "| 10 |" not in out["text"]


def test_a_title_repeated_as_the_first_heading_is_written_once(tmp_path) -> None:
    path = tmp_path / "t.docx"
    office.write_docx(path, "# Summary\n\nBody.", title="Summary")
    assert office.read_file(path)["text"].count("Summary") == 1


def _with_list_validation(path: Path) -> None:
    """A workbook whose cell A2 has a drop-down list kept the way Excel 2010+
    keeps it (an x14 extension openpyxl cannot carry)."""
    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "Orders"
    book.active["A1"] = "Status"
    book.save(str(path))
    ext = ('<extLst><ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" '
           'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
           '<x14:dataValidations count="1" xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main">'
           '<x14:dataValidation type="list"><x14:formula1><xm:f>Orders!$C$1:$C$3</xm:f></x14:formula1>'
           '<xm:sqref>A2</xm:sqref></x14:dataValidation></x14:dataValidations></ext></extLst>')
    with zipfile.ZipFile(path) as old:
        parts = {name: old.read(name) for name in old.namelist()}
    sheet = "xl/worksheets/sheet1.xml"
    parts[sheet] = parts[sheet].replace(b"</worksheet>", ext.encode() + b"</worksheet>")
    with zipfile.ZipFile(path, "w") as new:
        for name, data in parts.items():
            new.writestr(name, data)


def test_reading_a_workbook_with_excel_only_features_is_quiet(tmp_path: Path) -> None:
    path = tmp_path / "Orders.xlsx"
    _with_list_validation(path)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        text = office.read_file(path)["text"]
    assert "Status" in text


def test_editing_such_a_workbook_writes_a_copy_and_keeps_the_original(tmp_path: Path) -> None:
    path = tmp_path / "Orders.xlsx"
    _with_list_validation(path)
    before = path.read_bytes()
    result = office.edit_xlsx(path, cells={"B1": "Total"})
    assert path.read_bytes() == before, "the drop-down list is still in the original"
    assert result["path"] == str(tmp_path / "Orders (edited).xlsx")
    assert result["summary"].startswith("Orders.xlsx uses Excel features that would be lost on saving (data validation), "
                                        "so the changes are in a copy, Orders (edited).xlsx, and the original is unchanged.")
    second = office.edit_xlsx(path, cells={"B1": "Sum"})
    assert second["path"] == str(tmp_path / "Orders (edited 2).xlsx")


def test_windows_and_old_mac_line_endings_read_as_newlines(tmp_path: Path) -> None:
    (tmp_path / "crlf.md").write_bytes(b"# Hello\r\n\r\nSome notes.\r\n")
    (tmp_path / "cr.txt").write_bytes(b"one\rtwo\r")
    assert office.read_file(tmp_path / "crlf.md")["text"] == "# Hello\n\nSome notes.\n"
    assert office.read_file(tmp_path / "cr.txt")["text"] == "one\ntwo\n"


def _workbook_without_styles(path: Path) -> Path:
    """An .xlsx whose stylesheet has no cell styles, as some exporters and scripts write them."""
    import io
    import zipfile

    import openpyxl

    book = openpyxl.Workbook()
    book.active.append(["Country", "Revenue"])
    book.active.append(["Ireland", 700000])
    buffer = io.BytesIO()
    book.save(buffer)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as source, zipfile.ZipFile(path, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/styles.xml":
                data = b'<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>'
            target.writestr(item, data)
    return path


def test_a_workbook_without_styles_is_read_without_a_console_warning(tmp_path: Path) -> None:
    import warnings

    from src import memory

    path = _workbook_without_styles(tmp_path / "export.xlsx")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        text = office.read_file(path)["text"]
        rows = memory.read_table(path)
    assert "Ireland" in text and rows[1][:2] == ["Ireland", "700000"]
    assert not [w for w in caught if "style" in str(w.message)], [str(w.message) for w in caught]


# ─────────────────────────────── Numbers and long tables ───────────────────────────────


def test_numbers_are_written_no_longer_than_they_need_to_be() -> None:
    assert office.number_text(120.9278197011611) == "120.93"
    assert office.number_text(0.1088971546368489) == "0.1089"
    assert office.number_text(-0.0000123456) == "-0.00001235"
    assert office.number_text(5.0) == "5" and office.number_text(42) == "42"
    assert office.number_text(2.5) == "2.5" and office.number_text(-0.0001) == "-0.0001"
    # The cell's format can show more, and a percent format shows a percent.
    assert office.number_text(3.14159265, "0.0000") == "3.1416"
    assert office.number_text(0.1088971546368489, "0.00%") == "10.89%"
    assert office.number_text(0.5, "0%") == "50%"
    assert office.number_text(1532.7761, "#,##0") == "1532.78"
    assert office.number_text(0.25, '[Red]"x"0.000;-0.000') == "0.25"


def test_excel_values_are_read_rounded_and_text_is_left_alone(tmp_path: Path) -> None:
    import openpyxl

    path = tmp_path / "alloc.xlsx"
    book = openpyxl.Workbook()
    ws = book.active
    ws.append(["SKU", "Units", "Share", "Code", "Exact"])
    ws.append(["A-1", 762.6903632435094, 0.1088971546368489, "00123", 1.23456789])
    ws["C2"].number_format = "0.00%"
    ws["E2"].number_format = "0.00000"
    book.save(path)
    text = office.read_file(path)["text"]
    assert "| A-1 | 762.69 | 10.89% | 00123 | 1.23457 |" in text
    assert "762.6903" not in text


def _long_book(path: Path, count: int = 250) -> None:
    office.write_xlsx(path, [
        {"name": "Allocation", "rows": [["SKU", "Units"]] + [[f"SKU-{n:03}", n * 1.5] for n in range(1, count + 1)]},
        {"name": "Notes", "rows": [["note"], ["keep"]]},
    ])


def test_for_a_model_a_long_sheet_shows_its_first_rows_and_how_to_read_more(tmp_path: Path) -> None:
    path = tmp_path / "alloc.xlsx"
    _long_book(path)
    out = office.read_file(path, hints=True)
    text = out["text"]
    assert "| SKU-020 | 30 |" in text and "SKU-021" not in text
    assert "[Rows 1 to 20 of 250, counted after the header row.]" in text
    assert ("[To see other rows, read the file again with rows, like 21-120 (and sheet, for one sheet); at most 200 rows "
            "at a time. To work with every row (totals, forecasts, comparisons), use run_python with the file in "
            "input_files and openpyxl.]") in text
    assert "## Sheet: Notes\n\n| note |\n| --- |\n| keep |" in text
    assert out["meta"]["partial"] is True
    assert out["meta"]["sheets"][0] == {"name": "Allocation", "rows": 251, "cols": 2, "shown": [1, 20]}
    # Without hints (search, previews) the whole sheet is read, as before.
    whole = office.read_file(path)["text"]
    assert "| SKU-250 | 375 |" in whole and "Rows 1 to" not in whole


def test_rows_and_sheet_read_another_stretch_of_one_sheet(tmp_path: Path) -> None:
    path = tmp_path / "alloc.xlsx"
    _long_book(path)
    text = office.read_file(path, hints=True, sheet="allocation", rows="21-23")["text"]
    assert text.startswith("## Sheet: Allocation\n\n| SKU | Units |\n| --- | --- |\n| SKU-021 | 31.5 |\n| SKU-022 | 33 |\n| SKU-023 | 34.5 |")
    assert "[Rows 21 to 23 of 250, counted after the header row.]" in text
    assert "like 24-123" in text and "Notes" not in text
    # A stretch is at most 200 rows, and one past the end says so.
    assert office.parse_rows("1-1000") == (1, 200) and office.parse_rows("30") == (30, 30) and office.parse_rows("30-") == (30, 229)
    past = office.read_file(path, hints=True, sheet="Allocation", rows="400-410")["text"]
    assert "[There are 250 rows after the header row, so none from row 400.]" in past
    with pytest.raises(BadRequest, match=r"has no sheet called Totals\. Its sheets: Allocation, Notes\."):
        office.read_file(path, sheet="Totals")
    with pytest.raises(BadRequest, match=r"rows looks like 21-120"):
        office.read_file(path, rows="the rest")
    with pytest.raises(BadRequest, match=r"the last row comes after the first"):
        office.read_file(path, rows="9-3")
    note = tmp_path / "n.md"
    note.write_text("hi")
    with pytest.raises(BadRequest, match=r"sheet and rows are for Excel and CSV files\."):
        office.read_file(note, rows="1-2")


def test_csv_long_decimals_are_rounded_and_a_long_csv_is_outlined(tmp_path: Path) -> None:
    path = tmp_path / "rr.csv"
    lines = ["sku,rate,version,price"] + [f"S{n},{n / 7},3.10,19.99" for n in range(1, 231)]
    path.write_text("\n".join(lines) + "\n")
    text = office.read_file(path, hints=True)["text"]
    assert "| S1 | 0.1429 | 3.10 | 19.99 |" in text and "| S8 | 1.14 | 3.10 | 19.99 |" in text
    assert "[Rows 1 to 20 of 230, counted after the header row.]" in text and "| S21 |" not in text
    assert "input_files and the csv module.]" in text
    assert "| S230 | 32.86 |" in office.read_file(path, hints=True, rows="230")["text"]
