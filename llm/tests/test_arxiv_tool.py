"""Unit tests for ArxivTool headers, throttling cooldown, OpenAlex/Crossref/EuropePMC fallbacks."""

from __future__ import annotations

import os
from unittest.mock import patch
from urllib.parse import urlparse

import httpx
import pytest
from config import Settings
from tools.arxiv_tool import ARXIV_USER_AGENT, ArxivTool
from tools.base import ToolError
from tools.registry import build_tool_registry


class _MockTransportClient:
    """AsyncClient stand-in dispatching requests to a user-provided handler."""

    def __init__(self, handler):
        self._handler = handler

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url: str, params=None, headers=None):
        return await self._handler(url, params=params, headers=headers)


@pytest.mark.asyncio
async def test_arxiv_primary_success_sets_user_agent_and_cleans_query(monkeypatch):
    seen_calls: list[tuple[str, dict, dict]] = []
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2401.00001v1</id>
        <title>  Empirical Study of Neural Scaling  </title>
        <summary>  Key findings on neural scaling laws.  </summary>
      </entry>
    </feed>"""

    async def handler(url: str, params=None, headers=None):
        seen_calls.append((url, dict(params or {}), dict(headers or {})))
        return httpx.Response(200, text=atom_xml, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _MockTransportClient(handler))

    tool = ArxivTool(min_interval_s=0.0)
    results = await tool.invoke(query="Deep Learning, explain neural   empirical study")

    assert len(results) == 1
    assert results[0].source_title == "Empirical Study of Neural Scaling"
    assert results[0].content == "Key findings on neural scaling laws."
    assert results[0].source_url == "http://arxiv.org/abs/2401.00001v1"

    url, params, headers = seen_calls[0]
    assert url == "https://export.arxiv.org/api/query"
    assert params["search_query"] == "all:Deep Learning explain neural empirical study"
    assert headers["User-Agent"] == ARXIV_USER_AGENT
    assert "application/atom+xml" in headers["Accept"]


@pytest.mark.asyncio
async def test_arxiv_403_falls_back_to_openalex_and_activates_cooldown(monkeypatch):
    called_urls: list[str] = []
    seen_oa_headers: list[dict] = []

    async def handler(url: str, params=None, headers=None):
        called_urls.append(url)
        host = urlparse(url).hostname
        if host == "export.arxiv.org":
            return httpx.Response(403, text="403 Forbidden", request=httpx.Request("GET", url))
        if host == "api.openalex.org":
            seen_oa_headers.append(dict(headers or {}))
            payload = {
                "results": [
                    {
                        "id": "https://openalex.org/W123",
                        "title": "Deep Learning Empirical Study",
                        "doi": "https://doi.org/10.48550/arXiv.2212.08109",
                        "publication_year": 2023,
                        "cited_by_count": 42,
                        "ids": {
                            "openalex": "https://openalex.org/W123",
                            "arxiv": "https://arxiv.org/abs/2212.08109",
                        },
                        "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
                        "abstract_inverted_index": {"Deep": [0], "learning": [1, 3], "empirical": [2], "study.": [4]},
                    }
                ]
            }
            return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _MockTransportClient(handler))

    tool = ArxivTool(openalex_api_key="oa-secret-key", min_interval_s=0.0, blocked_cooldown_s=300.0)
    first = await tool.invoke(query="deep learning empirical study")

    assert len(first) == 1
    assert first[0].source_url == "https://arxiv.org/abs/2212.08109"
    assert first[0].content == "Deep learning empirical learning study."
    assert first[0].doi == "10.48550/arXiv.2212.08109"
    assert first[0].attribution == "OpenAlex (arXiv)"
    assert first[0].metadata["authors"] == ["Ada Lovelace"]
    assert seen_oa_headers[0]["Authorization"] == "Bearer oa-secret-key"

    # Second call during cooldown skips blocked export.arxiv.org completely
    called_urls.clear()
    second = await tool.invoke(query="neural scaling")
    assert len(second) == 1
    assert called_urls == ["https://api.openalex.org/works"]


@pytest.mark.asyncio
async def test_arxiv_falls_back_to_crossref_when_openalex_rate_limited(monkeypatch):
    async def handler(url: str, params=None, headers=None):
        host = urlparse(url).hostname
        if host == "export.arxiv.org":
            return httpx.Response(403, text="Forbidden", request=httpx.Request("GET", url))
        if host == "api.openalex.org":
            return httpx.Response(429, json={"error": "rate limit"}, request=httpx.Request("GET", url))
        if host == "api.crossref.org":
            payload = {
                "message": {
                    "items": [
                        {
                            "title": ["Empirical Neural Architectures"],
                            "URL": "https://doi.org/10.1000/test-doi",
                            "DOI": "10.1000/test-doi",
                            "abstract": "<jats:p>We evaluate <jats:italic>deep</jats:italic> models.</jats:p>",
                            "author": [{"given": "Alan", "family": "Turing"}],
                            "published": {"date-parts": [[2024, 5]]},
                        }
                    ]
                }
            }
            return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _MockTransportClient(handler))

    tool = ArxivTool(min_interval_s=0.0)
    results = await tool.invoke(query="empirical neural architectures")

    assert len(results) == 1
    assert results[0].source_title == "Empirical Neural Architectures"
    assert results[0].content == "We evaluate deep models."
    assert results[0].source_url == "https://doi.org/10.1000/test-doi"
    assert results[0].metadata["authors"] == ["Alan Turing"]
    assert results[0].metadata["year"] == 2024


@pytest.mark.asyncio
async def test_arxiv_falls_back_to_europepmc_and_raises_only_when_all_fail(monkeypatch):
    async def handler_epmc(url: str, params=None, headers=None):
        if urlparse(url).hostname == "www.ebi.ac.uk":
            payload = {
                "resultList": {
                    "result": [
                        {
                            "title": "Graph Oversmoothing Study",
                            "abstractText": "Spectral analysis of oversmoothing.",
                            "doi": "10.1016/j.mex.2026.104254",
                            "authorString": "Jane Doe, John Smith",
                            "pubYear": "2026",
                        }
                    ]
                }
            }
            return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
        return httpx.Response(503, text="Unavailable", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _MockTransportClient(handler_epmc))
    tool = ArxivTool(min_interval_s=0.0)
    results = await tool.invoke(query="oversmoothing")
    assert len(results) == 1
    assert results[0].attribution == "EuropePMC"
    assert results[0].source_url == "https://doi.org/10.1016/j.mex.2026.104254"

    async def handler_all_fail(url: str, params=None, headers=None):
        return httpx.Response(503, text="Down", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _MockTransportClient(handler_all_fail))
    tool_fail = ArxivTool(min_interval_s=0.0)
    with pytest.raises(ToolError, match="arXiv search failed"):
        await tool_fail.invoke(query="oversmoothing")


def test_registry_wires_openalex_api_key_to_arxiv_tool():
    with patch.dict(os.environ, {"OPENALEX_API_KEY": "test-oa-key"}, clear=False):
        settings = Settings()
        registry = build_tool_registry(settings)
        wrapped = registry["arxiv_search"]
        inner = getattr(wrapped, "_tool", wrapped)
        assert getattr(inner, "_openalex_api_key", "") == "test-oa-key"
