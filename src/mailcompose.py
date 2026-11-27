"""What leaves the composer: safe HTML, a text alternative, and the size cap.

The composer is a `contenteditable`. Everything anyone has ever pasted into
one of those, a table out of a spreadsheet, a paragraph off a news site, a
signature block from another mail client, arrives as whatever markup that
application felt like producing, complete with classes, scripts, remote images
and inline event handlers. Sending it verbatim would mean Athena's outgoing
mail is arbitrary HTML from wherever the user's clipboard has been.

**One parser, two policies.** Rather than write a second sanitiser, this
module runs `src/mailhtml.py`, the audited one, the one that already handles
every malformed-mail case, and then walks the tree it returns, applying a
*tighter* outbound allow-list on the way to a string. The inbound sanitiser
has to accept the whole ugly universe of real mail so that newsletters render;
the outbound one only has to accept what Athena's own toolbar can produce plus
what a reasonable paste carries. A second parser would be a second place for a
parsing bug to live, which is the same argument that kept `caldav` out of the
calendar.

**Remote images are dropped, not fetched, not forwarded.** A `<img
src="https://…">` pasted into the body would make the *recipient* request that
URL when they open the message, which tells a third party that they read it,
and when. Athena blocks exactly that on the way in. Doing it to somebody else
on the way out would be indefensible, so a remote image is removed and the
count is reported back so the composer can say so. Downloading it to embed it
instead would mean Athena fetching an arbitrary URL out of a paste, which is
the SSRF shape the image proxy was built to avoid.

**The text part is generated, never asked for.** A person writing a formatted
message is not going to maintain a plain-text twin of it, so Athena renders
one from the same tree. Every message therefore has both parts, and a client
that cannot or will not show HTML still shows words.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any

from core.exceptions import BadRequest
from src import mailhtml

#: Tags that may appear in outgoing mail.
#:
#: Everything the toolbar emits, plus the handful a paste reliably brings with
#: it. Notably absent next to the inbound list: `font`, `center`, `big` and the
#: other presentational fossils, Athena has no reason to *write* those, and
#: `figure`/`figcaption`, which no mail client lays out the same way twice.
ALLOWED_TAGS = {
    "a", "b", "blockquote", "br", "code", "del", "div", "em", "h1", "h2", "h3",
    "hr", "i", "img", "ins", "li", "ol", "p", "pre", "s", "span", "strong",
    "sub", "sup", "table", "tbody", "td", "th", "thead", "tr", "u", "ul",
}

#: Elements with no children.
VOID = {"br", "hr", "img"}

#: Elements that start a line when the message is rendered as text.
BLOCK = {
    "blockquote", "div", "h1", "h2", "h3", "hr", "li", "ol", "p", "pre",
    "table", "tr", "ul",
}

#: Attributes kept, by element. Anything else is dropped, which covers every
#: `on*` handler without enumerating them, and covers `class` and `id`, which
#: are meaningless in a message and are how a pasted block drags a stylesheet's
#: worth of assumptions along with it.
ALLOWED_ATTRS: dict[str, set[str]] = {
    "*": {"style"},
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height"},
    "td": {"colspan", "rowspan", "align", "valign"},
    "th": {"colspan", "rowspan", "align", "valign"},
    "table": {"border", "cellpadding", "cellspacing"},
    "ol": {"start"},
}

#: CSS the composer may emit or a paste may keep. Much smaller than the
#: inbound list: this is "what a person formatting a message means", not "what
#: a marketing department's template needs".
ALLOWED_STYLE = {
    "background-color", "color", "font-family", "font-size", "font-style",
    "font-weight", "list-style-type", "margin", "margin-left", "padding-left",
    "text-align", "text-decoration", "border-left", "white-space",
}

#: The whole message, HTML included, in characters.
#:
#: Generous, and it has to be: an image carried as a `data:` URI costs a third
#: more as base64 than it does as bytes, so a signature logo at the embedded
#: limit below is already 700 KB of this budget. At the old 500 000 a message
#: with a logo and three words in it was refused as "too long to send", which
#: is a baffling thing to be told about three words.
MAX_HTML_CHARS = 2_000_000

#: Every attachment on one message, added up. Most servers refuse somewhere
#: between 20 and 35 MB, and they refuse it *after* you have pressed Send, by
#: which point the message is in the outbox with a red error on it. Catching it
#: in the composer is the difference between a sentence and a mystery.
MAX_TOTAL_BYTES = 25 * 1024 * 1024

#: One file. Below the total on purpose, so "the video is too big" is a clearer
#: message than "you are over the limit" after four small files.
MAX_FILE_BYTES = 20 * 1024 * 1024

#: What an inline image may be. A narrow list because these are placed in the
#: body and rendered by somebody else's mail client.
INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}

#: An image carried inside the HTML as a `data:` URI, decoded. Small, because
#: the one thing that arrives this way is a signature logo, and a signature
#: rides on *every* message the account sends, so its cost is paid over and
#: over rather than once.
#:
#: **Must stay under `mailhtml`'s own 400 000-character `data:` cap**, which
#: this has to pass through first: 256 KB of bytes is ~350 000 characters of
#: base64, comfortably inside it. Set larger and the image is dropped by the
#: sanitiser before this module ever sees it, silently, which is how the
#: first version of this constant made a logo disappear with no explanation.
MAX_EMBEDDED_BYTES = 256 * 1024

#: Finds a `data:` image in the raw HTML, so an oversized one can be *counted*
#: rather than vanishing. `mailhtml` drops it before the walk, and an image
#: that goes missing from a message with nothing said about it is worse than
#: one refused out loud.
_DATA_IMAGE = re.compile(r'src\s*=\s*"(data:image/[^"]{0,4000000})"', re.I)

_SPACES = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{3,}")


def _escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _clean_style(raw: str) -> str:
    """Keep the declarations on the list, drop the rest.

    `mailhtml` has already refused `url(`, `expression`, `javascript:` and the
    rest of the poison list; this pass is narrowing, not securing.
    """
    out: list[str] = []
    for declaration in str(raw or "").split(";"):
        name, _, value = declaration.partition(":")
        name = name.strip().lower()
        value = value.strip()
        if name in ALLOWED_STYLE and value:
            out.append(f"{name}: {value}")
    return "; ".join(out)


class _Walk:
    """Turns a sanitised tree into an HTML string and a text rendering at once.

    Both from the same walk, so the two parts of the message cannot describe
    different content, which is the failure mode of generating a text version
    separately and forgetting to update it.
    """

    def __init__(self, cids: dict[int, str], *, embed: bool = True) -> None:
        #: Index in the inline list to the Content-ID to write as `cid:`.
        self.cids = cids
        #: Whether a `data:` image becomes a part. False when sanitising a
        #: signature for storage: that string is reused for every message, so
        #: the image has to stay *in* it rather than being turned into a part
        #: belonging to one send.
        self.embed = embed
        self.html: list[str] = []
        self.text: list[str] = []
        #: Inline indexes actually used, so an image the user removed from the
        #: body is not still attached to the message.
        self.used: set[int] = set()
        #: `data:` images pulled out of the body, in the order they appeared.
        self.embedded: list[dict[str, Any]] = []
        self.dropped_images = 0

    def run(self, nodes: list[Any]) -> None:
        for node in nodes:
            self.node(node)

    def node(self, node: Any) -> None:
        if isinstance(node, str):
            self.html.append(_escape(node))
            self.text.append(node)
            return
        if not isinstance(node, dict):
            return

        tag = str(node.get("t") or "").lower()
        children = node.get("c") or []

        if tag not in ALLOWED_TAGS:
            # Unwrapped rather than dropped. A `<section>` around a paragraph
            # is not dangerous and not meaningful; deleting what is inside it
            # would delete the message.
            self.run(children)
            return

        if tag == "img":
            self.image(node)
            return

        attrs = self.attributes(tag, node.get("a") or {})

        if tag == "br":
            self.html.append("<br>")
            self.text.append("\n")
            return
        if tag == "hr":
            self.html.append("<hr>")
            self.text.append("\n---\n")
            return

        if tag in BLOCK and self.text and not "".join(self.text[-1:]).endswith("\n"):
            self.text.append("\n")
        if tag == "li":
            self.text.append("- ")

        self.html.append(f"<{tag}{attrs}>")
        self.run(children)
        self.html.append(f"</{tag}>")

        # A link is the one case where the text version has to say something
        # the HTML does not: the address, which is otherwise invisible.
        if tag == "a":
            href = (node.get("a") or {}).get("href") or ""
            shown = "".join(c for c in children if isinstance(c, str)).strip()
            if href and shown and href != shown and not href.startswith("mailto:"):
                self.text.append(f" <{href}>")

        if tag in BLOCK:
            self.text.append("\n")

    def image(self, node: dict[str, Any]) -> None:
        attrs = node.get("a") or {}
        alt = str(attrs.get("alt") or "").strip()

        # `mailhtml` rewrites `cid:` to an index and rewrites everything remote
        # to `data-remote`, so an image without an index is one that pointed
        # somewhere on the internet, or a `data:` URI, which survives with its
        # `src` intact. Neither goes out. The remote one would make the
        # recipient fetch from a third party, which is the exact thing Athena
        # refuses to do to you. The `data:` one is safe but useless: enough
        # clients strip base64 images that it would arrive as a hole. The
        # composer uploads a pasted image as a real inline part before it ever
        # gets here, so reaching this line means something else produced it.
        index = attrs.get("data-inline")
        if index is None:
            src = str(attrs.get("src") or "")
            if src.startswith("data:image/"):
                cid = self.take_data_url(src)
                if cid:
                    self.write_image(cid, attrs, alt)
                    return
            self.dropped_images += 1
            return

        try:
            slot = int(index)
        except (TypeError, ValueError):
            self.dropped_images += 1
            return

        cid = self.cids.get(slot)
        if not cid:
            self.dropped_images += 1
            return

        self.used.add(slot)
        self.write_image(cid, attrs, alt)

    def take_data_url(self, src: str) -> str:
        """A `data:` image becomes a real part, or is left where it is.

        This is how a signature carries a logo. A signature is one string
        reused for every message, so its image cannot be an upload row claimed
        by a single send, it lives inside the signature, and is pulled out
        here on the way to the wire. What arrives is an ordinary embedded
        attachment that fetches nothing, which a linked image could never be:
        that would put a tracking pixel at the bottom of every message this
        account ever sends.
        """
        if not self.embed:
            # Storing, not sending. Keep it as it is.
            self.html.append(f'<img src="{_escape(src)}">')
            return ""

        # Every failure below returns "" and the *caller* counts it. Counting
        # here as well is how the first version reported one bad image twice.
        header, _, payload = src.partition(",")
        if ";base64" not in header or not payload:
            return ""
        mime = header[5:].split(";")[0].strip().lower()
        if mime not in INLINE_TYPES:
            return ""

        try:
            data = base64.b64decode(payload, validate=True)
        except (ValueError, binascii.Error):
            return ""
        if not data or len(data) > MAX_EMBEDDED_BYTES:
            return ""

        cid = f"embedded{len(self.embedded)}@athena-lite.invalid"
        self.embedded.append({"content_type": mime, "data": data, "content_id": cid})
        return cid

    def write_image(self, cid: str, attrs: dict[str, Any], alt: str) -> None:
        bits = [f'src="cid:{_escape(cid)}"']
        if alt:
            bits.append(f'alt="{_escape(alt)}"')
        for size in ("width", "height"):
            value = str(attrs.get(size) or "").strip()
            if value.isdigit():
                bits.append(f'{size}="{value}"')
        style = _clean_style(attrs.get("style", ""))
        if style:
            bits.append(f'style="{_escape(style)}"')
        self.html.append(f"<img {' '.join(bits)}>")
        self.text.append(f"[image: {alt or 'attached'}]")

    def attributes(self, tag: str, attrs: dict[str, Any]) -> str:
        keep = ALLOWED_ATTRS.get("*", set()) | ALLOWED_ATTRS.get(tag, set())
        out: list[str] = []
        for name, value in attrs.items():
            name = str(name).lower()
            if name not in keep:
                continue
            if name == "style":
                value = _clean_style(value)
                if not value:
                    continue
            out.append(f'{name}="{_escape(value)}"')
        return (" " + " ".join(out)) if out else ""


def clean(
    html: str, *, cids: dict[int, str] | None = None, embed: bool = True
) -> dict[str, Any]:
    """Sanitise composed HTML and render its text twin.

    `cids` maps the index the composer gave an inline image to the Content-ID
    it will carry in the message. Returns the HTML, the text, which inline
    indexes are actually referenced, any `data:` images pulled out into parts,
    and how many images were removed.

    `embed=False` leaves `data:` images where they are, which is what saving a
    **signature** wants: that string is reused for every message, so its logo
    has to stay inside it rather than become a part belonging to one send.
    """
    if len(html or "") > MAX_HTML_CHARS:
        raise BadRequest("That message is too long to send.")

    # Counted before sanitising, because that pass silently drops a `data:`
    # URI past its own length cap, so by the time the walk runs there is
    # nothing left to notice.
    # Only the ones `mailhtml` will delete outright: anything shorter than its
    # cap still reaches the walk and is counted there. Counting both would
    # report one bad image twice.
    vanished = 0
    if embed:
        for match in _DATA_IMAGE.finditer(html or ""):
            if len(match.group(1)) > mailhtml.MAX_DATA_URL:
                vanished += 1

    # `inline` is what makes the inbound sanitiser resolve `cid:` to an index
    # instead of dropping it, the same mechanism the reader uses, pointed the
    # other way.
    parsed = mailhtml.sanitise(html or "", inline={f"cid{i}": i for i in (cids or {})})

    walk = _Walk(cids or {}, embed=embed)
    walk.run(parsed["nodes"])

    body = "".join(walk.html).strip()
    text = _BLANKS.sub("\n\n", _SPACES.sub(" ", "".join(walk.text))).strip()

    return {
        "html": body,
        "text": text,
        "used": sorted(walk.used),
        "embedded": walk.embedded,
        # Two disjoint sources, and getting this wrong is easy in both
        # directions. An ordinary remote image is *rewritten* by the inbound
        # pass, not deleted, so it still reaches `image()`, counting
        # `parsed["blocked"]` as well would report every one of those twice. A
        # 1x1 tracking pixel is a different case: that pass drops it outright,
        # so the walk never sees it and only `parsed["pixels"]` knows.
        "droppedImages": (
            walk.dropped_images + int(parsed.get("pixels") or 0) + vanished
        ),
        "truncated": bool(parsed.get("truncated")),
    }


def document(html: str) -> str:
    """Wrap a body fragment as a message a mail client will lay out sensibly.

    A bare fragment inherits whatever the reading client's defaults are, which
    in practice means a serif face at whatever size that client picked. The
    wrapper is deliberately about four declarations long: mail clients strip
    most of what you send anyway, and a message that only reads correctly with
    its stylesheet intact is a message that reads badly in half the world.
    """
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width">'
        "</head><body>"
        '<div style="font-family: -apple-system, BlinkMacSystemFont, Segoe UI, '
        'Helvetica, Arial, sans-serif; font-size: 14px; line-height: 1.55; '
        'color: #101013;">'
        f"{html}"
        "</div></body></html>"
    )


def check_size(sizes: list[int]) -> None:
    """Refuse a set of attachments that no server would take anyway."""
    total = sum(int(s or 0) for s in sizes)
    if total > MAX_TOTAL_BYTES:
        raise BadRequest(
            f"Those attachments come to {human(total)}. The limit is {human(MAX_TOTAL_BYTES)}, "
            f"about where mail servers stop too. Send the large one in its own message."
        )


def human(size: int) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
