from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from tools import web_reader
from tools.base import ToolError


@pytest.mark.parametrize("use_fallback", [False, True])
def test_html_reader_preserves_document_structure_with_or_without_lxml(monkeypatch, use_fallback):
    if use_fallback:
        monkeypatch.setattr(web_reader, "lxml", None)
    raw = """
       <html><head><title>Examples</title></head><body>
       <nav><span>Navigation text</span></nav>
       <article>Intro <strong>text</strong><h2>Title</h2>Closing text
       <p>Keep <!-- note -->the <em>inline</em> words<br> together.</p>
       <ol><li>First</li><li></li><li>Last</li></ol>
       <blockquote>Quoted content.</blockquote>
       <table><tr><th>Feature</th><th>State</th></tr>
       <tr><td> </td><td> </td></tr><tr><td>Map</td><td>Ready</td></tr></table>
       </article>
       </body></html>
    """
    markdown, title = web_reader.html_to_markdown(raw)
    assert title == "Examples"
    for expected in (
        "# Examples",
        "Intro text",
        "## Title",
        "Closing text",
        "- First",
        "- Last",
        "> Quoted content.",
        "| Feature | State |",
        "| --- | --- |",
        "| Map | Ready |",
    ):
        assert expected in markdown
    assert "Navigation text" not in markdown
    assert "|  |  |" not in markdown
    assert "inline" in markdown


def test_html_reader_handles_empty_pages_fragments_and_lxml_parse_failure(monkeypatch):
    assert web_reader.html_to_markdown(" \n ") == ("", None)
    markdown, title = web_reader.html_to_markdown("<pre>key = value</pre>")
    assert title is None
    assert "key = value" in markdown
    monkeypatch.setattr(web_reader.lxml.html, "fromstring", Mock(side_effect=ValueError("cannot parse")))
    assert web_reader.html_to_markdown(" A &amp; B ") == ("A & B", None)


@pytest.mark.parametrize(
    ("response", "pattern"),
    [
        (httpx.Response(302), "missing Location"),
        (httpx.Response(200, headers={"content-encoding": "gzip"}), "unsupported content encoding"),
        (httpx.Response(404), "status 404"),
        (httpx.ConnectError("offline"), "request failed"),
    ],
)
@pytest.mark.asyncio
async def test_web_reader_translates_protocol_and_network_failures(monkeypatch, response, pattern):
    host = "8.8.8.8"
    real_client = httpx.AsyncClient
    calls = Mock(side_effect=[response])
    transport = httpx.MockTransport(calls)
    monkeypatch.setattr(
        web_reader.socket,
        "getaddrinfo",
        lambda name, port: [(2, 1, 0, "", (host, 0))],
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))

    with pytest.raises(ToolError, match=pattern):
        await web_reader.fetch_web_page_async("https://docs.example.org/page")

    request = calls.call_args.args[0]
    assert request.url.host == host
    assert request.headers["Host"] == "docs.example.org"
    assert request.headers["Accept-Encoding"] == "identity"


@pytest.mark.asyncio
async def test_tool_requires_a_url_and_wraps_fetch_errors(monkeypatch):
    failure = AsyncMock(side_effect=OSError("Offline"))
    monkeypatch.setattr(web_reader, "fetch_web_page_async", failure)
    tool = web_reader.WebPageReaderTool()
    with pytest.raises(ToolError, match="URL argument is required"):
        await tool.invoke()
    failure.assert_not_awaited()
    with pytest.raises(ToolError, match="Failed to read web page"):
        await tool.invoke(url="https://docs.example.org/")


def test_sync_web_reader_can_run_without_an_existing_event_loop(monkeypatch):
    fetch = AsyncMock(return_value=("Text", "Title"))
    monkeypatch.setattr(web_reader, "fetch_web_page_async", fetch)
    assert web_reader.fetch_web_page("https://docs.example.org/", 2, 1, 1000) == ("Text", "Title")
    fetch.assert_awaited_once_with("https://docs.example.org/", 2, 1, 1000)


@pytest.mark.asyncio
async def test_sync_web_reader_can_be_called_from_an_existing_event_loop(monkeypatch):
    fetch = AsyncMock(return_value=("Text", "Title"))
    monkeypatch.setattr(web_reader, "fetch_web_page_async", fetch)
    assert web_reader.fetch_web_page("https://docs.example.org/", 2, 1, 1000) == ("Text", "Title")
    fetch.assert_awaited_once_with("https://docs.example.org/", 2, 1, 1000)
