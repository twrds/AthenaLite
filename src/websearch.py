"""Web search for the chat's `web_search` tool.

Three engines:

    duckduckgo  the default. No account and no key. The HTML endpoint is read
                with BeautifulSoup; its click-tracking links are unwrapped to the
                real address and ads are skipped.
    searxng     your own SearXNG (`{searxng_url}/search?format=json`). With a
                SearXNG on this computer or your network, the query stays there.
    brave       the Brave Search API with your key. The key identifies your
                Brave account on every request.

What is sent: the cleaned query (see `clean_query`), the user agent, and for
Brave the key. No cookies (a new client per search) and no conversation.

Every address is checked by the network guard, and redirects are followed by
`src/reader.request()` with the guard on every hop, so an engine cannot send the
request somewhere the guard refuses. A redirect to another host drops the Brave
key.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup
from bs4.element import Tag

from core import netlog
from core.egress import Guard, build_url
from core.exceptions import BadRequest, NetworkFailure
from src.reader import decode, make_client, request

ENGINES = ("duckduckgo", "searxng", "brave")

DUCKDUCKGO_URL = "https://html.duckduckgo.com"
BRAVE_URL = "https://api.search.brave.com"

#: A query has no reason to be long. Capped before it goes anywhere.
MAX_QUERY = 300
MAX_SNIPPET = 400
MAX_TITLE = 300
MAX_LIMIT = 20
#: Search answers are small; this is far above any real one.
MAX_RESPONSE = 2_000_000


def clean_query(text: str) -> str:
    """Code blocks out, whitespace collapsed, wrapping quotes and trailing
    punctuation off, cut to `MAX_QUERY` characters at a word break."""
    cleaned = re.sub(r"```[\s\S]*?```", " ", text or "")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in "\"'`":
        cleaned = cleaned[1:-1].strip()
    if len(cleaned) > MAX_QUERY:
        head = cleaned[:MAX_QUERY]
        at = head.rfind(" ")
        cleaned = head[:at] if at > MAX_QUERY // 2 else head
    return cleaned.strip(" ,;:")


def _clean(text: str, limit: int = MAX_SNIPPET) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return " ".join(text.split())[:limit]


def _result(title: str, url: str, snippet: str, engine: str) -> dict[str, str]:
    return {"title": _clean(title, MAX_TITLE) or url, "url": url, "snippet": _clean(snippet), "engine": engine}


def _is_web_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _keep(results: list[dict[str, str]], limit: int) -> list[dict[str, str]]:
    kept: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in results:
        url = item["url"]
        if not _is_web_url(url) or url in seen:
            continue
        seen.add(url)
        kept.append(item)
        if len(kept) >= limit:
            break
    return kept


async def search(
    query: str,
    *,
    engine: str = "duckduckgo",
    searxng_url: str | None = None,
    brave_key: str | None = None,
    guard: Guard | None = None,
    limit: int = 8,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict]:
    """Search the web. Each result is {"title", "url", "snippet", "engine"}.

    Raises BadRequest for an empty query, an unknown engine or a missing
    SearXNG address or Brave key; EgressDenied when the guard refuses the
    engine; NetworkFailure when the engine cannot be reached or answers with an
    error.
    """
    cleaned = clean_query(query)
    if not cleaned:
        raise BadRequest("Type something to search for.")
    engine = (engine or "duckduckgo").strip().lower()
    if engine not in ENGINES:
        raise BadRequest(f"Unknown search engine '{engine}'.")
    if engine == "searxng" and not (searxng_url or "").strip():
        raise BadRequest("Add your SearXNG address in Settings.")
    if engine == "brave" and not (brave_key or "").strip():
        raise BadRequest("Add a Brave Search API key in Settings.")
    limit = max(1, min(int(limit), MAX_LIMIT))

    with netlog.purpose("search"):
        async with make_client(transport) as client:
            if engine == "searxng":
                return await _searxng(client, cleaned, str(searxng_url), guard, limit)
            if engine == "brave":
                return await _brave(client, cleaned, str(brave_key).strip(), guard, limit)
            return await _duckduckgo(client, cleaned, guard, limit)


# DuckDuckGo.


def unwrap_duckduckgo(href: str) -> str:
    """`//duckduckgo.com/l/?uddg=<real url>&rut=...` to the real url."""
    href = html.unescape((href or "").strip())
    if href.startswith("//"):
        href = "https:" + href
    try:
        parts = urlsplit(href)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if (host == "duckduckgo.com" or host.endswith(".duckduckgo.com")) and parts.path.startswith("/l/"):
        target = parse_qs(parts.query).get("uddg", [""])[0]
        return target.strip()
    return href


def _is_ad(block: Tag, href: str) -> bool:
    classes = " ".join(block.get("class") or [])
    if "result--ad" in classes:
        return True
    try:
        parts = urlsplit(html.unescape(href if not href.startswith("//") else "https:" + href))
    except ValueError:
        return True
    host = (parts.hostname or "").lower()
    on_ddg = host == "duckduckgo.com" or host.endswith(".duckduckgo.com")
    return (on_ddg and parts.path.startswith("/y.js")) or "ad_domain=" in parts.query


def parse_duckduckgo(markup: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(markup or "", "html.parser")
    results: list[dict[str, str]] = []
    for block in soup.select("div.result"):
        link = block.select_one("a.result__a")
        if not isinstance(link, Tag):
            continue
        href = str(link.get("href") or "")
        if _is_ad(block, href):
            continue
        url = unwrap_duckduckgo(href)
        snippet = block.select_one(".result__snippet")
        results.append(_result(link.get_text(" "), url, snippet.get_text(" ") if snippet else "", "duckduckgo"))
    return results


def _blocked_by_duckduckgo(markup: str) -> bool:
    lowered = (markup or "").lower()
    return "anomaly-modal" in lowered or "challenge-form" in lowered or "anomaly.js" in lowered


async def _duckduckgo(client: httpx.AsyncClient, query: str, guard: Guard | None, limit: int) -> list[dict]:
    # A fixed address. request() runs the guard on it and on every redirect.
    url = f"{DUCKDUCKGO_URL}/html/"
    fetched = await request(
        client, "POST", url, guard, data={"q": query, "kl": "wt-wt"},
        max_bytes=MAX_RESPONSE, label="DuckDuckGo",
    )
    if fetched.status == 429:
        raise NetworkFailure("DuckDuckGo is limiting requests. Try again in a minute.")
    if fetched.status >= 400:
        raise NetworkFailure(f"DuckDuckGo answered with HTTP {fetched.status}.")
    markup = decode(fetched.body, fetched.content_type)
    results = _keep(parse_duckduckgo(markup), limit)
    if not results and _blocked_by_duckduckgo(markup):
        raise NetworkFailure("DuckDuckGo asked for a browser check. Try again later or use SearXNG.")
    return results


# SearXNG.


def parse_searxng(payload: Any, limit: int) -> list[dict[str, str]]:
    if not isinstance(payload, dict):
        raise NetworkFailure("SearXNG answered with something other than search results.")
    results = [
        _result(str(item.get("title") or ""), str(item.get("url") or ""), str(item.get("content") or ""), "searxng")
        for item in payload.get("results") or []
        if isinstance(item, dict)
    ]
    # When every upstream engine fails, SearXNG can still answer from an
    # infobox (a Wikipedia lookup, say). One link per infobox fills the gap.
    for box in payload.get("infoboxes") or []:
        if not isinstance(box, dict):
            continue
        links = [box.get("id"), *(u.get("url") for u in box.get("urls") or [] if isinstance(u, dict))]
        url = next((str(u) for u in links if u and _is_web_url(str(u))), "")
        if url:
            results.append(_result(str(box.get("infobox") or ""), url, str(box.get("content") or ""), "searxng"))
    return _keep(results, limit)


async def _searxng(client: httpx.AsyncClient, query: str, base: str, guard: Guard | None, limit: int) -> list[dict]:
    url = build_url(base, "search", guard, query=urlencode({"q": query, "format": "json"}))
    fetched = await request(client, "GET", url, guard, headers={"Accept": "application/json"},
                            max_bytes=MAX_RESPONSE, label="SearXNG")
    if fetched.status == 403:
        raise NetworkFailure("SearXNG refused JSON. Add json under search.formats in its settings.yml.")
    if fetched.status >= 400:
        raise NetworkFailure(f"SearXNG answered with HTTP {fetched.status}.")
    try:
        payload = json.loads(decode(fetched.body, fetched.content_type))
    except ValueError as exc:
        raise NetworkFailure("SearXNG answered with something other than JSON.") from exc
    return parse_searxng(payload, limit)


# Brave Search API.


def parse_brave(payload: Any, limit: int) -> list[dict[str, str]]:
    if not isinstance(payload, dict):
        raise NetworkFailure("Brave Search answered with something other than search results.")
    web = payload.get("web") if isinstance(payload.get("web"), dict) else {}
    results = [
        _result(str(item.get("title") or ""), str(item.get("url") or ""), str(item.get("description") or ""), "brave")
        for item in web.get("results") or []
        if isinstance(item, dict)
    ]
    return _keep(results, limit)


async def _brave(client: httpx.AsyncClient, query: str, key: str, guard: Guard | None, limit: int) -> list[dict]:
    url = build_url(BRAVE_URL, "res/v1/web/search", guard, query=urlencode({"q": query, "count": limit}))
    fetched = await request(
        client, "GET", url, guard,
        headers={"X-Subscription-Token": key, "Accept": "application/json"},
        max_bytes=MAX_RESPONSE, label="Brave Search",
    )
    if fetched.status in (401, 403):
        raise NetworkFailure("Brave Search did not accept the API key.")
    if fetched.status == 429:
        raise NetworkFailure("Brave Search rate limit reached. Try again later.")
    if fetched.status >= 400:
        raise NetworkFailure(f"Brave Search answered with HTTP {fetched.status}.")
    try:
        payload = json.loads(decode(fetched.body, fetched.content_type))
    except ValueError as exc:
        raise NetworkFailure("Brave Search answered with something other than JSON.") from exc
    return parse_brave(payload, limit)
