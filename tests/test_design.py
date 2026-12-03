"""Design rules that a test can hold:

- colours live in the token blocks of athena.css, nowhere else;
- the AI colours (--c1 to --c5) are used only under .ai or .app-content;
- no colour literals in the JavaScript;
- copy: no em dashes and no curly quotes in what people read.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = ROOT / "static" / "css" / "athena.css"
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(")


def _strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) for each rule, with @media blocks opened up."""
    out: list[tuple[str, str]] = []
    depth = 0
    start = 0
    selector = ""
    stack: list[str] = []
    for i, ch in enumerate(css):
        if ch == "{":
            head = css[start:i].strip()
            if head.startswith("@"):
                stack.append(head)
            else:
                selector = head
            depth += 1
            start = i + 1
        elif ch == "}":
            if selector:
                out.append((selector, css[start:i]))
                selector = ""
            elif stack:
                stack.pop()
            depth -= 1
            start = i + 1
    return out


def test_colours_only_in_token_blocks() -> None:
    hits = []
    for selector, body in _rules(_strip_comments(CSS.read_text(encoding="utf-8"))):
        is_token_block = selector in (":root", ':root, [data-theme="light"]', '[data-theme="dark"]')
        if COLOUR.search(body) and not is_token_block:
            hits.append(selector)
    assert not hits, f"colour literals outside the tokens: {hits}"


def test_ai_colours_only_inside_model_output() -> None:
    hits = []
    for selector, body in _rules(_strip_comments(CSS.read_text(encoding="utf-8"))):
        if re.search(r"var\(--c[1-5]", body) and not all(".ai" in s or ".app-content" in s for s in selector.split(",")):
            hits.append(selector)
    assert not hits, f"AI colours used in the app's own chrome: {hits}"


def test_both_themes_define_the_same_tokens() -> None:
    rules = dict(_rules(_strip_comments(CSS.read_text(encoding="utf-8"))))
    light = set(re.findall(r"(--[\w-]+)\s*:", rules[':root, [data-theme="light"]']))
    dark = set(re.findall(r"(--[\w-]+)\s*:", rules['[data-theme="dark"]']))
    assert light == dark and len(light) > 15


def test_no_colour_literals_in_js() -> None:
    hits = [str(p.relative_to(ROOT)) for p in (ROOT / "static" / "js").rglob("*.js") if COLOUR.search(p.read_text(encoding="utf-8"))]
    assert not hits, hits


def _copy_files() -> list[Path]:
    files = [*(ROOT / "static").rglob("*.js"), *(ROOT / "static").rglob("*.html"), *(ROOT / "static").rglob("*.css")]
    files += [ROOT / "README.md", ROOT / "docs" / "PLAN.md", ROOT / "CONTRIBUTING.md"]
    return [f for f in files if f.is_file()]


def test_no_em_dashes_or_curly_quotes() -> None:
    hits = []
    for path in _copy_files():
        text = path.read_text(encoding="utf-8")
        for ch, name in (("—", "em dash"), ("‘", "curly quote"), ("’", "curly quote"), ("“", "curly quote"), ("”", "curly quote")):
            if ch in text:
                hits.append(f"{path.relative_to(ROOT)}: {name}")
    assert not hits, hits


def test_the_name_is_athena_lite() -> None:
    index = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "<title>Project Athena</title>" in index


def test_html_mail_sits_on_a_light_sheet_in_dark_mode() -> None:
    # Mail sets its own dark text; on the dark page it would be unreadable.
    rules = dict(_rules(_strip_comments(CSS.read_text(encoding="utf-8"))))
    dark = rules['[data-theme="dark"] .mailhtml']
    assert "background: var(--sheet)" in dark and "--ink: var(--sheet-ink)" in dark and "color-scheme: light" in dark
    for block in (':root, [data-theme="light"]', '[data-theme="dark"]'):
        assert "--sheet:" in rules[block] and "--sheet-ink:" in rules[block]
    assert "background" not in rules[".mailhtml"], "light mode keeps the page as it is"


def test_narrow_windows_keep_every_pane_usable() -> None:
    """At about 800 px the panes get thinner instead of pushing the page off
    screen: Mail shows the open message in place of the list (with a way back),
    the Vault drops its links pane, and Calendar and Agents wrap their headers."""
    css = _strip_comments(CSS.read_text(encoding="utf-8"))

    def block(width: int) -> str:
        found = re.findall(r"@media \(max-width: " + str(width) + r"px\) \{(.*?)\n\}", css, re.S)
        return "\n".join(found)

    assert ".mail-back { display: none;" in css
    narrow = block(880)
    assert ".mail-back { display: inline-grid; }" in narrow
    assert ".mail:not(:has(> .mail-reader > .mail-empty)) > .mail-list { display: none; }" in narrow
    assert ".vault-aside { display: none; }" in block(960)
    middle = block(1080)
    assert ".calhead { flex-wrap: wrap;" in middle and ".ag-head { flex-wrap: wrap;" in middle
