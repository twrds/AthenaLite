"""Web search and the page reader, against invented sites. No real network."""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qs

import httpx
import pytest

from core import netlog
from core.egress import Guard, NetworkPolicy
from core.exceptions import BadRequest, EgressDenied, InvalidURL, NetworkFailure
from src import reader, websearch

DDG_HTML = """<!DOCTYPE html>
<html><head><title>widget guide at DuckDuckGo</title></head>
<body>
<div class="serp__results"><div id="links" class="results">
  <div class="result results_links results_links_deep result--ad result--ad--small">
    <div class="links_main links_deep result__body">
      <h2 class="result__title"><a rel="nofollow" class="result__a"
        href="https://duckduckgo.com/y.js?ad_domain=shop.example&amp;ad_provider=bingv7aa&amp;u3=x">Buy widgets today</a></h2>
      <a class="result__snippet" href="https://duckduckgo.com/y.js?ad_domain=shop.example">Free shipping on widgets.</a>
    </div>
  </div>
  <div class="result results_links results_links_deep web-result">
    <div class="links_main links_deep result__body">
      <h2 class="result__title"><a rel="nofollow" class="result__a"
        href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.example.com%2Fwidgets%3Fpage%3D2%26lang%3Den&amp;rut=4f2a">Widget <b>guide</b> &amp; reference</a></h2>
      <div class="result__extras"><div class="result__extras__url">
        <a class="result__url" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.example.com%2Fwidgets">docs.example.com/widgets</a>
      </div></div>
      <a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.example.com%2Fwidgets">How to build
        <b>widgets</b>   from parts, step by step.</a>
    </div>
  </div>
  <div class="result results_links results_links_deep web-result">
    <div class="links_main links_deep result__body">
      <h2 class="result__title"><a class="result__a" href="https://wiki.example.org/Widget">Widget - Example Wiki</a></h2>
      <div class="result__snippet">A <b>widget</b> is a small part.</div>
    </div>
  </div>
  <div class="result results_links results_links_deep web-result">
    <div class="links_main links_deep result__body">
      <h2 class="result__title"><a class="result__a" href="https://wiki.example.org/Widget">Widget again</a></h2>
    </div>
  </div>
  <div class="result results_links results_links_deep web-result">
    <div class="links_main links_deep result__body">
      <h2 class="result__title"><a class="result__a" href="javascript:void(0)">Not a page</a></h2>
    </div>
  </div>
</div></div>
</body></html>"""

DDG_ANOMALY = """<html><body><form id="challenge-form" action="//duckduckgo.com/anomaly.js">
<div class="anomaly-modal__title">Unfortunately, bots use DuckDuckGo too.</div></form></body></html>"""

SEARXNG_JSON = {
    "query": "widgets",
    "number_of_results": 0,
    "results": [
        {"url": "https://parts.example/widgets", "title": "Widgets &amp; parts", "content": "Every <em>widget</em> we sell.",
         "engine": "bing", "engines": ["bing", "qwant"], "score": 2.0},
        {"url": "https://blog.example.net/widget-history", "title": "A short history of widgets", "content": "",
         "engine": "qwant", "score": 1.0},
        {"url": "ftp://files.example/widgets.zip", "title": "Not http", "content": ""},
    ],
    "answers": [],
    "infoboxes": [
        {"infobox": "Widget", "id": "https://wiki.example.org/Widget", "content": "A small part.",
         "urls": [{"title": "Wiki", "url": "https://wiki.example.org/Widget"}]},
    ],
}

BRAVE_JSON = {
    "type": "search",
    "query": {"original": "widgets"},
    "web": {
        "type": "search",
        "results": [
            {"title": "Widget <strong>catalog</strong>", "url": "https://catalog.example.com/",
             "description": "The <strong>widget</strong> catalog for 2026.", "language": "en", "family_friendly": True},
            {"title": "Widget forum", "url": "https://forum.example.org/t/widgets", "description": "Ask about widgets."},
        ],
    },
}

ARTICLE_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Making widgets | Example Docs</title>
<style>body { color: red; }</style>
<script>window.track = function () { return "TRACKING"; };</script>
</head>
<body>
<header class="site"><a href="/">Example Docs</a> <a href="/login">Sign in</a></header>
<nav><ul><li><a href="/a">Menu item one</a></li><li><a href="/b">Menu item two</a></li></ul></nav>
<main>
  <article>
    <h1>Making widgets</h1>
    <p>A widget is made   from three parts.
       Each part is cut by hand.</p>
    <h2>Parts</h2>
    <ul><li>The base</li><li>The arm</li></ul>
    <p>Line one<br>Line two</p>
    <table><tr><th>Part</th><th>Price</th></tr><tr><td>Base</td><td>4 USD</td></tr></table>
    <div hidden>Secret hidden text</div>
    <!-- a comment that is not content -->
  </article>
  <form action="/subscribe"><label>Email</label><input name="e"><button>Subscribe now</button></form>
</main>
<aside>Related: other stuff</aside>
<footer>Copyright Example Docs. Privacy. Terms.</footer>
<script>console.log("more script")</script>
</body></html>"""


def run(coro):
    return asyncio.run(coro)


def mock(handler, seen: list[httpx.Request] | None = None) -> httpx.MockTransport:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    return httpx.MockTransport(wrapped)


def html_response(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": "text/html; charset=utf-8"}, text=body)


# Search: each engine.


def test_duckduckgo_parses_unwraps_and_skips_ads() -> None:
    seen: list[httpx.Request] = []
    results = run(websearch.search("  widget   guide ", transport=mock(lambda r: html_response(DDG_HTML), seen)))

    assert results == [
        {"title": "Widget guide & reference", "url": "https://docs.example.com/widgets?page=2&lang=en",
         "snippet": "How to build widgets from parts, step by step.", "engine": "duckduckgo"},
        {"title": "Widget - Example Wiki", "url": "https://wiki.example.org/Widget",
         "snippet": "A widget is a small part.", "engine": "duckduckgo"},
    ]
    assert not any("shop.example" in r["url"] for r in results)
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://html.duckduckgo.com/html/"
    assert parse_qs(request.content.decode()) == {"q": ["widget guide"], "kl": ["wt-wt"]}
    assert request.headers["user-agent"] == "ProjectAthena/0.1 (+https://github.com/twrds/ProjectAthena)"
    assert "cookie" not in request.headers


def test_uddg_unwrapping() -> None:
    wrapped = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fnews.example%2Fa%3Fb%3D1%26c%3D2&amp;rut=abc"
    assert websearch.unwrap_duckduckgo(wrapped) == "https://news.example/a?b=1&c=2"
    assert websearch.unwrap_duckduckgo("https://duckduckgo.com/l/?uddg=http%3A%2F%2Fold.example%2F") == "http://old.example/"
    assert websearch.unwrap_duckduckgo("https://plain.example/page") == "https://plain.example/page"
    # A look-alike host is not unwrapped.
    assert websearch.unwrap_duckduckgo("https://duckduckgo.com.evil.example/l/?uddg=x").startswith("https://duckduckgo.com.evil")


def test_duckduckgo_respects_the_limit() -> None:
    results = run(websearch.search("widgets", limit=1, transport=mock(lambda r: html_response(DDG_HTML))))
    assert [r["url"] for r in results] == ["https://docs.example.com/widgets?page=2&lang=en"]


def test_duckduckgo_no_results_is_an_empty_list() -> None:
    page = '<html><body><div class="no-results">No results found for <b>zzqx</b>.</div></body></html>'
    assert run(websearch.search("zzqx", transport=mock(lambda r: html_response(page)))) == []


def test_duckduckgo_browser_check_is_an_error() -> None:
    with pytest.raises(NetworkFailure, match="browser check"):
        run(websearch.search("widgets", transport=mock(lambda r: html_response(DDG_ANOMALY, 202))))


def test_searxng_parses_json() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=SEARXNG_JSON)

    results = run(websearch.search("widgets & parts", engine="searxng", searxng_url="localhost:8888/",
                                   transport=mock(handler, seen)))
    assert results == [
        {"title": "Widgets & parts", "url": "https://parts.example/widgets", "snippet": "Every widget we sell.", "engine": "searxng"},
        {"title": "A short history of widgets", "url": "https://blog.example.net/widget-history", "snippet": "", "engine": "searxng"},
        {"title": "Widget", "url": "https://wiki.example.org/Widget", "snippet": "A small part.", "engine": "searxng"},
    ]
    url = seen[0].url
    assert (url.scheme, url.host, url.port, url.path) == ("http", "localhost", 8888, "/search")
    assert parse_qs(url.query.decode()) == {"q": ["widgets & parts"], "format": ["json"]}


def test_searxng_without_json_says_how_to_fix_it() -> None:
    transport = mock(lambda r: httpx.Response(403, text="Forbidden"))
    with pytest.raises(NetworkFailure, match="settings.yml"):
        run(websearch.search("widgets", engine="searxng", searxng_url="http://127.0.0.1:8080", transport=transport))


def test_searxng_html_instead_of_json() -> None:
    transport = mock(lambda r: html_response("<html>SearXNG</html>"))
    with pytest.raises(NetworkFailure, match="JSON"):
        run(websearch.search("widgets", engine="searxng", searxng_url="http://127.0.0.1:8080", transport=transport))


def test_brave_parses_json_and_sends_the_key() -> None:
    seen: list[httpx.Request] = []
    results = run(websearch.search("widgets", engine="brave", brave_key="test-brave-key", limit=5,
                                   transport=mock(lambda r: httpx.Response(200, json=BRAVE_JSON), seen)))
    assert results == [
        {"title": "Widget catalog", "url": "https://catalog.example.com/", "snippet": "The widget catalog for 2026.", "engine": "brave"},
        {"title": "Widget forum", "url": "https://forum.example.org/t/widgets", "snippet": "Ask about widgets.", "engine": "brave"},
    ]
    request = seen[0]
    assert (request.url.host, request.url.path) == ("api.search.brave.com", "/res/v1/web/search")
    assert parse_qs(request.url.query.decode()) == {"q": ["widgets"], "count": ["5"]}
    assert request.headers["x-subscription-token"] == "test-brave-key"


def test_brave_key_does_not_follow_a_redirect_to_another_host() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.search.brave.com":
            return httpx.Response(302, headers={"location": "https://mirror.example.com/search"})
        return httpx.Response(200, json=BRAVE_JSON)

    run(websearch.search("widgets", engine="brave", brave_key="test-brave-key", transport=mock(handler, seen)))
    assert [r.url.host for r in seen] == ["api.search.brave.com", "mirror.example.com"]
    assert "x-subscription-token" not in seen[1].headers


def test_brave_rejected_key() -> None:
    transport = mock(lambda r: httpx.Response(401, json={"error": "bad key"}))
    with pytest.raises(NetworkFailure, match="did not accept the API key"):
        run(websearch.search("widgets", engine="brave", brave_key="wrong", transport=transport))


# Search: bad input and engine errors.


@pytest.mark.parametrize("query", ["", "   ", "```\ncode only\n```", None])
def test_empty_query(query) -> None:
    with pytest.raises(BadRequest, match="Type something"):
        run(websearch.search(query, transport=mock(lambda r: pytest.fail("no request expected"))))


def test_missing_settings_and_unknown_engine() -> None:
    no_request = mock(lambda r: pytest.fail("no request expected"))
    with pytest.raises(BadRequest, match="SearXNG address"):
        run(websearch.search("widgets", engine="searxng", transport=no_request))
    with pytest.raises(BadRequest, match="Brave Search API key"):
        run(websearch.search("widgets", engine="brave", brave_key="  ", transport=no_request))
    with pytest.raises(BadRequest, match="Unknown search engine"):
        run(websearch.search("widgets", engine="altavista", transport=no_request))


def test_engine_error_status() -> None:
    with pytest.raises(NetworkFailure, match="HTTP 503"):
        run(websearch.search("widgets", transport=mock(lambda r: html_response("down", 503))))
    with pytest.raises(NetworkFailure, match="limiting requests"):
        run(websearch.search("widgets", transport=mock(lambda r: html_response("slow down", 429))))


def test_engine_cannot_be_reached() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(NetworkFailure, match="Could not reach DuckDuckGo"):
        run(websearch.search("widgets", transport=httpx.MockTransport(refuse)))
    with pytest.raises(NetworkFailure, match="Timed out waiting for SearXNG"):
        run(websearch.search("widgets", engine="searxng", searxng_url="http://127.0.0.1:8080", transport=httpx.MockTransport(slow)))


def test_query_cleanup() -> None:
    assert websearch.clean_query('  "best  widget\nglue" ') == "best widget glue"
    assert websearch.clean_query("glue ```rm -rf /``` strength") == "glue strength"
    long = websearch.clean_query("widget " * 100)
    assert len(long) <= websearch.MAX_QUERY and long.endswith("widget")


def test_requests_are_logged_as_search() -> None:
    purposes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        purposes.append(netlog.PURPOSE.get())
        return html_response(DDG_HTML)

    run(websearch.search("widgets", transport=httpx.MockTransport(handler)))
    run(reader.fetch_page("https://docs.example.com/", transport=httpx.MockTransport(handler)))
    assert purposes == ["search", "search"]


# Search: the guard.


def test_allowed_policy_blocks_a_search_engine_not_turned_on() -> None:
    guard = Guard(NetworkPolicy.ALLOWED, allowed_hosts=frozenset({"docs.example.com"}))
    with pytest.raises(EgressDenied, match="html.duckduckgo.com"):
        run(websearch.search("widgets", guard=guard, transport=mock(lambda r: pytest.fail("no request expected"))))
    allowed = Guard(NetworkPolicy.ALLOWED, allowed_hosts=frozenset({"duckduckgo.com"}))
    assert run(websearch.search("widgets", guard=allowed, transport=mock(lambda r: html_response(DDG_HTML))))


def test_an_enabled_endpoint_cannot_redirect_to_another_host() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://elsewhere.example.org/search?q=widgets"})

    guard = Guard(NetworkPolicy.ALLOWED, endpoint_enabled=True)
    with pytest.raises(EgressDenied, match="elsewhere.example.org"):
        run(websearch.search("widgets", engine="searxng", searxng_url="https://search.example.com",
                             guard=guard, transport=mock(handler, seen)))
    assert [r.url.host for r in seen] == ["search.example.com"]


# Reading pages.


def test_readable_text() -> None:
    seen: list[httpx.Request] = []
    page = run(reader.fetch_page("https://docs.example.com/widgets", transport=mock(lambda r: html_response(ARTICLE_HTML), seen)))

    assert page["url"] == "https://docs.example.com/widgets"
    assert page["title"] == "Making widgets | Example Docs"
    assert page["truncated"] is False
    assert page["text"] == (
        "# Making widgets\n\n"
        "A widget is made from three parts. Each part is cut by hand.\n\n"
        "## Parts\n\n"
        "- The base\n- The arm\n\n"
        "Line one\nLine two\n\n"
        "Part | Price\nBase | 4 USD"
    )
    for gone in ("TRACKING", "color: red", "Menu item", "Sign in", "Subscribe", "Related", "Copyright", "Secret hidden", "comment"):
        assert gone not in page["text"]
    assert seen[0].headers["accept-encoding"] == "identity"


def test_text_without_a_main_element() -> None:
    markup = "<html><body><nav>Home | About</nav><h3>Notes</h3><p>First.</p><div>Second <span>part</span>.</div></body></html>"
    title, text = reader.html_to_text(markup)
    assert title == ""
    assert text == "### Notes\n\nFirst.\n\nSecond part."


def test_plain_text_page() -> None:
    body = "Release notes\r\n\r\n\r\n\r\n- Faster widgets   \r\n- Fewer bugs\r\n"
    transport = mock(lambda r: httpx.Response(200, headers={"content-type": "text/plain"}, text=body))
    page = run(reader.fetch_page("http://files.example.com/notes.txt", transport=transport))
    assert page == {"url": "http://files.example.com/notes.txt", "title": "",
                    "text": "Release notes\n\n- Faster widgets\n- Fewer bugs", "truncated": False}


def test_charset_from_meta() -> None:
    markup = '<html><head><meta charset="iso-8859-1"><title>Caf\xe9</title></head><body><p>Cr\xe8me br\xfbl\xe9e</p></body></html>'
    transport = mock(lambda r: httpx.Response(200, headers={"content-type": "text/html"}, content=markup.encode("latin-1")))
    page = run(reader.fetch_page("https://menu.example/", transport=transport))
    assert page["title"] == "Caf\xe9"
    assert page["text"] == "Cr\xe8me br\xfbl\xe9e"


def test_address_without_a_scheme_gets_https() -> None:
    seen: list[httpx.Request] = []
    run(reader.fetch_page("docs.example.com/widgets", transport=mock(lambda r: html_response(ARTICLE_HTML), seen)))
    assert str(seen[0].url) == "https://docs.example.com/widgets"


def test_redirects_are_followed_and_the_final_url_returned() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        if request.url.path == "/new":
            return httpx.Response(302, headers={"location": "https://cdn.example.net/widgets"})
        return html_response(ARTICLE_HTML)

    page = run(reader.fetch_page("http://docs.example.com/old", transport=mock(handler, seen)))
    assert page["url"] == "https://cdn.example.net/widgets"
    assert [str(r.url) for r in seen] == [
        "http://docs.example.com/old", "http://docs.example.com/new", "https://cdn.example.net/widgets"]


def test_too_many_redirects() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": f"/hop{len(seen)}"})

    with pytest.raises(NetworkFailure, match="Too many redirects"):
        run(reader.fetch_page("https://loop.example/", transport=mock(handler, seen)))
    assert len(seen) == reader.MAX_REDIRECTS + 1


def test_guard_blocks_a_tracker() -> None:
    with pytest.raises(EgressDenied, match="tracker"):
        run(reader.fetch_page("https://www.google-analytics.com/collect", transport=mock(lambda r: pytest.fail("no request expected"))))


def test_guard_blocks_a_redirect_to_cloud_metadata() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    with pytest.raises(EgressDenied, match="169.254"):
        run(reader.fetch_page("https://innocent.example.com/", transport=mock(handler, seen)))
    assert [r.url.host for r in seen] == ["innocent.example.com"]


def test_guard_blocks_a_redirect_to_a_tracker() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "https://stats.doubleclick.net/pixel"})

    with pytest.raises(EgressDenied, match="tracker"):
        run(reader.fetch_page("https://innocent.example.com/", transport=mock(handler, seen)))
    assert len(seen) == 1


def test_allowed_policy_blocks_a_host_not_turned_on() -> None:
    guard = Guard(NetworkPolicy.ALLOWED, allowed_hosts=frozenset({"docs.example.com"}))
    with pytest.raises(EgressDenied, match="not on your list"):
        run(reader.fetch_page("https://other.example.org/", guard=guard, transport=mock(lambda r: pytest.fail("no request expected"))))

    page = run(reader.fetch_page("https://docs.example.com/", guard=guard, transport=mock(lambda r: html_response(ARTICLE_HTML))))
    assert page["title"].startswith("Making widgets")

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://other.example.org/"})

    with pytest.raises(EgressDenied, match="other.example.org"):
        run(reader.fetch_page("https://docs.example.com/", guard=guard, transport=mock(handler, seen)))
    assert len(seen) == 1


def test_loopback_only_blocks_the_web() -> None:
    with pytest.raises(EgressDenied, match="this computer only"):
        run(reader.fetch_page("https://docs.example.com/", guard=Guard(NetworkPolicy.LOOPBACK_ONLY),
                              transport=mock(lambda r: pytest.fail("no request expected"))))


@pytest.mark.parametrize("url", ["ftp://files.example.com/a.txt", "file:///etc/hosts", "javascript:alert(1)"])
def test_only_http_and_https(url: str) -> None:
    with pytest.raises(InvalidURL):
        run(reader.fetch_page(url, transport=mock(lambda r: pytest.fail("no request expected"))))


def test_empty_address() -> None:
    with pytest.raises(BadRequest):
        run(reader.fetch_page("  "))


def _streamed(chunks: int, size: int, pulled: list[int], content_type: str = "text/html") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        async def body():
            for _ in range(chunks):
                pulled.append(1)
                yield b"<p>" + b"w" * (size - 8) + b"</p>\n"

        return httpx.Response(200, headers={"content-type": content_type}, content=body())

    return httpx.MockTransport(handler)


def test_download_is_capped() -> None:
    pulled: list[int] = []
    page = run(reader.fetch_page("https://huge.example/", max_chars=10_000_000,
                                 transport=_streamed(chunks=20, size=1_000_000, pulled=pulled)))
    assert len(pulled) <= 4  # 3 MB read and one chunk to see more follows; the rest never pulled
    assert page["truncated"] is True
    assert len(page["text"]) <= reader.MAX_BYTES


def test_page_at_exactly_the_cap_is_not_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "MAX_BYTES", 2_000)
    pulled: list[int] = []
    page = run(reader.fetch_page("https://exact.example/", transport=_streamed(chunks=2, size=1_000, pulled=pulled)))
    assert page["truncated"] is False


def test_page_of_another_type_is_not_read() -> None:
    pulled: list[int] = []
    page = run(reader.fetch_page("https://docs.example.com/manual.pdf",
                                 transport=_streamed(chunks=5, size=1_000, pulled=pulled, content_type="application/pdf")))
    assert page == {"url": "https://docs.example.com/manual.pdf", "title": "",
                    "text": "This page is application/pdf, which cannot be read as text.", "truncated": False,
                    "skipped": True}
    assert pulled == []


def test_xhtml_is_read() -> None:
    body = '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>X</title></head><body><p>Hello.</p></body></html>'
    transport = mock(lambda r: httpx.Response(200, headers={"content-type": "application/xhtml+xml"}, text=body))
    page = run(reader.fetch_page("https://x.example/", transport=transport))
    assert (page["title"], page["text"]) == ("X", "Hello.")


def test_truncation() -> None:
    paragraphs = "".join(f"<p>Paragraph {n} says something about widgets.</p>" for n in range(200))
    transport = mock(lambda r: html_response(f"<html><body>{paragraphs}</body></html>"))
    page = run(reader.fetch_page("https://long.example/", max_chars=500, transport=transport))
    assert page["truncated"] is True
    assert len(page["text"]) <= 500
    assert page["text"].startswith("Paragraph 0 says")
    assert page["text"].endswith("widgets.")

    short = run(reader.fetch_page("https://long.example/", max_chars=1_000_000, transport=transport))
    assert short["truncated"] is False


def test_http_error_page() -> None:
    with pytest.raises(NetworkFailure, match="HTTP 404"):
        run(reader.fetch_page("https://docs.example.com/missing", transport=mock(lambda r: html_response("Not found", 404))))


def test_page_without_text() -> None:
    page = run(reader.fetch_page("https://empty.example/", transport=mock(lambda r: html_response("<html><body><script>x()</script></body></html>"))))
    assert page["text"] == "The page has no readable text."
