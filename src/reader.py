"""Read one web page as plain text, for the chat's `web_fetch` tool.

Opening a page contacts a server the person may never have heard of, so:

- The address goes through the network guard before anything is sent, and so
  does every redirect. Redirects are followed here (at most `MAX_REDIRECTS`),
  never by httpx, so a public page that redirects to 169.254.169.254 or to a
  host outside the allowed list is refused before it is contacted.
- A redirect to another host loses the headers the caller added (an API key
  must not follow a redirect) and the "this endpoint was turned on" flag of
  the guard, which covers the one address the person added and nothing else.
- Only http and https. The body is streamed and reading stops at `MAX_BYTES`.
  `Accept-Encoding: identity` keeps that cap honest: a compressed body can be
  small on the wire and huge once expanded.
- Only HTML, XHTML and plain text are read. Anything else returns a short
  note in `text` instead of the bytes.
- Nothing on the page runs and nothing else is loaded: one request, text out.

`fetch_file()` is the same request for the chat's `web_download` tool: the
bytes of any type, up to `MAX_DOWNLOAD_BYTES`, with the file name the server
gives.

`request()` is shared with `src/websearch.py`, so search engines get the same
redirect and size rules.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import Message
from urllib.parse import unquote, urlsplit

import httpx
from bs4 import BeautifulSoup, Comment, Doctype
from bs4.element import Tag

from core import netlog
from core.egress import Guard, assert_allowed
from core.exceptions import BadRequest, NetworkFailure

USER_AGENT = "ProjectAthena/0.1 (+https://github.com/twrds/ProjectAthena)"
TIMEOUT = httpx.Timeout(connect=6.0, read=20.0, write=10.0, pool=5.0)
MAX_BYTES = 3_000_000
MAX_REDIRECTS = 5
MAX_CHARS = 20_000
#: The most `fetch_file` takes.
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_TITLE = 300

READABLE_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
_REDIRECTS = frozenset({301, 302, 303, 307, 308})


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """A client with no proxy from the environment, no cookies kept between calls,
    and redirects left to `request()`."""
    return httpx.AsyncClient(
        trust_env=False,
        transport=transport,
        timeout=TIMEOUT,
        follow_redirects=False,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "identity",
        },
    )


@dataclass
class Fetched:
    url: str
    status: int
    content_type: str
    body: bytes = b""
    #: Reading stopped at the byte cap.
    cut: bool = False
    #: The body was not read because its type was not accepted.
    skipped: bool = False
    #: The response headers, lowercased names (ETag and the like).
    headers: dict[str, str] = dataclasses.field(default_factory=dict)

    @property
    def mime(self) -> str:
        return self.content_type.split(";")[0].strip().lower()


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


async def request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    guard: Guard | None = None,
    *,
    data: Mapping[str, str] | None = None,
    content: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    accept: frozenset[str] | None = None,
    max_bytes: int = MAX_BYTES,
    label: str = "the page",
) -> Fetched:
    """Send one request, following redirects by hand with the guard on every hop.

    Raises EgressDenied or InvalidURL when the guard refuses a hop, and
    NetworkFailure when the server cannot be reached or redirects too often.
    An HTTP error status is returned, not raised; the caller words it.
    `accept` lists the content types whose body is read; others are skipped.
    `content` is a raw body (CalDAV's XML and iCalendar), sent again on a
    redirect that keeps the method. A redirect to another host, or from
    https to http, drops the headers the caller added (a password must not
    follow it).
    """
    guard = guard or Guard()
    assert_allowed(url, guard)
    origin = _host(url)
    method = method.upper()
    try:
        for _hop in range(MAX_REDIRECTS + 1):
            async with client.stream(method, url, data=data, content=content, headers=headers) as response:
                status = response.status_code
                location = response.headers.get("location", "").strip()
                if status in _REDIRECTS and location:
                    next_url = str(response.url.join(location))
                else:
                    content_type = response.headers.get("content-type", "")
                    fetched = Fetched(url=str(response.url), status=status, content_type=content_type,
                                      headers={k.lower(): v for k, v in response.headers.items()})
                    if accept is not None and fetched.mime and fetched.mime not in accept:
                        fetched.skipped = True
                        return fetched
                    fetched.body, fetched.cut = await _read_capped(response, max_bytes)
                    return fetched
            # A redirect. Check the next hop before it is contacted.
            if _host(next_url) != origin:
                guard = dataclasses.replace(guard, endpoint_enabled=False)
                headers = None
            elif url.lower().startswith("https:") and not next_url.lower().startswith("https:"):
                headers = None
            assert_allowed(next_url, guard)
            if status == 303 or (status in (301, 302) and method == "POST"):
                method, data, content = "GET", None, None
            url = next_url
    except httpx.TimeoutException as exc:
        raise NetworkFailure(f"Timed out waiting for {label}.") from exc
    except httpx.HTTPError as exc:
        raise NetworkFailure(f"Could not reach {label}.") from exc
    raise NetworkFailure(f"Too many redirects from {label}.")


async def _read_capped(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """Read at most `max_bytes`. Returns (body, cut). Closing the stream drops the rest."""
    chunks: list[bytes] = []
    size = 0
    full = False
    async for chunk in response.aiter_bytes():
        if not chunk:
            continue
        if full:
            return b"".join(chunks), True  # something follows a body of exactly max_bytes
        room = max_bytes - size
        if len(chunk) > room:
            chunks.append(chunk[:room])
            return b"".join(chunks), True
        chunks.append(chunk)
        size += len(chunk)
        full = size >= max_bytes
    return b"".join(chunks), False


# Decoding.

_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.I)


def decode(body: bytes, content_type: str = "") -> str:
    """Bytes to text: the header's charset, then a `<meta charset>`, then a guess."""
    if body.startswith(b"\xef\xbb\xbf"):
        return body[3:].decode("utf-8", errors="replace")
    charset = ""
    match = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_.:-]+)", content_type or "", re.I)
    if match:
        charset = match.group(1)
    else:
        meta = _META_CHARSET.search(body[:4096])
        if meta:
            charset = meta.group(1).decode("ascii", errors="ignore")
    if charset:
        try:
            return body.decode(charset, errors="replace")
        except LookupError:
            pass
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(body[:200_000]).best()
        if best is not None and best.encoding:
            return body.decode(best.encoding, errors="replace")
    except Exception:  # noqa: BLE001  guessing is best effort
        pass
    return body.decode("cp1252", errors="replace")


# Readable text.

#: Never content. Removed with everything inside.
_DROP = (
    "script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "embed",
    "nav", "footer", "form", "button", "select", "textarea", "input", "aside", "dialog",
)
_DROP_SELECTORS = '[hidden], [aria-hidden="true"], [role="navigation"], [role="contentinfo"], [role="banner"]'

#: Where the main text usually is, in order of confidence.
_CONTENT_HINTS = ("main", '[role="main"]', "article")

_PARAGRAPH_TAGS = (
    "p", "div", "section", "article", "main", "header", "blockquote", "ul", "ol", "dl",
    "table", "figure", "figcaption", "address", "details", "summary", "hr",
    "h1", "h2", "h3", "h4", "h5", "h6",
)
_LINE_TAGS = ("li", "tr", "dt", "dd")

# Markers that survive get_text() and become blank lines and line breaks.
_PARA = ""
_LINE = ""


def _gone(tag: Tag) -> bool:
    return bool(getattr(tag, "decomposed", False))


def _title(soup: BeautifulSoup) -> str:
    if soup.title and soup.title.get_text(strip=True):
        return " ".join(soup.title.get_text().split())[:MAX_TITLE]
    og = soup.find("meta", attrs={"property": "og:title"})
    if isinstance(og, Tag) and og.get("content"):
        return " ".join(str(og["content"]).split())[:MAX_TITLE]
    h1 = soup.find("h1")
    if isinstance(h1, Tag):
        return " ".join(h1.get_text().split())[:MAX_TITLE]
    return ""


def _root(soup: BeautifulSoup) -> Tag:
    for selector in _CONTENT_HINTS:
        found = soup.select(selector)
        if selector == "article" and len(found) > 1:
            break  # a list of posts: the body holds them all
        if found and len(found[0].get_text(strip=True)) >= 200:
            return found[0]
    return soup.body or soup


def html_to_text(markup: str) -> tuple[str, str]:
    """Return (title, text). Headings and paragraphs are kept with a blank line
    between them; scripts, styles, navigation, footers and forms are dropped."""
    markup = (markup or "").replace(_PARA, " ").replace(_LINE, " ")
    soup = BeautifulSoup(markup, "html.parser")
    title = _title(soup)

    for node in soup.find_all(string=lambda s: isinstance(s, (Comment, Doctype))):
        node.extract()
    for tag in [*soup.find_all(_DROP), *soup.select(_DROP_SELECTORS)]:
        if not _gone(tag):
            tag.decompose()
    for tag in soup.find_all("header"):
        # A site header goes; a header inside the article holds its title.
        if not _gone(tag) and not tag.find_parent(["article", "main"]):
            tag.decompose()

    root = _root(soup)
    for br in root.find_all("br"):
        br.replace_with(_LINE)
    for pre in root.find_all("pre"):
        pre.replace_with(_PARA + pre.get_text().replace("\n", _LINE) + _PARA)
    for tag in root.find_all(_PARAGRAPH_TAGS):
        if tag.name[0] == "h" and tag.name[1:].isdigit():
            tag.insert(0, "#" * int(tag.name[1:]) + " ")
        tag.insert_before(_PARA)
        tag.insert_after(_PARA)
    for tag in root.find_all(_LINE_TAGS):
        if tag.name == "li":
            tag.insert(0, "- ")
        tag.insert_before(_LINE)
        tag.insert_after(_LINE)
    for cell in root.find_all(["td", "th"]):
        cell.insert_after(" | ")

    paragraphs = []
    for block in root.get_text().split(_PARA):
        lines = []
        for line in block.split(_LINE):
            line = " ".join(line.split()).strip(" |")
            if line and line.strip("#- "):
                lines.append(line)
        if lines:
            paragraphs.append("\n".join(lines))
    return title, "\n\n".join(paragraphs)


def plain_text(text: str) -> str:
    """Tidy a text/plain body: trailing spaces off, at most one blank line in a row."""
    lines = [line.rstrip() for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def cut(text: str, max_chars: int) -> tuple[str, bool]:
    """Cut at `max_chars`, at a paragraph or word break when one is close."""
    if len(text) <= max_chars:
        return text, False
    head = text[:max_chars]
    for mark in ("\n\n", "\n", " "):
        at = head.rfind(mark)
        if at >= max_chars * 0.8:
            return head[:at].rstrip(), True
    return head, True


# Fetching.


async def fetch_page(
    url: str,
    *,
    guard: Guard | None = None,
    max_chars: int = MAX_CHARS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Read one page. Returns {"url" (after redirects), "title", "text", "truncated"}.

    Raises BadRequest for an empty address, InvalidURL for a scheme other than
    http(s), EgressDenied when the guard refuses the address or a redirect, and
    NetworkFailure when the page cannot be reached or answers with an error.
    """
    url = (url or "").strip()
    if not url:
        raise BadRequest("Give a web address to read.")
    if "://" not in url and not url.lower().startswith(("mailto:", "javascript:", "data:", "file:")):
        url = f"https://{url}"
    max_chars = max(1, int(max_chars))

    with netlog.purpose("search"):
        async with make_client(transport) as client:
            fetched = await request(client, "GET", url, guard, accept=READABLE_TYPES, max_bytes=MAX_BYTES)

    if fetched.status >= 400:
        raise NetworkFailure(f"The page answered with HTTP {fetched.status}.")
    if fetched.skipped:
        note = f"This page is {fetched.mime}, which cannot be read as text."
        return {"url": fetched.url, "title": "", "text": note, "truncated": False, "skipped": True}

    markup = decode(fetched.body, fetched.content_type)
    if fetched.mime == "text/plain":
        title, text = "", plain_text(markup)
    else:
        title, text = html_to_text(markup)
    text, truncated = cut(text, max_chars)
    if not text:
        text = "The page has no readable text."
    return {"url": fetched.url, "title": title, "text": text, "truncated": truncated or fetched.cut}


def file_name(fetched: Fetched) -> str:
    """The name the server gives the file (Content-Disposition), else the
    last part of the address. "" when neither names one."""
    header = fetched.headers.get("content-disposition", "")
    if header:
        message = Message()
        message["content-disposition"] = header
        name = message.get_filename() or ""
        if name:
            return name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    try:
        last = unquote(urlsplit(fetched.url).path).rstrip("/").rsplit("/", 1)[-1]
    except ValueError:
        return ""
    return last.strip() if "." in last else ""


async def fetch_file(
    url: str,
    *,
    guard: Guard | None = None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Fetched:
    """Download one file through the guard. Raises BadRequest for an empty
    address or a file over `max_bytes`, InvalidURL and EgressDenied as
    `request()` does, and NetworkFailure for an error status."""
    url = (url or "").strip()
    if not url:
        raise BadRequest("Give the address of the file to download.")
    if "://" not in url and not url.lower().startswith(("mailto:", "javascript:", "data:", "file:")):
        url = f"https://{url}"
    with netlog.purpose("download"):
        async with make_client(transport) as client:
            fetched = await request(client, "GET", url, guard, max_bytes=max_bytes, label="the file")
    if fetched.status >= 400:
        raise NetworkFailure(f"The server answered with HTTP {fetched.status}.")
    if fetched.cut:
        raise BadRequest(f"The file is bigger than {max_bytes // (1024 * 1024)} MB, the most a download takes.")
    return fetched
