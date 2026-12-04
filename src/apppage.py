"""An app's page: checked before it is saved, and wrapped with the kit when it is shown.

The page runs in a frame with `sandbox="allow-scripts"` (an opaque origin:
no cookies, no storage, no reading the parent) and this policy, sent as a
header and repeated in the page: script and style only inline, images only
`data:` and `blob:`, and no connections at all. The kit's stylesheet and
script are read from `src/appkit/` and inlined, because a page with no
origin and `connect-src 'none'` can load nothing by URL. Project Athena's own
colour tokens (the token blocks of `static/css/athena.css`) are inlined too,
so an app follows light and dark like the rest of the app.

`clean_page` is the check on what a model wrote (and on any page saved):
it must be a page that uses the kit, with no addresses on the internet.
Links, embeds and loads from elsewhere are taken out, network calls in the
script are turned into a call that fails with a plain message, and what was
taken out is listed so the person can see it.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

from core.exceptions import BadRequest

ROOT = Path(__file__).resolve().parent.parent
KIT_DIR = Path(__file__).resolve().parent / "appkit"
KIT_CSS = KIT_DIR / "kit.css"
KIT_JS = KIT_DIR / "kit.js"
TEMPLATES = KIT_DIR / "templates"
ATHENA_CSS = ROOT / "static" / "css" / "athena.css"

#: What the framed page may do: run its own inline script and style, show
#: its own data: and blob: images, and reach nothing. `sandbox` makes the
#: page sandboxed even when it is opened on its own in a tab.
POLICY = "; ".join([
    "default-src 'none'",
    "script-src 'unsafe-inline'",
    "style-src 'unsafe-inline'",
    "img-src data: blob:",
    "media-src data: blob:",
    "font-src data:",
    "connect-src 'none'",
    "object-src 'none'",
    "frame-src 'none'",
    "child-src 'none'",
    "worker-src 'none'",
    "manifest-src 'none'",
    "frame-ancestors 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "sandbox allow-scripts",
])
#: The same policy as a <meta> (sandbox and frame-ancestors only work as a header).
META_POLICY = "; ".join(p for p in POLICY.split("; ") if not p.startswith(("sandbox", "frame-ancestors")))

MAX_PAGE_CHARS = 400_000
MIN_PAGE_CHARS = 40

_SCRIPT_END = re.compile(r"</script", re.IGNORECASE)
_STYLE_END = re.compile(r"</style", re.IGNORECASE)


@functools.lru_cache(maxsize=16)
def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def refresh_cache() -> None:
    _read.cache_clear()
    tokens.cache_clear()


@functools.lru_cache(maxsize=1)
def tokens() -> str:
    """The token blocks of athena.css, for the frame."""
    css = _read(str(ATHENA_CSS))
    match = re.search(r"/\* -+ Tokens -+ \*/(.*?)/\* -+ Base -+ \*/", css, re.S)
    return match.group(1).strip() if match else ""


def template(kind: str) -> str:
    path = TEMPLATES / f"{kind}.html"
    if not re.fullmatch(r"[a-z]+", kind or "") or not path.is_file():
        raise BadRequest("There is no template of that kind.")
    return path.read_text(encoding="utf-8")


# ─────────────────────────────── Reading what the model wrote ───────────────────────────────

_FENCE = re.compile(r"```[ \t]*(?:html|HTML|htm)?[ \t]*\r?\n(.*?)(?:\r?\n)?```", re.S)
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)


def extract_html(answer: str) -> str:
    """The page out of a model's answer: the largest fenced block, or the
    answer itself from its first tag. A block that was never closed (the
    answer was cut off) is taken as it is."""
    text = _THINK.sub("", answer or "").strip()
    blocks = [m.group(1) for m in _FENCE.finditer(text)]
    if blocks:
        return max(blocks, key=len).strip()
    opened = re.search(r"```[ \t]*(?:html|HTML|htm)?[ \t]*\r?\n", text)
    if opened:
        return text[opened.end():].strip()
    start = text.find("<")
    return text[start:].strip() if start >= 0 else ""


# ─────────────────────────────── The check ───────────────────────────────

#: Calls that would reach out, and what they become. `athena.offline` throws
#: "Apps have no network access", so the page says why instead of hanging.
_NETWORK_CALLS = [
    (re.compile(r"(?<![\w$.])(?<!function )(?:(?:window|self|globalThis)\.)?fetch\s*\("), "athena.offline("),
    (re.compile(r"\bnew\s+(?:window\.)?(?:XMLHttpRequest|WebSocket|EventSource|RTCPeerConnection|webkitRTCPeerConnection|Worker|SharedWorker)\s*\("),
     "new athena.offline("),
    (re.compile(r"(?<![\w$.])navigator\.sendBeacon\s*\("), "athena.offline("),
    (re.compile(r"(?<![\w$.])importScripts\s*\("), "athena.offline("),
    (re.compile(r"(?<![\w$.])import\s*\("), "athena.offline("),
    (re.compile(r"(?<![\w$.])window\.open\s*\("), "athena.offline("),
    (re.compile(r"(?<![\w$.])navigator\.serviceWorker\b"), "athena.offlineValue"),
]
_STORAGE = re.compile(r"(?<![\w$.])(?:window\.)?(localStorage|sessionStorage|document\.cookie)\b")

_EXTERNAL = re.compile(r"""^\s*(?:[a-z][a-z0-9+.-]*:|//|\\\\)""", re.I)
_SAFE_SCHEMES = re.compile(r"^\s*(?:data:|blob:|#|javascript:void\(0\);?\s*$)", re.I)
_URL_IN_TEXT = re.compile(r"""(?:https?:)?//(?!www\.w3\.org/)[A-Za-z0-9.-]+\.[A-Za-z]{2,}[^\s'"`)<>]*""")

_DROP_TAGS = re.compile(
    r"<\s*(link|base|meta|iframe|frame|frameset|object|embed|applet|portal|form)\b[^>]*?(?:/>|>(?:.*?<\s*/\s*\1\s*>)?)",
    re.I | re.S)
_FORM_TAGS = re.compile(r"<\s*/?\s*form\b[^>]*>", re.I)
_SCRIPT_TAG = re.compile(r"<script\b(?P<attrs>[^>]*)>(?P<code>.*?)</script\s*>", re.I | re.S)
_STYLE_TAG = re.compile(r"<style\b(?P<attrs>[^>]*)>(?P<css>.*?)</style\s*>", re.I | re.S)
_URL_ATTR = re.compile(
    r"""\s(?P<name>src|href|srcset|action|formaction|poster|data|background|xlink:href|ping|cite|longdesc|manifest|codebase)\s*=\s*(?P<q>["']?)(?P<value>[^"'>\s]*)(?P=q)""",
    re.I)
_CSS_URL = re.compile(r"""url\(\s*(['"]?)(?P<value>[^'")]*)\1\s*\)""", re.I)
_CSS_IMPORT = re.compile(r"@import\b[^;]*;?", re.I)
_SRC_ON_SCRIPT = re.compile(r"\ssrc\s*=", re.I)
_TAG = re.compile(r"<[A-Za-z][^>]*>")
_HANDLER = re.compile(r"""(\son[a-z]+\s*=\s*)("[^"]*"|'[^']*')""", re.I)

#: What makes a page an app page: a call into the kit, or its classes.
_USES_KIT = re.compile(r"\bathena\.\w+|class\s*=\s*[\"'][^\"']*\b(?:app|card|tiles|tile|btn|list|field|input|table)\b", re.I)


def _clean_css(css: str, notes: set[str]) -> str:
    if _CSS_IMPORT.search(css):
        notes.add("a style import")
        css = _CSS_IMPORT.sub("", css)

    def url(match: re.Match[str]) -> str:
        value = match.group("value").strip()
        if not value or _SAFE_SCHEMES.match(value):
            return match.group(0)
        notes.add("a style that loads from elsewhere")
        return "none"

    return _CSS_URL.sub(url, css)


def _clean_script(code: str, notes: set[str]) -> str:
    for pattern, replacement in _NETWORK_CALLS:
        if pattern.search(code):
            notes.add("a network call")
            code = pattern.sub(replacement, code)
    if _STORAGE.search(code):
        notes.add("browser storage (apps save with athena.save)")
        code = _STORAGE.sub(lambda m: "athena.cookie" if m.group(1) == "document.cookie" else "athena.memory", code)
    if _URL_IN_TEXT.search(code):
        notes.add("an internet address")
        code = _URL_IN_TEXT.sub("about:blank", code)
    return _SCRIPT_END.sub("<\\/script", code)


def clean_page(html: str) -> tuple[str, list[str]]:
    """`(page, notes)`: the page with everything that would reach out taken
    out, and what was taken out. BadRequest when it is not an app page."""
    text = str(html or "").replace("\x00", "")
    if len(text) > MAX_PAGE_CHARS:
        raise BadRequest("The page is too large (over 400,000 characters).")
    if len(text.strip()) < MIN_PAGE_CHARS or "<" not in text:
        raise BadRequest("The answer had no page in it.")
    notes: set[str] = set()
    kept: list[str] = []

    # Scripts and styles are set aside first, so the markup rules below never
    # read code, and the code rules never read markup.
    def script(match: re.Match[str]) -> str:
        attrs = match.group("attrs") or ""
        if _SRC_ON_SCRIPT.search(attrs):
            notes.add("a script loaded from a file")
            return ""
        attrs = re.sub(r"\stype\s*=\s*([\"']?)module\1", "", attrs, flags=re.I)
        kept.append(f"<script{attrs}>{_clean_script(match.group('code'), notes)}</script>")
        return f"\x00{len(kept) - 1}\x00"

    def style(match: re.Match[str]) -> str:
        css = _STYLE_END.sub("<\\/style", _clean_css(match.group("css"), notes))
        kept.append("<style" + match.group("attrs") + ">" + css + "</style>")
        return f"\x00{len(kept) - 1}\x00"

    text = _SCRIPT_TAG.sub(script, text)
    if re.search(r"<script\b", text, re.I):
        raise BadRequest(f"The page stops partway through its script ({len(text):,} characters): the model ran out of room "
                         "before it finished writing. The page was not changed. Change it in smaller edits, and keep data "
                         "in data files instead of in the page.")
    text = _STYLE_TAG.sub(style, text)

    # Whole tags that load, embed or send: gone.
    def drop(match: re.Match[str]) -> str:
        notes.add({"link": "a link to a file", "base": "a base address", "meta": "a meta tag", "form": "a form that sends"}.get(
            match.group(1).lower(), "an embedded page"))
        if match.group(1).lower() == "form":
            # Keep what is inside a form; only the sending goes.
            return _FORM_TAGS.sub("", match.group(0))
        return ""

    text = _DROP_TAGS.sub(drop, text)
    if _FORM_TAGS.search(text):
        notes.add("a form that sends")
        text = _FORM_TAGS.sub("", text)

    # Attributes that point somewhere: only data:, blob: and #anchors stay.
    def attr(match: re.Match[str]) -> str:
        value = match.group("value")
        if _SAFE_SCHEMES.match(value):
            return match.group(0)
        notes.add("an internet address" if _EXTERNAL.match(value) else "a link to a file")
        return ""

    def tag(match: re.Match[str]) -> str:
        inside = _URL_ATTR.sub(attr, match.group(0))
        inside = re.sub(r"""\sstyle\s*=\s*(["'])(.*?)\1""", lambda m: " style=" + m.group(1) + _clean_css(m.group(2), notes) + m.group(1),
                        inside, flags=re.S)
        # Inline handlers are script too.
        return _HANDLER.sub(lambda m: m.group(1) + m.group(2)[0] + _clean_script(m.group(2)[1:-1], notes) + m.group(2)[0], inside)

    text = _TAG.sub(tag, text)
    text = re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], text)

    if not _USES_KIT.search(text):
        raise BadRequest("The page does not use the app kit, so it was not saved. Try again.")
    return text, [f"Took out {w}." for w in sorted(notes)]


# ─────────────────────────────── Showing it ───────────────────────────────

_PLAIN_ATTRS = re.compile(r"^\s*(type\s*=\s*[\"']?(text/javascript|application/javascript)[\"']?\s*)?$", re.I)


def guard_scripts(html: str) -> str:
    """Wrap the page's own script in try/catch, so an error reaches the app
    with its message (a sandboxed frame reports uncaught errors as the bare
    "Script error." in some browsers). Only a page with exactly one plain
    inline script is wrapped: a try block scopes `let` and `const`, and two
    scripts sharing them would break."""
    found = list(_SCRIPT_TAG.finditer(html))
    if len(found) != 1 or not _PLAIN_ATTRS.match(found[0].group("attrs") or ""):
        return html
    match = found[0]
    code = match.group("code")
    if re.search(r"^\s*(import|export)\b", code, re.M):
        return html
    wrapped = "\ntry {\n" + code + "\n} catch (error) { athena.fail(error, \"page script\"); }\n"
    return html[: match.start("code")] + wrapped + html[match.end("code"):]


def _parts(html: str) -> tuple[str, str]:
    """A page written as a whole document is unwrapped into what was in its
    <head> and its <body>, so the kit comes first. A fragment is used as is."""
    text = html or ""
    head = ""
    found = re.search(r"<head[^>]*>(.*?)</head>", text, re.I | re.S)
    if found:
        head = found.group(1)
        head = re.sub(r"<title[^>]*>.*?</title>", "", head, flags=re.I | re.S)
    body = re.search(r"<body[^>]*>(.*?)</body>", text, re.I | re.S)
    if body:
        return head, body.group(1)
    if found:
        text = text[found.end():]
    text = re.sub(r"</?html[^>]*>|<!doctype[^>]*>|</?body[^>]*>", "", text, flags=re.I)
    return head, text


def _escape(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def render(html: str, *, theme: str = "light", title: str = "App") -> str:
    head, body = _parts(guard_scripts(html))
    theme = "dark" if theme == "dark" else "light"
    kit_js = _SCRIPT_END.sub("<\\/script", _read(str(KIT_JS)))
    return "\n".join([
        "<!doctype html>",
        f'<html lang="en" data-theme="{theme}">',
        "<head>",
        '<meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{_escape(META_POLICY)}">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_escape(title)}</title>",
        "<style>" + tokens() + "\n" + _read(str(KIT_CSS)) + "</style>",
        "<script>" + kit_js + "</script>",
        head,
        "</head>",
        '<body class="app-content">',
        body,
        "<script>athena.start();</script>",
        "</body>",
        "</html>",
    ])


#: Marks a page that is only a stand-in, so the next change writes it from scratch.
EMPTY_MARK = "<!-- athena:empty -->"


def empty_page(text: str) -> str:
    """A page for an app the model is still writing (or that has none)."""
    return f'{EMPTY_MARK}\n<main class="app"><div class="empty"><p>{_escape(text)}</p></div></main>\n<script>athena.onData(function () {{}});</script>\n'


# ─────────────────────────── On a phone ───────────────────────────
#
# A page fits a phone when nothing in it is wider than a phone, nothing only
# shows on hover, and tables scroll sideways. `phone_check` looks for the
# usual ways a page breaks on a narrow screen. It reads the page's own
# <style>, its style attributes and the style objects in its script; rules
# under `@media (min-width: ...)` only apply to larger screens and are left
# out. It is a hint for the model and a mark in Apps, never a refusal.

#: Wider than this is wider than a phone held upright.
PHONE_MAX_PX = 420
#: Fixed grid tracks wider than this leave no room for the rest.
PHONE_GRID_PX = 340

_STYLE_BLOCK = re.compile(r"<style\b[^>]*>(.*?)</style>", re.IGNORECASE | re.DOTALL)
_STYLE_ATTR = re.compile(r"""\bstyle\s*=\s*("[^"]*"|'[^']*')""", re.IGNORECASE)
_SCRIPT_BLOCK = re.compile(r"<script\b[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_FIXED_WIDTH = re.compile(r"""(?<![\w-])(min-width|minWidth|width)\s*:\s*["']?\s*(\d+(?:\.\d+)?)px""", re.IGNORECASE)
_GRID_COLS = re.compile(r"""grid-template-columns\s*:\s*["']?([^;}"'\n]+)""", re.IGNORECASE)
_GRID_FN = re.compile(r"\b(?:minmax|min|max|clamp|fit-content)\([^()]*(?:\([^()]*\)[^()]*)*\)", re.IGNORECASE)
_REPEAT = re.compile(r"repeat\(\s*(\d+)\s*,\s*([^()]*)\)", re.IGNORECASE)
_PX = re.compile(r"(\d+(?:\.\d+)?)px")
_REVEAL = re.compile(r"display\s*:\s*(?!none)\w|visibility\s*:\s*visible|opacity\s*:\s*(?:1(?:\.0*)?\b|0?\.[1-9])", re.IGNORECASE)
#: A hover on one element that changes another (`.row:hover .actions`): what it shows is out of reach on a phone.
_HOVER_OTHER = re.compile(r":hover\b[^,]*?(?:\s*[>+~]\s*|\s+)[.#\w\[*]")
_TABLE_TAG = re.compile(r"<table\b|\bh\(\s*[\"']table[\"']", re.IGNORECASE)


def _media_blocks(css: str) -> list[tuple[str, int, int]]:
    """Each top-level @media rule: its condition and where its body starts and ends."""
    out = []
    for match in re.finditer(r"@media\b([^{]*)\{", css, re.IGNORECASE):
        depth, i = 1, match.end()
        while i < len(css) and depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append((match.group(1).lower(), match.end(), i))
    return out


def _for_phones(css: str) -> str:
    """The CSS with the rules that only apply to wide screens (or to a mouse) taken out."""
    css = _COMMENT.sub("", css)
    cut = []
    for cond, start, end in _media_blocks(css):
        wide = "min-width" in cond and "max-width" not in cond
        if wide or "hover: hover" in cond.replace("hover:hover", "hover: hover") or "pointer: fine" in cond:
            cut.append((css.rfind("@media", 0, start), end))
    for start, end in sorted(cut, reverse=True):
        css = css[:start] + css[end:]
    return re.sub(r"@media\b[^{]*\{", "", css, flags=re.IGNORECASE)


def _grid_px(value: str) -> float:
    """The px of a grid-template-columns value that cannot shrink."""
    value = _GRID_FN.sub(" ", value)
    value = _REPEAT.sub(lambda m: " ".join([m.group(2)] * min(int(m.group(1)), 24)), value)
    return sum(float(n) for n in _PX.findall(value))


def _phone_problems(html: str) -> list[tuple[str, str]]:
    """What would break this page on a phone: ("no", text) when it cannot work there, ("maybe", text) when it may."""
    text = html or ""
    if not text.strip() or EMPTY_MARK in text:
        return []
    styles = [_for_phones(s) for s in _STYLE_BLOCK.findall(text)]
    attrs = [a[1:-1] for a in _STYLE_ATTR.findall(text)]
    scripts = _SCRIPT_BLOCK.findall(text)
    found: list[tuple[str, str]] = []

    widths = []
    for chunk in [*styles, *attrs, *scripts]:
        for prop, num in _FIXED_WIDTH.findall(chunk):
            if float(num) > PHONE_MAX_PX:
                widths.append(f"{'min-width' if prop.lower() == 'minwidth' else prop.lower()}: {num.rstrip('0').rstrip('.') if '.' in num else num}px")
    if widths:
        shown = ", ".join(dict.fromkeys(widths))
        found.append(("no", f"A fixed width wider than a phone ({shown}). Use max-width or a percent."))

    for chunk in [*styles, *attrs, *scripts]:
        if any(_grid_px(v) > PHONE_GRID_PX for v in _GRID_COLS.findall(chunk)):
            found.append(("no", "Grid columns with fixed widths. Use repeat(auto-fit, minmax(min(220px, 100%), 1fr)) or the cols class."))
            break

    for css in styles:
        hover = False
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
            if any(_HOVER_OTHER.search(sel) for sel in match.group(1).split(",")) and _REVEAL.search(match.group(2)):
                hover = True
                break
        if hover:
            found.append(("maybe", "Something only shows on hover, and a phone has no hover. Show it always, or on a tap."))
            break

    if _TABLE_TAG.search(text) and "table-wrap" not in text:
        found.append(("maybe", "A table with no table-wrap around it. Put it in a div with class table-wrap so it scrolls sideways, or use athena.table."))
    return found


def phone_check(html: str) -> list[str]:
    """What would break this page on a phone, in plain words; empty when it fits."""
    return [words for _, words in _phone_problems(html)]


def fits_phone(html: str) -> bool:
    return not phone_check(html)


def phone_fit(html: str) -> str:
    """"fits", "maybe" (only small problems, such as a hover) or "no" (something wider than a phone)."""
    kinds = {kind for kind, _ in _phone_problems(html)}
    return "no" if "no" in kinds else "maybe" if kinds else "fits"


#: A main element narrower than this was written for a phone, not for a computer.
COMPUTER_MIN_PX = 600
_MAIN_RULE = re.compile(r"(?:^|[\s,}])(?:main|\.app)(?![\w-])[^{},]*\{([^{}]*)\}", re.IGNORECASE)
_MAIN_TAG = re.compile(r"<main\b[^>]*>", re.IGNORECASE)
_MAX_WIDTH = re.compile(r"(?<![\w-])max-width\s*:\s*(\d+(?:\.\d+)?)px", re.IGNORECASE)


def fits_computer(html: str) -> bool:
    """False only for a page written for a phone: its main element kept under COMPUTER_MIN_PX wide."""
    text = html or ""
    bodies = []
    for css in _STYLE_BLOCK.findall(text):
        bodies += [m.group(1) for m in _MAIN_RULE.finditer(_COMMENT.sub("", css))]
    for tag in _MAIN_TAG.findall(text):
        bodies += [a[1:-1] for a in _STYLE_ATTR.findall(tag)]
    return not any(float(n) < COMPUTER_MIN_PX for body in bodies for n in _MAX_WIDTH.findall(body))


# ─────────────────────────── Diagrams and small apps in a chat answer ───────────────────────────

#: What a ```widget block in an answer runs in (static/js/chatui/answerframe.js): an app page with the
#: kit and the same policy, whose body waits for the block's HTML from the chat by message. The
#: HTML is never part of this response, so the page is the same for every block.
WIDGET_PAGE = r"""<head><style>
html, body { margin: 0; background: transparent !important; }
#widget { padding: 14px; }
#widget > svg, #widget svg.diagram { display: block; width: 100%; max-width: 500px; height: auto; margin: 0 auto; }
svg text { fill: var(--ink); font-family: var(--sans, system-ui, sans-serif); font-size: 15px; }
svg .box { fill: var(--surface); stroke: var(--line-2); stroke-width: 1; }
svg .muted { fill: var(--ink-3); }
svg .line { stroke: var(--ink-3); stroke-width: 1.5; fill: none; }
svg .c1 { stroke: var(--c1); } svg .c2 { stroke: var(--c2); } svg .c3 { stroke: var(--c3); }
svg .c4 { stroke: var(--c4); } svg .c5 { stroke: var(--c5); }
svg .fill-c1 { fill: var(--c1-bg); stroke: var(--c1); } svg .fill-c2 { fill: var(--c2-bg); stroke: var(--c2); }
svg .fill-c3 { fill: var(--c3-bg); stroke: var(--c3); } svg .fill-c4 { fill: var(--c4-bg); stroke: var(--c4); }
svg .fill-c5 { fill: var(--c5-bg); stroke: var(--c5); }
svg text.c1 { fill: var(--c1); stroke: none; } svg text.c2 { fill: var(--c2); stroke: none; }
svg text.c3 { fill: var(--c3); stroke: none; } svg text.c4 { fill: var(--c4); stroke: none; }
svg text.c5 { fill: var(--c5); stroke: none; }
</style></head>
<body><div id="widget"></div>
<script>
(function () {
  var box = document.getElementById("widget");
  var shown = false;
  function size() {
    var height = Math.ceil(box.getBoundingClientRect().height);
    window.parent.postMessage({ type: "athena:size", height: height }, "*");
  }
  function show(html) {
    shown = true;
    box.innerHTML = html;
    // Scripts set by innerHTML do not run; each is made again, in order.
    Array.prototype.slice.call(box.querySelectorAll("script")).forEach(function (old) {
      var code = document.createElement("script");
      code.textContent = old.textContent;
      old.replaceWith(code);
    });
    // A diagram is as tall as its viewBox says, not the 150 px a browser gives an SVG by default.
    Array.prototype.slice.call(box.querySelectorAll("svg[viewBox]")).forEach(function (svg) {
      var v = (svg.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
      if (v.length === 4 && v[2] > 0 && v[3] > 0 && !svg.hasAttribute("height")) svg.style.aspectRatio = v[2] + " / " + v[3];
    });
    if (window.ResizeObserver) new ResizeObserver(size).observe(box);
    size();
    setTimeout(size, 200);
  }
  window.addEventListener("message", function (event) {
    if (event.source !== window.parent || shown) return;
    var m = event.data;
    if (m && m.type === "athena:widget" && typeof m.html === "string") {
      try { show(m.html); } catch (error) { athena.fail(error, "widget"); }
    }
  });
})();
</script></body>"""


def widget_page(theme: str = "light") -> str:
    """The frame a diagram or small app from a chat answer is shown in."""
    return render(WIDGET_PAGE, theme=theme, title="Answer")
