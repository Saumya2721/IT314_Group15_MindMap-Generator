"""Coverage tests for mindmap_llm.tools.* modules."""

from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from config import get_settings
from providers.base import LLMResponse, ToolSpec
from tools import registry as tools_registry
from tools import web_reader
from tools.arxiv_tool import (
    ArxivTool,
    _clean_query,
    _normalize_doi,
    _reconstruct_openalex_abstract,
    _strip_jats_tags,
)
from tools.base import Tool, ToolError, ToolResult
from tools.fake_tools import (
    FakeArxivTool,
    FakeScholarTool,
    FakeWebPageReaderTool,
    FakeWebSearchTool,
    FakeWikipediaTool,
    build_fake_tool_registry,
)
from tools.policy import ToolQuotaLimiter, load_tool_policy
from tools.research_planner import execute_research_queries, plan_research_queries
from tools.scholar_tool import ScholarTool
from tools.web_reader import (
    SSRFProtectionError,
    WebPageReaderTool,
    fetch_web_page,
    fetch_web_page_async,
    html_to_markdown,
    validate_url_and_resolve_ip,
)
from tools.web_search_tool import TavilyWebSearchTool
from tools.wikipedia_tool import WikipediaTool

# ---------------------------------------------------------------------------
# tools/base.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_base_super_methods():
    class _BareTool(Tool):
        @property
        def spec(self) -> ToolSpec:
            return super().spec  # type: ignore[misc]

        async def invoke(self, **kwargs):
            return await super().invoke(**kwargs)  # type: ignore[misc]

    t = _BareTool()
    with pytest.raises(NotImplementedError):
        _ = t.spec
    with pytest.raises(NotImplementedError):
        await t.invoke()


# ---------------------------------------------------------------------------
# tools/web_reader.py
# ---------------------------------------------------------------------------


def test_validate_url_and_resolve_ip_edge_cases(monkeypatch):
    with pytest.raises(SSRFProtectionError, match="missing a valid hostname"):
        validate_url_and_resolve_ip("http://")

    def _gai_error(*args, **kwargs):
        raise socket.gaierror("DNS failed")

    monkeypatch.setattr(socket, "getaddrinfo", _gai_error)
    with pytest.raises(SSRFProtectionError, match="DNS resolution failed"):
        validate_url_and_resolve_ip("https://nonexistent.example.com")

    # IPv4-mapped IPv6 address pointing to loopback
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(10, 1, 0, "", ("::ffff:127.0.0.1", 0, 0, 0))])
    with pytest.raises(SSRFProtectionError, match="private or local IP"):
        validate_url_and_resolve_ip("https://mapped.example.com")

    # CGNAT 100.64.0.1 hits BLOCKED_NETWORKS loop (not caught by ip.is_private in Python 3.12)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 0, "", ("100.64.0.1", 0))])
    with pytest.raises(SSRFProtectionError, match="restricted IP address"):
        validate_url_and_resolve_ip("https://cgnat.example.com")

    # Empty addr_info list
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    with pytest.raises(SSRFProtectionError, match="No IP addresses found"):
        validate_url_and_resolve_ip("https://empty.example.com")


def test_html_to_markdown_stdlib_fallback_and_edge_cases(monkeypatch):
    assert html_to_markdown("   ") == ("", None)

    # Test _SimpleHTMLToMarkdownParser via lxml=None fallback
    monkeypatch.setattr(web_reader, "lxml", None)
    sample_html = """
    <html>
      <head>
        <title>Fallback Title</title>
        <style>.x{color:red}</style>
        <nav><p>ignored</p></nav>
        <script>alert(1)<script>nested</script></script>
      </head>
      <body>
        <h1>Heading 1</h1>
        <p>Paragraph text</p>
        <ul><li>Item A</li></ul>
        <blockquote>Quote here</blockquote>
        <table>
          <tr><th>Col1</th><th>Col2</th></tr>
          <tr><td></td><td></td></tr>
          <tr><td>Val1</td><td>Val2\nline2</td></tr>
        </table>
      </body>
    </html>
    """
    md, title = html_to_markdown(sample_html)
    assert title == "Fallback Title"
    assert "# Fallback Title" in md
    assert "# Heading 1" in md
    assert "Paragraph text" in md
    assert "- Item A" in md
    assert "> Quote here" in md
    assert "| Col1 | Col2 |" in md
    assert "| Val1 | Val2 line2 |" in md
    assert "alert" not in md


def test_html_to_markdown_lxml_branches(monkeypatch):
    # Comments, <br>, inline tail, <pre>/<code>, empty table rows
    html_doc = """
    <html><body>
      <!-- top comment -->
      <p>Hello<br/>world<!-- inline comment --> after</p>
      <pre>print("hi")</pre>
      <table>
        <tr><td></td><td></td></tr>
        <tr><th>A</th><th>B</th></tr>
        <tr><td>1</td><td>2</td></tr>
      </table>
    </body></html>
    """
    md, _ = html_to_markdown(html_doc)
    assert "Hello world after" in md
    assert '```\nprint("hi")\n```' in md
    assert "| A | B |" in md

    # Fragment without <body> so doc.find(".//body") is None -> line 413
    fake_root = web_reader.lxml.html.fromstring("<p>No body wrapper</p>")
    with patch.object(web_reader.lxml.html, "fromstring", return_value=fake_root):
        md2, _ = html_to_markdown("<p>No body wrapper</p>")
        assert "No body wrapper" in md2

    with patch.object(web_reader.lxml.html, "fromstring", side_effect=ValueError("bad html")):
        assert html_to_markdown("  fallback &amp; text  ") == ("fallback & text", None)


class _FakeStreamResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        is_redirect: bool = False,
        raise_status: httpx.HTTPStatusError | None = None,
    ):
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})
        self._chunks = chunks or []
        self.is_redirect = is_redirect
        self._raise_status = raise_status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def raise_for_status(self):
        if self._raise_status is not None:
            raise self._raise_status

    async def aiter_raw(self, chunk_size: int = 8192):
        for c in self._chunks:
            yield c


@pytest.mark.asyncio
async def test_fetch_web_page_async_errors_and_sync_wrapper(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 0, "", ("93.184.216.34", 0))])

    # Unsupported port or credentials
    with pytest.raises(SSRFProtectionError, match="unsupported credentials or port"):
        await fetch_web_page_async("https://user:pass@example.com/")
    with pytest.raises(SSRFProtectionError, match="unsupported credentials or port"):
        await fetch_web_page_async("https://example.com:8443/")

    # InvalidURL / ValueError
    with pytest.raises(ToolError, match="Invalid page URL"):
        await fetch_web_page_async("https://example.com:badport")

    # Redirect missing Location header
    def _make_client(stream_factory):
        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def stream(self, *a, **k):
                return stream_factory()

        return _Client

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _make_client(lambda: _FakeStreamResponse(status_code=302, is_redirect=True, headers={})),
    )
    with pytest.raises(ToolError, match="missing Location header"):
        await fetch_web_page_async("https://example.com")

    # Unsupported content-encoding
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _make_client(lambda: _FakeStreamResponse(headers={"content-encoding": "br"})),
    )
    with pytest.raises(ToolError, match="unsupported content encoding"):
        await fetch_web_page_async("https://example.com")

    # Size limit exceeded during chunk streaming
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _make_client(lambda: _FakeStreamResponse(chunks=[b"a" * 50, b"b" * 50])),
    )
    with pytest.raises(ToolError, match="exceeds the response size limit"):
        await fetch_web_page_async("https://example.com", max_bytes=60)

    # HTTPStatusError
    err_resp = httpx.Response(500, request=httpx.Request("GET", "https://example.com"))
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _make_client(
            lambda: _FakeStreamResponse(
                raise_status=httpx.HTTPStatusError("500", request=err_resp.request, response=err_resp)
            )
        ),
    )
    with pytest.raises(ToolError, match="status 500"):
        await fetch_web_page_async("https://example.com")

    # RequestError
    class _ErrClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, *a, **k):
            raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "AsyncClient", _ErrClient)
    with pytest.raises(ToolError, match="HTTP request failed"):
        await fetch_web_page_async("https://example.com")

    # Successful fetch inside running loop via fetch_web_page (ThreadPoolExecutor branch)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        _make_client(lambda: _FakeStreamResponse(chunks=[b"<html><title>Ok</title><body><p>Body</p></body></html>"])),
    )
    md, title = fetch_web_page("https://example.com")
    assert title == "Ok"
    assert "Body" in md


def test_fetch_web_page_sync_outside_loop(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 0, "", ("93.184.216.34", 0))])

    class _OkClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def stream(self, *a, **k):
            return _FakeStreamResponse(chunks=[b"<html><body><p>Sync</p></body></html>"])

    monkeypatch.setattr(httpx, "AsyncClient", _OkClient)
    md, _ = fetch_web_page("https://example.com")
    assert "Sync" in md


@pytest.mark.asyncio
async def test_web_page_reader_tool_error_paths(monkeypatch):
    tool = WebPageReaderTool()
    with pytest.raises(ToolError, match="URL argument is required"):
        await tool.invoke(url="")

    async def _raise_ssrf(**kwargs):
        raise SSRFProtectionError("blocked")

    monkeypatch.setattr(web_reader, "fetch_web_page_async", _raise_ssrf)
    with pytest.raises(ToolError, match="SSRF protection blocked"):
        await tool.invoke(url="https://example.com")

    async def _raise_generic(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(web_reader, "fetch_web_page_async", _raise_generic)
    with pytest.raises(ToolError, match="Failed to read web page"):
        await tool.invoke(url="https://example.com")


# ---------------------------------------------------------------------------
# tools/arxiv_tool.py
# ---------------------------------------------------------------------------


def test_arxiv_helper_functions():
    long_q = "word " * 80
    cleaned = _clean_query(long_q, max_len=30)
    assert len(cleaned) <= 30

    assert _reconstruct_openalex_abstract(None) == ""
    assert _reconstruct_openalex_abstract({}) == ""
    assert _reconstruct_openalex_abstract({123: [0], "bad": "not-list", "neg": [-1]}) == ""
    assert _strip_jats_tags("") == ""
    assert _normalize_doi(12345) is None


@pytest.mark.asyncio
async def test_arxiv_tool_spec_timeout_and_fallbacks(monkeypatch):
    tool = ArxivTool(min_interval_s=0.05, openalex_api_key="oa-key")
    assert tool.spec.name == "arxiv_search"
    assert await tool.invoke(query="   ") == []

    # _effective_timeout with good and bad budgets
    assert tool._effective_timeout({"budget": SimpleNamespace(remaining=lambda: 5.0)}) == 5.0
    assert tool._effective_timeout({"budget": SimpleNamespace(remaining=lambda: "bad")}) == 15.0

    # Primary rate-limit sleep + parse error -> OpenAlex -> Crossref -> EuropePMC
    sleep_calls: list[float] = []

    async def _fake_sleep(delay):
        sleep_calls.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    def _resp(url, *, status_code=200, text="", json_data=None):
        req = httpx.Request("GET", url)
        if json_data is not None:
            return httpx.Response(status_code, json=json_data, request=req)
        return httpx.Response(status_code, text=text, request=req)

    # 1. Primary returns invalid XML (with last_request_ts > 0 to hit sleep)
    tool._last_request_ts = 9999999999.0  # future monotonic won't wait, use real monotonic
    import time as _time

    tool._last_request_ts = _time.monotonic()

    requested_hosts: list[str] = []

    class _ClientAllEmpty:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            request_url = httpx.URL(url)
            host = request_url.host
            requested_hosts.append(host)
            if host == "export.arxiv.org":
                return _resp(url, text="<not-valid-xml")
            if host == "api.openalex.org":
                return _resp(
                    url,
                    json_data={
                        "results": [
                            "not-a-dict",
                            {"title": ""},
                            {"title": "No URL Paper", "ids": {}, "primary_location": {}},
                        ]
                    },
                )
            if host == "api.crossref.org":
                return _resp(
                    url,
                    json_data={
                        "message": {
                            "items": [
                                "not-a-dict",
                                {"title": [""]},
                                {"title": ["No URL Crossref"]},
                            ]
                        }
                    },
                )
            if host == "www.ebi.ac.uk" and request_url.path == "/europepmc/webservices/rest/search":
                return _resp(
                    url,
                    json_data={
                        "resultList": {
                            "result": [
                                "not-a-dict",
                                {"title": ""},
                                {"title": "No URL EPMC"},
                                {"title": "PMC Paper", "pmcid": "PMC12345", "pubYear": "bad-year"},
                                {"title": "PMID Paper", "pmid": "99999", "pubYear": "2023"},
                            ]
                        }
                    },
                )
            raise AssertionError(url)

    monkeypatch.setattr(httpx, "AsyncClient", _ClientAllEmpty)
    results = await tool.invoke(query="neural nets")
    assert len(results) == 2
    assert results[0].source_url == "https://europepmc.org/article/PMC/PMC12345"
    assert results[0].metadata["year"] is None
    assert results[1].source_url == "https://europepmc.org/article/MED/99999"
    assert results[1].metadata["year"] == 2023
    assert requested_hosts == ["export.arxiv.org", "api.openalex.org", "api.crossref.org", "www.ebi.ac.uk"]
    assert sleep_calls

    # 2. Non-list payloads across fallbacks -> any_fallback_ok returns []
    class _ClientNonList:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            if httpx.URL(url).host == "export.arxiv.org":
                return _resp(url, status_code=500, text="err")
            return _resp(
                url, json_data={"results": "bad", "message": {"items": "bad"}, "resultList": {"result": "bad"}}
            )

    monkeypatch.setattr(httpx, "AsyncClient", _ClientNonList)
    assert await tool.invoke(query="transformers") == []


# ---------------------------------------------------------------------------
# tools/web_search_tool.py, scholar_tool.py, wikipedia_tool.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tavily_web_search_tool(monkeypatch):
    with pytest.raises(RuntimeError, match="SEARCH_API_KEY"):
        TavilyWebSearchTool("")

    tool = TavilyWebSearchTool("key-123")
    assert tool.spec.name == "web_search"

    class _OkClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kwargs):
            return httpx.Response(
                200,
                json={"results": [{"title": "T1", "content": "C1", "url": "https://a.com"}, {"content": "no url"}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _OkClient)
    res = await tool.invoke(query="python")
    assert len(res) == 1
    assert res[0].source_url == "https://a.com"

    class _ErrClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kwargs):
            raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "AsyncClient", _ErrClient)
    with pytest.raises(ToolError, match="Web search failed"):
        await tool.invoke(query="python")


@pytest.mark.asyncio
async def test_scholar_tool_edge_cases(monkeypatch):
    tool = ScholarTool()
    assert tool.spec.name == "scholar"
    assert await tool.invoke(query="  ") == []

    # HTTPError
    class _HttpErrClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            raise httpx.ConnectError("fail")

    monkeypatch.setattr(httpx, "AsyncClient", _HttpErrClient)
    with pytest.raises(ToolError, match="Scholar search failed"):
        await tool.invoke(query="ai")

    # ValueError from resp.json()
    class _BadJsonClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            return httpx.Response(200, text="not json", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _BadJsonClient)
    with pytest.raises(ToolError, match="Scholar search error"):
        await tool.invoke(query="ai")

    # Invalid response structure
    class _InvalidPayloadClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            return httpx.Response(200, json={"data": "not-a-list"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _InvalidPayloadClient)
    with pytest.raises(ToolError, match="invalid response"):
        await tool.invoke(query="ai")

    # Skipped items (non-dict and blank title)
    class _SkippableItemsClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            return httpx.Response(
                200,
                json={"data": ["bad", {"title": "   "}]},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _SkippableItemsClient)
    assert await tool.invoke(query="ai") == []


@pytest.mark.asyncio
async def test_wikipedia_tool_edge_cases(monkeypatch):
    dm = MagicMock()
    dm.classify = AsyncMock(side_effect=RuntimeError("dm offline"))
    tool = WikipediaTool(decision_model=dm)
    assert tool.spec.name == "wikipedia"

    # Non-404 status on direct summary lookup -> raises ToolError
    class _Server500Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            return httpx.Response(500, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _Server500Client)
    with pytest.raises(ToolError, match="Wikipedia lookup failed"):
        await tool.invoke(query="Graph theory")

    # Non-dict JSON in _fetch_summary -> ToolError (not caught by except HTTPError)
    class _NonDictSummaryClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            return httpx.Response(200, json=["list"], request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _NonDictSummaryClient)
    with pytest.raises(ToolError, match="not a JSON object"):
        await tool.invoke(query="Graph theory")

    # Search returning non-dict JSON, then empty candidates, then cand 404 + dm failure fallback
    async with httpx.AsyncClient() as client:
        with patch.object(
            client,
            "get",
            AsyncMock(return_value=httpx.Response(200, json=["bad"], request=httpx.Request("GET", "https://x"))),
        ):
            assert await tool._search_and_rank_articles(client, "topic") == []

        with patch.object(
            client,
            "get",
            AsyncMock(
                return_value=httpx.Response(
                    200,
                    json={"query": {"search": [{"title": ""}]}},
                    request=httpx.Request("GET", "https://x"),
                )
            ),
        ):
            assert await tool._search_and_rank_articles(client, "topic") == []

    # Full invoke where direct is 404, search returns 2 candidates, dm fails, cand 1 is 404, cand 2 succeeds
    class _CandFallbackClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, **kwargs):
            if "page/summary/Unknown" in url:
                return httpx.Response(404, request=httpx.Request("GET", url))
            if "action=query" in str(kwargs.get("params", {})) or "w/api.php" in url:
                return httpx.Response(
                    200,
                    json={"query": {"search": [{"title": "MissingCand"}, {"title": "GoodCand"}]}},
                    request=httpx.Request("GET", url),
                )
            if "page/summary/MissingCand" in url:
                return httpx.Response(404, request=httpx.Request("GET", url))
            if "page/summary/GoodCand" in url:
                return httpx.Response(
                    200,
                    json={
                        "title": "GoodCand",
                        "extract": "Good extract.",
                        "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/GoodCand"}},
                    },
                    request=httpx.Request("GET", url),
                )
            if "mobile-sections" in url:
                return httpx.Response(200, json={"remaining": {"sections": []}}, request=httpx.Request("GET", url))
            raise AssertionError(url)

    monkeypatch.setattr(httpx, "AsyncClient", _CandFallbackClient)
    res = await tool.invoke(query="Unknown")
    assert len(res) == 1
    assert res[0].source_title == "GoodCand"


# ---------------------------------------------------------------------------
# tools/fake_tools.py, research_planner.py, policy.py, registry.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fake_tools_custom_results_empty_and_registry():
    custom = [ToolResult(content="c", source_title="t", source_url="https://x.test")]

    arxiv = FakeArxivTool()
    arxiv.set_custom_results(custom)
    assert await arxiv.invoke(query="q") == custom

    scholar = FakeScholarTool()
    scholar.set_custom_results(custom)
    assert await scholar.invoke(query="q") == custom
    scholar.set_custom_results(None)
    assert await scholar.invoke(query="  ") == []

    web = FakeWebSearchTool()
    web.set_custom_results(custom)
    assert await web.invoke(query="q") == custom
    web.set_custom_results(None)
    assert await web.invoke(query="  ") == []

    reader = FakeWebPageReaderTool()
    reader.set_custom_results(custom)
    assert await reader.invoke(url="https://x.test") == custom

    wiki = FakeWikipediaTool()
    wiki.set_custom_results(custom)
    assert await wiki.invoke(query="q") == custom
    wiki.set_custom_results(None)
    assert await wiki.invoke(query="  ") == []

    settings = get_settings()
    reg = build_fake_tool_registry(settings=settings, wrap_policy=True)
    assert {"arxiv_search", "scholar", "web_page_reader", "wikipedia"}.issubset(set(reg.keys()))


@pytest.mark.asyncio
async def test_research_planner_and_policy_and_registry(monkeypatch):
    dummy_llm = MagicMock()
    dummy_llm.generate = AsyncMock(return_value=LLMResponse(text='["a"]', tool_calls=[], stop_reason="end_turn"))
    assert await plan_research_queries(llm=dummy_llm, seed_text="My seed", n_queries=1) == ["My seed"]

    # Budget expires inside _safe_invoke & unexpected exception in tool.invoke
    class _FakeBudget:
        def __init__(self):
            self.calls = 0

        def is_expired(self):
            self.calls += 1
            return self.calls > 1

    class _ExplodingTool(Tool):
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(name="exp", description="d", input_schema={})

        async def invoke(self, **kwargs):
            raise RuntimeError("unexpected")

    budget = _FakeBudget()
    assert await execute_research_queries(tool=_ExplodingTool(), queries=["q1", "q2"], budget=budget) == []

    # Test unexpected exception when budget is None
    assert await execute_research_queries(tool=_ExplodingTool(), queries=["q1"]) == []

    # ToolQuotaLimiter.set_redis and sliding window popleft
    limiter = ToolQuotaLimiter()
    limiter.set_redis(None)
    assert await limiter.check_and_consume("u1", "tool", max_calls=2, window_s=10) is True
    # Push an old timestamp so popleft runs
    limiter._local_hits["u1:tool"].appendleft(0.0)
    assert await limiter.check_and_consume("u1", "tool", max_calls=2, window_s=10) is True

    # load_tool_policy("web_reader")
    settings = get_settings()
    pol = load_tool_policy("web_reader", settings)
    assert pol.name == "web_reader"

    # tools/registry.py with web_search_api_key set, normal & RuntimeError fallback
    from dataclasses import replace

    settings_with_key = replace(settings, tools=replace(settings.tools, web_search_api_key="tavily-key"))
    reg = tools_registry.build_tool_registry(settings_with_key)
    assert "web_search" in reg

    monkeypatch.setattr(tools_registry, "TavilyWebSearchTool", MagicMock(side_effect=RuntimeError("no key")))
    reg2 = tools_registry.build_tool_registry(settings_with_key)
    assert "web_search" not in reg2
