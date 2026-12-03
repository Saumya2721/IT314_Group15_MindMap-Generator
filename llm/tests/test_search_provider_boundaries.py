import json
from unittest.mock import Mock

import httpx
import pytest
from config import Settings, ToolConfig
from contracts.models import ChunkSource
from research.models import ResearchSource
from tools import registry
from tools.base import ToolError
from tools.scholar_tool import ScholarTool
from tools.web_search_tool import TavilyWebSearchTool


@pytest.fixture
def mock_http(monkeypatch):
    def configure(response):
        client_type = httpx.AsyncClient
        calls = Mock(return_value=response)
        transport = httpx.MockTransport(calls)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs))
        return calls

    return configure


@pytest.mark.asyncio
async def test_tavily_passes_search_parameters_and_ignores_hits_without_a_url(mock_http):
    requests = mock_http(
        httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Notes", "content": "Useful text", "url": "https://example.org/notes"},
                    {"title": "Unlinked", "content": "should not be used"},
                    {"url": "https://example.org/link-only"},
                ]
            },
        )
    )
    tool = TavilyWebSearchTool(api_key="fake-key", max_results=3)
    assert tool.spec.name == "web_search"
    results = await tool.invoke(query="Sorting algorithms")

    assert [(r.source_title, r.source_url, r.content) for r in results] == [
        ("Notes", "https://example.org/notes", "Useful text"),
        (None, "https://example.org/link-only", ""),
    ]
    request = requests.call_args.args[0]
    assert request.method == "POST"
    assert json.loads(request.content) == {"api_key": "fake-key", "query": "Sorting algorithms", "max_results": 3}


@pytest.mark.asyncio
async def test_tavily_fails_cleanly_on_http_error_or_missing_key(mock_http):
    with pytest.raises(RuntimeError, match="SEARCH_API_KEY"):
        TavilyWebSearchTool(api_key="")
    mock_http(httpx.Response(429))
    with pytest.raises(ToolError, match=r"Web search failed:.*429"):
        await TavilyWebSearchTool(api_key="fake-key").invoke()


def test_tool_registry_omits_the_web_tool_when_initialization_fails(monkeypatch):
    settings = Settings(tools=ToolConfig(web_search_api_key="configured"))
    constructor = Mock(side_effect=RuntimeError("unavailable"))
    monkeypatch.setattr(registry, "TavilyWebSearchTool", constructor)

    tools = registry.build_tool_registry(settings)

    constructor.assert_called_once()
    assert "web_search" not in tools
    assert "scholar" in tools


def test_tool_registry_exposes_configured_tavily():
    settings = Settings(tools=ToolConfig(web_search_api_key="fake-key"))
    assert registry.build_tool_registry(settings)["web_search"].spec.name == "web_search"


@pytest.mark.asyncio
async def test_scholar_normalizes_doi_metadata_and_discards_malformed_entries(mock_http):
    requests = mock_http(
        httpx.Response(
            200,
            json={
                "data": [
                    23,
                    {"title": " "},
                    {
                        "title": " Graph study ",
                        "abstract": "a" * 6100,
                        "externalIds": {"DOI": "10.55/test study"},
                        "authors": [{"name": "Ada"}, {"no_name": True}],
                        "year": 2025,
                        "citationCount": 3,
                    },
                    {"title": " second ", "citationCount": -1, "url": "not-public", "year": True},
                ]
            },
        )
    )
    tool = ScholarTool(api_base="https://example.org/graph/v1/", api_key="fake-scholar", max_results=5)
    assert tool.spec.name == "scholar"
    assert await tool.invoke(query="  ") == []
    requests.assert_not_called()

    first, second = await tool.invoke(query="  Graph theory  ")

    assert first.source_title == "Graph study"
    assert first.content == "a" * 6000
    assert first.doi == "10.55/test study"
    assert first.source_url == "https://doi.org/10.55/test%20study"
    assert first.metadata["authors"] == ["Ada"]
    assert first.metadata["paper"]["citation_count"] == 3
    assert second.content == "second"
    assert second.metadata["year"] is None
    assert second.metadata["paper"]["citation_count"] is None
    assert second.source_url == "https://www.semanticscholar.org/search?q=second"
    request = requests.call_args.args[0]
    assert request.url.path == "/graph/v1/paper/search"
    assert request.url.params["query"] == "Graph theory"
    assert request.headers["x-api-key"] == "fake-scholar"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected_message"),
    [
        (httpx.Response(503), "Scholar search failed"),
        (httpx.Response(200, content=b"not JSON"), "Scholar search error"),
        (httpx.Response(200, json={"unexpected": []}), "invalid response"),
    ],
)
async def test_scholar_provider_errors_are_reported_to_the_pipeline(mock_http, response, expected_message):
    mock_http(response)
    with pytest.raises(ToolError, match=expected_message):
        await ScholarTool().invoke(query="Graph theory")


def test_unknown_cached_research_source_type_defaults_to_web_search():
    result = ResearchSource.from_dict({"content": "cached", "chunk_source": "old-source-type"})
    assert result.chunk_source == ChunkSource.WEB_SEARCH
    assert result.to_dict()["content"] == "cached"
    assert result.to_dict()["chunk_source"] == "web_search"
