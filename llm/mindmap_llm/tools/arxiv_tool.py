from __future__ import annotations

import asyncio
import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote

import httpx
from providers.base import ToolSpec
from tools.base import Tool, ToolError, ToolResult
from tracing import trace_span

logger = logging.getLogger(__name__)

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
ARXIV_USER_AGENT = (
    "MindMapGenerator/1.0 (https://github.com/Saumya2721/IT314_Group15_MindMap-Generator; "
    "mailto:contact@mindmap-generator.example)"
)
DEFAULT_ARXIV_API_BASE = "https://export.arxiv.org/api/query"
DEFAULT_OPENALEX_API_BASE = "https://api.openalex.org/works"
ARXIV_OPENALEX_SOURCE_ID = "S4306400194"
DEFAULT_CROSSREF_API_BASE = "https://api.crossref.org/works"
DEFAULT_EUROPEPMC_API_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
_BLOCKED_STATUS_CODES = frozenset({403, 429})
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_query(raw: str, max_len: int = 240) -> str:
    """Normalize punctuation/whitespace so natural-language prompts form valid search queries."""
    cleaned = re.sub(r"[,;]+", " ", raw or "")
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rsplit(" ", 1)[0] or cleaned[:max_len]
    return cleaned


def _reconstruct_openalex_abstract(inverted_index: Any) -> str:
    """Reconstruct abstract text from OpenAlex `abstract_inverted_index`."""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    tokens: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if type(pos) is int and pos >= 0:
                tokens.append((pos, word))
    if not tokens:
        return ""
    tokens.sort(key=lambda pair: pair[0])
    return " ".join(word for _, word in tokens).strip()[:6000]


def _strip_jats_tags(raw: str) -> str:
    """Strip JATS/HTML markup from Crossref abstracts."""
    if not raw:
        return ""
    text = _HTML_TAG_RE.sub(" ", html.unescape(raw))
    return " ".join(text.split())[:6000]


def _normalize_doi(raw_doi: Any) -> str | None:
    if not isinstance(raw_doi, str):
        return None
    val = raw_doi.strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if val.lower().startswith(prefix):
            val = val[len(prefix) :].strip()
    return val or None


class ArxivTool(Tool):
    """Academic/preprint search via arXiv API with OpenAlex (arXiv), Crossref, and EuropePMC fallbacks."""

    def __init__(
        self,
        api_base: str = DEFAULT_ARXIV_API_BASE,
        timeout_s: float = 15.0,
        max_results: int = 5,
        openalex_api_base: str = DEFAULT_OPENALEX_API_BASE,
        openalex_api_key: str = "",
        crossref_api_base: str = DEFAULT_CROSSREF_API_BASE,
        europepmc_api_base: str = DEFAULT_EUROPEPMC_API_BASE,
        min_interval_s: float = 3.0,
        blocked_cooldown_s: float = 300.0,
    ):
        self._api_base = api_base
        self._timeout_s = timeout_s
        self._max_results = max_results
        self._openalex_api_base = openalex_api_base
        self._openalex_api_key = openalex_api_key.strip()
        self._crossref_api_base = crossref_api_base
        self._europepmc_api_base = europepmc_api_base
        self._min_interval_s = max(0.0, min_interval_s)
        self._blocked_cooldown_s = max(0.0, blocked_cooldown_s)
        self._lock = asyncio.Lock()
        self._last_request_ts = 0.0
        self._arxiv_blocked_until = 0.0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="arxiv_search",
            description="Search arXiv for papers relevant to a topic. Use for academic/technical grounding.",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        )

    def _effective_timeout(self, kwargs: dict[str, Any]) -> float:
        budget = kwargs.get("budget")
        if budget is not None and callable(getattr(budget, "remaining", None)):
            try:
                remaining = float(budget.remaining())
                if remaining > 0:
                    return max(1.0, min(self._timeout_s, remaining))
            except (TypeError, ValueError):
                pass
        return self._timeout_s

    async def _query_arxiv_primary(
        self, client: httpx.AsyncClient, query_val: str, timeout_s: float
    ) -> list[ToolResult]:
        """Query export.arxiv.org with descriptive User-Agent and polite request spacing."""
        params: dict[str, str | int] = {
            "search_query": f"all:{query_val}",
            "start": 0,
            "max_results": self._max_results,
        }
        headers = {
            "User-Agent": ARXIV_USER_AGENT,
            "Accept": "application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.8",
        }

        async with self._lock:
            now = time.monotonic()
            if now < self._arxiv_blocked_until:
                raise httpx.HTTPStatusError(
                    "arXiv primary endpoint in cooldown after upstream block",
                    request=httpx.Request("GET", self._api_base),
                    response=httpx.Response(403),
                )
            if self._min_interval_s > 0 and self._last_request_ts > 0:
                elapsed = now - self._last_request_ts
                delay = self._min_interval_s - elapsed
                if delay > 0:
                    await asyncio.sleep(min(delay, max(0.0, timeout_s - 1.0)))

            self._last_request_ts = time.monotonic()
            resp = await client.get(self._api_base, params=params, headers=headers)
            if resp.status_code in _BLOCKED_STATUS_CODES and self._blocked_cooldown_s > 0:
                self._arxiv_blocked_until = time.monotonic() + self._blocked_cooldown_s
            resp.raise_for_status()

        try:
            root = ET.fromstring(resp.text)
        except ET.ParseError as exc:
            raise ToolError(f"arXiv returned unparseable XML: {exc}") from exc

        results: list[ToolResult] = []
        for entry in root.findall("atom:entry", ATOM_NS):
            title = (entry.findtext("atom:title", default="", namespaces=ATOM_NS) or "").strip()
            summary = (entry.findtext("atom:summary", default="", namespaces=ATOM_NS) or "").strip()
            link = entry.findtext("atom:id", default="", namespaces=ATOM_NS) or ""
            if title and link:
                results.append(ToolResult(content=summary or title, source_title=title, source_url=link))
        return results

    async def _query_openalex_arxiv(self, client: httpx.AsyncClient, query_val: str) -> list[ToolResult]:
        """Fallback 1: OpenAlex works filtered to arXiv repository records."""
        params: dict[str, str | int] = {
            "search": query_val,
            "filter": f"locations.source.id:{ARXIV_OPENALEX_SOURCE_ID}",
            "per-page": self._max_results,
            "select": "id,title,ids,doi,publication_year,cited_by_count,authorships,primary_location,abstract_inverted_index",
        }
        headers = {"User-Agent": ARXIV_USER_AGENT}
        if self._openalex_api_key:
            headers["Authorization"] = f"Bearer {self._openalex_api_key}"

        resp = await client.get(self._openalex_api_base, params=params, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        works = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(works, list):
            return []

        results: list[ToolResult] = []
        for work in works[: self._max_results]:
            if not isinstance(work, dict):
                continue
            raw_title = work.get("title")
            title = raw_title.strip() if isinstance(raw_title, str) else ""
            if not title:
                continue

            abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
            raw_ids = work.get("ids")
            ids: dict[str, Any] = raw_ids if isinstance(raw_ids, dict) else {}
            doi = _normalize_doi(work.get("doi") or ids.get("doi"))
            doi_url = f"https://doi.org/{quote(doi, safe='/')}" if doi else None
            raw_primary_loc = work.get("primary_location")
            primary_loc: dict[str, Any] = raw_primary_loc if isinstance(raw_primary_loc, dict) else {}
            candidates = (ids.get("arxiv"), primary_loc.get("landing_page_url"), doi_url, work.get("id"))
            source_url = next(
                (u.strip() for u in candidates if isinstance(u, str) and u.strip().startswith(("https://", "http://"))),
                "",
            )
            if not source_url:
                continue

            raw_authorships = work.get("authorships")
            authorships: list[Any] = raw_authorships if isinstance(raw_authorships, list) else []
            authors = [
                a["author"]["display_name"]
                for a in authorships
                if isinstance(a, dict) and isinstance(a.get("author"), dict) and a["author"].get("display_name")
            ]
            raw_year = work.get("publication_year")
            year = raw_year if type(raw_year) is int else None
            cited = work.get("cited_by_count")
            results.append(
                ToolResult(
                    content=abstract or title,
                    source_title=title,
                    source_url=source_url,
                    doi=doi,
                    attribution="OpenAlex (arXiv)",
                    metadata={
                        "authors": authors,
                        "year": year,
                        "paper": {
                            "title": title,
                            "abstract": abstract or None,
                            "year": year,
                            "citation_count": cited if type(cited) is int and cited >= 0 else None,
                            "doi_url": doi_url,
                        },
                    },
                )
            )
        return results

    async def _query_crossref(self, client: httpx.AsyncClient, query_val: str) -> list[ToolResult]:
        """Fallback 2a: Crossref polite-pool scholarly search with abstracts."""
        params: dict[str, str | int] = {
            "query": query_val,
            "filter": "has-abstract:true",
            "rows": self._max_results,
            "select": "title,URL,abstract,DOI,author,published",
        }
        headers = {"User-Agent": ARXIV_USER_AGENT}
        resp = await client.get(self._crossref_api_base, params=params, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("message", {}).get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return []

        results: list[ToolResult] = []
        for item in items[: self._max_results]:
            if not isinstance(item, dict):
                continue
            titles = item.get("title")
            title = titles[0].strip() if isinstance(titles, list) and titles and isinstance(titles[0], str) else ""
            if not title:
                continue
            abstract = _strip_jats_tags(item.get("abstract") or "")
            doi = _normalize_doi(item.get("DOI"))
            doi_url = f"https://doi.org/{quote(doi, safe='/')}" if doi else None
            raw_url = item.get("URL")
            source_url = (
                raw_url.strip()
                if isinstance(raw_url, str) and raw_url.strip().startswith(("https://", "http://"))
                else (doi_url or "")
            )
            if not source_url:
                continue

            raw_author_list = item.get("author")
            raw_authors: list[Any] = raw_author_list if isinstance(raw_author_list, list) else []
            authors = [
                f"{a.get('given', '')} {a.get('family', '')}".strip()
                for a in raw_authors
                if isinstance(a, dict) and (a.get("given") or a.get("family"))
            ]
            date_parts = (
                item.get("published", {}).get("date-parts", [[None]])
                if isinstance(item.get("published"), dict)
                else [[None]]
            )
            year_val = date_parts[0][0] if date_parts and isinstance(date_parts[0], list) and date_parts[0] else None
            year = year_val if type(year_val) is int else None
            results.append(
                ToolResult(
                    content=abstract or title,
                    source_title=title,
                    source_url=source_url,
                    doi=doi,
                    attribution="Crossref",
                    metadata={
                        "authors": authors,
                        "year": year,
                        "paper": {
                            "title": title,
                            "abstract": abstract or None,
                            "year": year,
                            "citation_count": None,
                            "doi_url": doi_url,
                        },
                    },
                )
            )
        return results

    async def _query_europepmc(self, client: httpx.AsyncClient, query_val: str) -> list[ToolResult]:
        """Fallback 2b: EuropePMC scholarly REST search."""
        params: dict[str, str | int] = {
            "query": query_val,
            "pageSize": self._max_results,
            "format": "json",
            "resultType": "core",
        }
        headers = {"User-Agent": ARXIV_USER_AGENT}
        resp = await client.get(self._europepmc_api_base, params=params, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("resultList", {}).get("result") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return []

        results: list[ToolResult] = []
        for item in items[: self._max_results]:
            if not isinstance(item, dict):
                continue
            raw_title = item.get("title")
            title = _strip_jats_tags(raw_title) if isinstance(raw_title, str) else ""
            if not title:
                continue
            raw_abs = item.get("abstractText")
            abstract = _strip_jats_tags(raw_abs) if isinstance(raw_abs, str) else ""
            doi = _normalize_doi(item.get("doi"))
            doi_url = f"https://doi.org/{quote(doi, safe='/')}" if doi else None
            pmcid = item.get("pmcid") if isinstance(item.get("pmcid"), str) else ""
            pmid = item.get("pmid") if isinstance(item.get("pmid"), str) else ""
            if doi_url:
                source_url = doi_url
            elif pmcid:
                source_url = f"https://europepmc.org/article/PMC/{quote(pmcid.strip())}"
            elif pmid:
                source_url = f"https://europepmc.org/article/MED/{quote(pmid.strip())}"
            else:
                continue

            raw_year = item.get("pubYear")
            try:
                year = int(raw_year) if raw_year else None
            except (TypeError, ValueError):
                year = None
            author_str = item.get("authorString") if isinstance(item.get("authorString"), str) else ""
            authors = [a.strip() for a in author_str.split(",") if a.strip()] if author_str else []
            results.append(
                ToolResult(
                    content=abstract or title,
                    source_title=title,
                    source_url=source_url,
                    doi=doi,
                    attribution="EuropePMC",
                    metadata={
                        "authors": authors,
                        "year": year,
                        "paper": {
                            "title": title,
                            "abstract": abstract or None,
                            "year": year,
                            "citation_count": None,
                            "doi_url": doi_url,
                        },
                    },
                )
            )
        return results

    @trace_span("arxiv_invoke", run_type="tool")
    async def invoke(self, *, query: str = "", **kwargs: Any) -> list[ToolResult]:
        query_val = _clean_query(query or str(kwargs.get("query", "")))
        if not query_val:
            return []

        timeout_s = self._effective_timeout(kwargs)
        last_exc: Exception | None = None
        any_fallback_ok = False

        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=True) as client:
            try:
                return await self._query_arxiv_primary(client, query_val, timeout_s)
            except (httpx.HTTPError, ToolError) as exc:
                last_exc = exc
                logger.warning("arXiv primary search failed (%s); falling back to scholarly index", exc)

            for label, fallback_fn in (
                ("OpenAlex", self._query_openalex_arxiv),
                ("Crossref", self._query_crossref),
                ("EuropePMC", self._query_europepmc),
            ):
                try:
                    fallback_results = await fallback_fn(client, query_val)
                    any_fallback_ok = True
                    if fallback_results:
                        return fallback_results
                except (httpx.HTTPError, ValueError) as exc:
                    last_exc = exc
                    logger.warning("arXiv fallback %s failed: %s", label, exc)

        if any_fallback_ok:
            return []
        raise ToolError(f"arXiv search failed: {last_exc}") from last_exc
