"""HTML mail, made safe to look at.

Mail is the most hostile input Athena accepts. Everything else in the app is
either something you typed or something a model you chose said; a message is
written by a stranger who wants something from you. So this module assumes the
markup is adversarial and is built so that the *shape* of the output cannot
carry an attack, rather than trying to spot attacks in the input.

**It never returns a string of HTML.** `sanitise()` returns a tree of plain
dicts, `{"t": "p", "a": {...}, "c": [...]}`, and the browser builds real
elements from it with `createElement` and `textContent`. There is no
`innerHTML` at either end. That is the same rule `dom.js::h()` has followed
since the first commit: a renderer that never parses markup cannot be tricked
into parsing markup. A sanitiser that emits a string is one regex away from
being a bypass; a sanitiser that emits a node list is not, because the string
never exists.

**Unknown tags are unwrapped, not dropped.** `<foo>hello</foo>` renders as
"hello". Dropping unknown elements wholesale is how a sanitiser quietly eats
the content of a message it did not recognise; unwrapping keeps the words and
loses only the styling. The elements that *are* dropped with their contents
are the ones with no legitimate use in a message, script, iframe, form,
object, and friends.

**Remote content is recorded, never emitted.** Every `src` pointing off the
machine becomes a placeholder plus an entry in `remote`. Nothing about the
returned tree can cause a network request; loading them is a second, explicit
act (see `routes/mail_routes.py`, which proxies by *index* so no URL from a
message is ever handed back to the fetcher).

**Inline parts are safe by definition.** A `cid:` image arrived inside the
message you already downloaded. Rendering it tells the sender nothing, so
those resolve immediately even while remote content is blocked, which is why
most newsletters still look like themselves in blocked mode.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

#: Elements kept, with their children.
#:
#: Layout tables are on the list because mail is *made* of layout tables and
#: dropping them turns a newsletter into a column of orphaned words. They are
#: harmless: a table cannot execute, request or navigate.
ALLOWED_TAGS = {
    "a", "abbr", "b", "big", "blockquote", "br", "caption", "center", "cite",
    "code", "col", "colgroup", "dd", "del", "div", "dl", "dt", "em", "figcaption",
    "figure", "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img",
    "ins", "kbd", "li", "mark", "ol", "p", "pre", "q", "s", "samp", "small",
    "span", "strike", "strong", "sub", "sup", "table", "tbody", "td", "tfoot",
    "th", "thead", "tr", "tt", "u", "ul", "var", "wbr",
}

#: Elements dropped **with everything inside them**.
#:
#: The test for this list is not "is it dangerous" but "does a message ever
#: legitimately need it". `<style>` is on it despite being harmless-looking:
#: a stylesheet can address the whole document, and `@import` is a network
#: request wearing a hat.
#: `html` and `body` are deliberately **absent**. They are unwrapped like any
#: other unrecognised element. Dropping them with their subtree, which the
#: first version of this list did, deletes the entire message, and every
#: real message has both.
DROP_SUBTREE = {
    "applet", "audio", "base", "button", "canvas", "embed", "form",
    "frame", "frameset", "head", "iframe", "input", "link", "map",
    "math", "meta", "noembed", "noframes", "noscript", "object", "option",
    "param", "script", "select", "source", "style", "svg", "template",
    "textarea", "title", "track", "video", "xml",
}

#: Elements that never have children.
VOID = {"br", "col", "hr", "img", "wbr"}

#: Attributes kept, by element. Everything else goes, which includes every
#: `on*` handler without having to enumerate them, an allow-list does not
#: have to keep up with the platform.
ALLOWED_ATTRS: dict[str, set[str]] = {
    "*": {"style", "title", "dir", "lang", "align"},
    "a": {"href"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan", "valign", "bgcolor", "width", "height"},
    "th": {"colspan", "rowspan", "valign", "bgcolor", "width", "height"},
    "table": {"cellpadding", "cellspacing", "border", "bgcolor", "width"},
    "tr": {"valign", "bgcolor"},
    "col": {"span", "width"},
    "colgroup": {"span", "width"},
    "ol": {"start", "type"},
    "font": {"color", "face", "size"},
    "blockquote": {"cite"},
}

#: CSS properties kept. Chosen for "makes the message legible" rather than
#: "makes the message look exactly as designed", anything that can move
#: content out of its box or over the app's own chrome is absent.
ALLOWED_STYLE = {
    "background", "background-color", "border", "border-bottom", "border-collapse",
    "border-color", "border-left", "border-radius", "border-right", "border-style",
    "border-top", "border-width", "color", "font", "font-family", "font-size",
    "font-style", "font-variant", "font-weight", "height", "letter-spacing",
    "line-height", "list-style", "list-style-type", "margin", "margin-bottom",
    "margin-left", "margin-right", "margin-top", "max-height", "max-width",
    "min-height", "min-width", "padding", "padding-bottom", "padding-left",
    "padding-right", "padding-top", "text-align", "text-decoration",
    "text-transform", "vertical-align", "white-space", "width", "word-break",
}

#: Rejected anywhere in a declaration value. `url()` is the important one: it
#: is a network request expressed as a colour.
STYLE_POISON = re.compile(r"(?i)(url\s*\(|expression|javascript:|@import|behaviou?r\s*:|-moz-binding)")

#: A style value is a short run of ordinary CSS characters. Anything with a
#: brace, a backslash or a comment marker is not a declaration, it is an
#: escape attempt.
STYLE_VALUE = re.compile(r"^[a-zA-Z0-9\s#%.,()/'\"_+-]{1,240}$")

#: Schemes a link may use. `mailto` is here because it is the one scheme in a
#: message that does something useful and harmless.
LINK_SCHEMES = {"http", "https", "mailto"}

#: How deep the tree may nest, and how many nodes it may hold. Both exist for
#: the same reason: a message is allowed to be badly written, but it is not
#: allowed to cost the browser the tab.
MAX_DEPTH = 60
MAX_NODES = 20_000

#: Longest `data:` image URL kept, in characters. A 40 MB data URL is not a
#: picture, it is a denial of service. Named rather than inline because
#: `src/mailcompose.py` has to stay under it: an image it would accept but this
#: drops disappears from the message with nothing said about it.
MAX_DATA_URL = 400_000

#: An image at or below this in both dimensions is a tracking pixel, not a
#: picture. Counted separately so the blocked-content bar can say what it
#: actually stopped.
PIXEL_MAX = 3

#: Paths and hosts that exist to record an open. Matched against the whole
#: URL, lower-cased; a hit is a tracking pixel whatever its size says.
TRACKER_HINTS = (
    "/open?", "/open/", "/opened", "/track/", "/tracking/", "/trk/", "/pixel", "pixel.gif", "spacer.gif", "/beacon",
    "/wf/open", "/e/o/", "/o/e/", "/imp?", "/impression", "list-manage.com/track", "mailchimp.com/track",
    "sendgrid.net/wf/", "/ct/o/", "mandrillapp.com/track", "hubspot.com/e/", "/r/o/",
    "customeriomail", "/track.gif", "/open.gif", "/1x1", "1x1.", "/blank.gif", "email-open",
)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|(?:^|;)\s*(?:width|height)\s*:\s*0*[0-3]px|opacity\s*:\s*0(?:[;\s]|$)", re.I)


def looks_like_tracker(source: str, attrs: dict[str, str]) -> bool:
    """A tracking pixel by shape: tiny by its attributes or its style,
    hidden, or on a path that only ever serves opens."""
    width = _number(attrs.get("width"))
    height = _number(attrs.get("height"))
    if width is not None and height is not None and width <= PIXEL_MAX and height <= PIXEL_MAX:
        return True
    if (width is not None and width <= 1) or (height is not None and height <= 1):
        return True
    if _HIDDEN_STYLE.search(str(attrs.get("style") or "")):
        return True
    low = source.lower()
    return any(hint in low for hint in TRACKER_HINTS)


#: The three-letter and six-letter hex forms, plus `rgb()`.
_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGB = re.compile(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)")

#: Enough named colours to cover what mail actually uses for a table cell.
_NAMED = {
    "white": (255, 255, 255), "black": (0, 0, 0), "silver": (192, 192, 192),
    "gray": (128, 128, 128), "grey": (128, 128, 128), "lightgray": (211, 211, 211),
    "lightgrey": (211, 211, 211), "whitesmoke": (245, 245, 245), "ivory": (255, 255, 240),
    "beige": (245, 245, 220), "navy": (0, 0, 128), "maroon": (128, 0, 0),
    "darkblue": (0, 0, 139), "darkslategray": (47, 79, 79),
}


def _luminance(value: str) -> float | None:
    """How light a colour is, 0–1, or None if it cannot be read.

    Only the forms mail actually uses. Returning None rather than guessing
    matters: the caller's fallback is "leave it alone", and inventing a
    luminance would mean inventing a text colour to go with it.
    """
    text = value.strip().lower()
    rgb: tuple[int, int, int] | None = None

    if text in _NAMED:
        rgb = _NAMED[text]
    elif _HEX.match(text):
        digits = text[1:]
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        rgb = tuple(int(digits[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[assignment]
    else:
        match = _RGB.match(text)
        if match:
            rgb = tuple(min(255, int(g)) for g in match.groups())  # type: ignore[assignment]

    if rgb is None:
        return None
    r, g, b = rgb
    # Rec. 709 luma. Close enough for "is this light or dark".
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255


#: Text colours paired with a background the sender chose. Not the theme's own
#: tokens: the point is that these must contrast with *the sender's* colour,
#: which has nothing to do with whether Athena is in dark mode.
_ON_LIGHT = "#16161a"
_ON_DARK = "#f2f2f5"


def contrast_for(background: str) -> str | None:
    """A text colour that will be readable on `background`."""
    luma = _luminance(background)
    if luma is None:
        return None
    return _ON_LIGHT if luma > 0.55 else _ON_DARK


def _clean_style(raw: str) -> str:
    """Keep the declarations that only change how something looks.

    One thing is *added* rather than removed. A sender who sets a background
    and no text colour is assuming the client's default text is dark, because
    almost every mail client's is. In Athena's dark theme it is not, and a
    `background: #f4f4f7` cell then renders white-on-white, the message is
    there and unreadable, which looks like a rendering bug and is really an
    assumption nobody wrote down.

    So when a background arrives without a colour, a contrasting one is
    derived from it. That is the sender's intent honoured rather than
    overridden: they chose a light cell and expected dark text on it.
    """
    kept: list[str] = []
    background = ""
    has_colour = False

    for declaration in raw.split(";"):
        if ":" not in declaration:
            continue
        name, _, value = declaration.partition(":")
        name = name.strip().lower()
        value = value.strip()
        if name not in ALLOWED_STYLE or not value:
            continue
        if STYLE_POISON.search(value) or not STYLE_VALUE.match(value):
            continue
        # `position` is absent from ALLOWED_STYLE, so a message cannot paint
        # over Athena's own interface, the mail equivalent of a phishing
        # overlay.
        if name in {"background", "background-color"}:
            background = value
        if name == "color":
            has_colour = True
        kept.append(f"{name}: {value}")

    if background and not has_colour:
        derived = contrast_for(background)
        if derived:
            kept.append(f"color: {derived}")

    return "; ".join(kept)


def _clean_href(raw: str) -> str | None:
    """A link the browser may follow, or nothing.

    A scheme-relative `//host/path` is treated as https rather than dropped:
    it is common in real mail and unambiguous once resolved.
    """
    value = (raw or "").strip().replace("\x00", "")
    if not value:
        return None
    if value.startswith("//"):
        value = "https:" + value
    if value.startswith("#"):
        # An anchor into a document that is being rendered as a fragment goes
        # nowhere useful, and `#` on its own is how a tracking script marks a
        # link it intends to hijack.
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    scheme = (parts.scheme or "").lower()
    if scheme not in LINK_SCHEMES:
        return None
    return value


def _is_remote(value: str) -> bool:
    scheme = (urlsplit(value).scheme or "").lower()
    return scheme in {"http", "https"} or value.startswith("//")


class _Collector(HTMLParser):
    """Builds the node tree.

    `convert_charrefs=True` means entities arrive already decoded as text,
    which is what we want: the text nodes are handed to `textContent` at the
    other end, so decoding here cannot re-introduce markup.
    """

    def __init__(self, *, inline: dict[str, int]) -> None:
        super().__init__(convert_charrefs=True)
        self.root: list[Any] = []
        self.stack: list[list[Any]] = [self.root]
        #: Tags we are inside that were dropped with their subtree. A counter
        #: rather than a flag, because mail nests `<style>` inside `<div>`
        #: inside `<style>` more often than you would hope.
        self.suppress = 0
        #: Open elements, so an end tag closes the right thing.
        self.open: list[str] = []
        self.remote: list[str] = []
        self.pixels = 0
        self.nodes = 0
        self.truncated = False
        self._inline = inline

    # ── helpers ──

    def _emit(self, node: Any) -> None:
        if self.nodes >= MAX_NODES:
            self.truncated = True
            return
        self.nodes += 1
        self.stack[-1].append(node)

    def _attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> dict[str, str] | None:
        """Returns None when the element should be dropped entirely."""
        allowed = ALLOWED_ATTRS.get("*", set()) | ALLOWED_ATTRS.get(tag, set())
        out: dict[str, str] = {}

        for raw_name, raw_value in attrs:
            name = (raw_name or "").lower()
            value = raw_value or ""
            if name not in allowed:
                continue

            if name == "style":
                cleaned = _clean_style(value)
                if cleaned:
                    out["style"] = cleaned
                continue

            if name == "href":
                href = _clean_href(value)
                if href:
                    out["href"] = href
                continue

            if name == "src":
                continue  # handled by the caller, which needs the tag context

            if len(value) <= 200:
                out[name] = value

        # `bgcolor` is the 1998 spelling of the same assumption `_clean_style`
        # handles, and mail is full of it. Same treatment: a light cell keeps
        # the dark text its author expected.
        if "bgcolor" in out and "color" not in out.get("style", ""):
            derived = contrast_for(out["bgcolor"])
            if derived:
                out["style"] = "; ".join(filter(None, [out.get("style", ""), f"color: {derived}"]))

        if tag == "a" and "href" not in out:
            # A link with no destination is a span. Keeping the `a` would make
            # it look clickable, which is exactly what a stripped
            # `javascript:` href wanted.
            return {"__unwrap": "1"}
        return out

    def _image(self, attrs: dict[str, str], raw: list[tuple[str, str | None]]) -> None:
        source = ""
        for name, value in raw:
            if (name or "").lower() == "src":
                source = (value or "").strip().replace("\x00", "")
                break

        if not source:
            return
        # Judged on the attributes as sent: the cleaned style may have lost
        # the very `display: none` that gives a pixel away.
        as_sent = {str(name or "").lower(): str(value or "") for name, value in raw}
        tiny = looks_like_tracker(source, {**attrs, "style": as_sent.get("style", attrs.get("style", ""))})

        if source.lower().startswith("cid:"):
            cid = source[4:].strip().strip("<>")
            index = self._inline.get(cid.lower())
            if index is None:
                return
            attrs["data-inline"] = str(index)
            self._emit({"t": "img", "a": attrs})
            return

        if source.lower().startswith("data:image/"):
            # Already inside the message and already covered by the CSP's
            # `data:` allowance. Capped because a 40 MB data URL is not a
            # picture, it is a denial of service.
            if len(source) <= MAX_DATA_URL:
                attrs["src"] = source
                self._emit({"t": "img", "a": attrs})
            return

        if not _is_remote(source):
            return

        if tiny:
            # Not rendered even as a placeholder, a 1x1 box is not something
            # anyone wants a slot for. Counted so the bar can say so.
            self.pixels += 1
            return

        attrs["data-remote"] = str(len(self.remote))
        self.remote.append("https:" + source if source.startswith("//") else source)
        self._emit({"t": "img", "a": attrs})

    # ── parser callbacks ──

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()

        if self.suppress:
            if tag in DROP_SUBTREE:
                self.suppress += 1
                self.open.append(tag)
            return

        if tag in DROP_SUBTREE:
            self.suppress = 1
            self.open.append(tag)
            return

        if tag not in ALLOWED_TAGS:
            # Unwrapped: the children still render, this element does not.
            self.open.append(tag)
            return

        if len(self.stack) > MAX_DEPTH:
            self.truncated = True
            self.open.append(tag)
            return

        cleaned = self._attrs(tag, attrs)
        if cleaned is not None and cleaned.get("__unwrap"):
            self.open.append(tag)
            return
        attributes = cleaned or {}

        if tag == "img":
            self._image(attributes, attrs)
            self.open.append(tag)
            return

        if tag in VOID:
            self._emit({"t": tag, "a": attributes} if attributes else {"t": tag})
            self.open.append(tag)
            return

        children: list[Any] = []
        node: dict[str, Any] = {"t": tag, "c": children}
        if attributes:
            node["a"] = attributes
        self._emit(node)
        self.stack.append(children)
        self.open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag not in self.open:
            # A stray `</div>` is the single most common thing wrong with real
            # mail. Ignoring it is right; unwinding on it would close elements
            # the sender never opened.
            return

        while self.open:
            current = self.open.pop()
            if current in DROP_SUBTREE:
                self.suppress = max(0, self.suppress - 1)
            elif current in ALLOWED_TAGS and current not in VOID and not self.suppress:
                if len(self.stack) > 1:
                    self.stack.pop()
            if current == tag:
                break

    def handle_data(self, data: str) -> None:
        if self.suppress or not data:
            return
        if not data.strip() and not data.startswith(" "):
            return
        self._emit(data)


def _number(value: str | None) -> int | None:
    if value is None:
        return None
    match = re.match(r"\s*(\d+)", str(value))
    return int(match.group(1)) if match else None


def sanitise(html: str, *, inline: dict[str, int] | None = None) -> dict[str, Any]:
    """Turn a message's HTML into a tree the browser can build safely.

    `inline` maps a Content-ID to the index of its stored part, so `cid:`
    images resolve. Anything not in it is dropped rather than left as a broken
    image, a message that references a part which did not arrive is a message
    with a hole in it either way, and a placeholder that cannot be filled is
    just noise.
    """
    collector = _Collector(inline={k.lower(): v for k, v in (inline or {}).items()})
    try:
        collector.feed(html or "")
        collector.close()
    except Exception:  # noqa: BLE001  the parser is lenient, but mail is worse
        # Whatever was collected before it gave up is still worth showing.
        pass

    return {
        "nodes": collector.root,
        "remote": collector.remote,
        "blocked": len(collector.remote),
        "pixels": collector.pixels,
        "truncated": collector.truncated,
    }
