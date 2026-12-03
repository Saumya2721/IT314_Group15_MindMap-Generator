"""
Central configuration, read entirely from environment variables.

CHANGED in the worker/Pinecone restructure: DatabaseConfig is gone — this
process makes no Postgres connections at all. In its place: PineconeConfig
(vector storage) and ArqConfig (the queue this worker listens on).
Callback auth is NOT global config — it travels per-job inside each
GenerationRequest (callback_base_url/callback_token), minted by the
backend, so a compromised worker process can't use a static secret to
call back about jobs it was never given.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

# Load .env file from llm directory, project root, or backend directory
_llm_dir = Path(__file__).resolve().parent
_project_dir = _llm_dir.parent
for _env_path in (_llm_dir / ".env", _project_dir / ".env", _project_dir / "backend" / ".env"):
    if _env_path.exists():
        load_dotenv(_env_path)
load_dotenv(find_dotenv())


def _get_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _get_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    return int(val) if val is not None else default


def _get_float(name: str, default: float) -> float:
    val = os.environ.get(name)
    return float(val) if val is not None else default


def _get_research_engine() -> str:
    val = os.environ.get("RESEARCH_ENGINE", "subgraph").strip().lower()
    if val not in {"subgraph", "inline"}:
        return "subgraph"
    return val


@dataclass(frozen=True)
class ArqConfig:
    redis_url: str = field(default_factory=lambda: os.environ.get("REDIS_URL", "redis://localhost:6379"))
    max_jobs: int = field(default_factory=lambda: _get_int("ARQ_MAX_JOBS", 4))
    # Must exceed the slowest realistic generation (detailed mode budget
    # is 180s) with real headroom for retries inside the graph.
    job_timeout_s: int = field(default_factory=lambda: _get_int("ARQ_JOB_TIMEOUT_S", 300))
    # Connection timeout in seconds (must accommodate cloud / TLS latency like Upstash)
    conn_timeout: int = field(default_factory=lambda: _get_int("ARQ_REDIS_CONN_TIMEOUT", 15))
    conn_retries: int = field(default_factory=lambda: _get_int("ARQ_REDIS_CONN_RETRIES", 10))


@dataclass(frozen=True)
class LLMConfig:
    """
    Generic primary-LLM config. LLM_PROVIDER selects which concrete
    providers.base.LLMProvider implementation is instantiated by
    providers.registry.get_llm_provider(). Add new providers by
    registering them there — nothing else needs to change.
    """

    provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "groq"))
    model: str = field(default_factory=lambda: os.environ.get("LLM_MODEL", "llama-3.3-70b-versatile"))
    api_key: str = field(default_factory=lambda: os.environ.get("LLM_API_KEY", ""))
    api_base: str | None = field(default_factory=lambda: os.environ.get("LLM_API_BASE") or None)
    max_output_tokens: int = field(default_factory=lambda: _get_int("LLM_MAX_OUTPUT_TOKENS", 8000))
    request_timeout_s: float = field(default_factory=lambda: _get_float("LLM_TIMEOUT_S", 90.0))


@dataclass(frozen=True)
class DecisionModelConfig:
    """
    Config for the "System One" fast-decision model (e.g. Jev / TypeSafe).
    Used only for classify / route / score / branch calls — never for
    generating map content. If not configured (or a call fails), every
    call site falls back to a cheap heuristic or the primary LLM so the
    pipeline still works without it (NFR-07: graceful degradation).
    """

    enabled: bool = field(default_factory=lambda: _get_bool("DECISION_MODEL_ENABLED", False))
    provider: str = field(default_factory=lambda: os.environ.get("DECISION_MODEL_PROVIDER", "jev"))
    api_key: str = field(
        default_factory=lambda: (
            os.environ.get("TYPESAFE_API_KEY")
            or os.environ.get("DECISION_MODEL_API_KEY")
            or os.environ.get("OPENROUTER_API_KEY")
            or ""
        )
    )
    api_base: str = field(
        default_factory=lambda: (
            os.environ.get("TYPESAFE_API_BASE")
            or os.environ.get("DECISION_MODEL_API_BASE")
            or "https://openrouter.ai/api/alpha/decisions"
        )
    )
    model: str = field(
        default_factory=lambda: (
            os.environ.get("DECISION_MODEL_MODEL") or os.environ.get("JEV_MODEL") or "typesafe/jev-1.14"
        )
    )
    request_timeout_s: float = field(default_factory=lambda: _get_float("DECISION_MODEL_TIMEOUT_S", 3.0))


@dataclass(frozen=True)
class EmbeddingConfig:
    """
    Generic embedding config. `dimension` must match BOTH the model's
    real output size and the Pinecone index's configured dimension
    (see scripts/create_pinecone_index.py) — there is no more
    auto-projection safety net (see embeddings/huggingface_provider.py).
    """

    provider: str = field(default_factory=lambda: os.environ.get("EMBEDDING_PROVIDER", "huggingface"))
    model: str = field(
        default_factory=lambda: os.environ.get("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
    )
    api_key: str = field(default_factory=lambda: os.environ.get("EMBEDDING_API_KEY", ""))
    api_base: str = field(
        default_factory=lambda: os.environ.get(
            "EMBEDDING_API_BASE", "https://router.huggingface.co/hf-inference/models"
        )
    )
    account_id: str = field(
        default_factory=lambda: os.environ.get("CLOUDFLARE_ACCOUNT_ID", os.environ.get("EMBEDDING_ACCOUNT_ID", ""))
    )
    dimension: int = field(default_factory=lambda: _get_int("EMBEDDING_DIMENSION", 384))
    batch_size: int = field(default_factory=lambda: _get_int("EMBEDDING_BATCH_SIZE", 32))


@dataclass(frozen=True)
class PineconeConfig:
    api_key: str = field(default_factory=lambda: os.environ.get("PINECONE_API_KEY", ""))
    index_name: str = field(default_factory=lambda: os.environ.get("PINECONE_INDEX", "mindmap-chunks"))
    # Convex-combination weight for hybrid dense+sparse queries
    # (1.0 = dense-only, 0.0 = sparse-only).
    dense_weight: float = field(default_factory=lambda: _get_float("PINECONE_DENSE_WEIGHT", 0.5))


@dataclass(frozen=True)
class ToolConfig:
    web_search_provider: str = field(default_factory=lambda: os.environ.get("SEARCH_PROVIDER", "tavily"))
    web_search_api_key: str = field(default_factory=lambda: os.environ.get("SEARCH_API_KEY", ""))
    arxiv_api_base: str = field(
        default_factory=lambda: os.environ.get("ARXIV_API_BASE", "https://export.arxiv.org/api/query")
    )
    openalex_api_base: str = field(
        default_factory=lambda: os.environ.get("OPENALEX_API_BASE", "https://api.openalex.org/works")
    )
    openalex_api_key: str = field(default_factory=lambda: os.environ.get("OPENALEX_API_KEY", "").strip())
    tool_timeout_s: float = field(default_factory=lambda: _get_float("TOOL_TIMEOUT_S", 15.0))
    # S3-L1: Per-tool timeouts
    web_search_timeout_s: float = field(default_factory=lambda: _get_float("TOOL_WEB_SEARCH_TIMEOUT_S", 15.0))
    arxiv_search_timeout_s: float = field(default_factory=lambda: _get_float("TOOL_ARXIV_TIMEOUT_S", 20.0))
    web_reader_timeout_s: float = field(default_factory=lambda: _get_float("TOOL_WEB_READER_TIMEOUT_S", 10.0))
    # S3-T1 / fixes #184: Wikipedia research tool (CC BY-SA attribution, section hierarchy)
    wikipedia_api_base: str = field(
        default_factory=lambda: os.environ.get("WIKIPEDIA_API_BASE", "https://en.wikipedia.org/api/rest_v1")
    )
    wikipedia_timeout_s: float = field(default_factory=lambda: _get_float("TOOL_WIKIPEDIA_TIMEOUT_S", 10.0))
    wikipedia_max_sections: int = field(default_factory=lambda: _get_int("TOOL_WIKIPEDIA_MAX_SECTIONS", 30))
    wikipedia_enabled: bool = field(default_factory=lambda: _get_bool("TOOL_WIKIPEDIA_ENABLED", True))
    scholar_timeout_s: float = field(default_factory=lambda: _get_float("TOOL_SCHOLAR_TIMEOUT_S", 15.0))
    # S3-L1: Enable/disable flags loaded from config
    web_search_enabled: bool = field(default_factory=lambda: _get_bool("TOOL_WEB_SEARCH_ENABLED", True))
    arxiv_search_enabled: bool = field(default_factory=lambda: _get_bool("TOOL_ARXIV_SEARCH_ENABLED", True))
    web_reader_enabled: bool = field(default_factory=lambda: _get_bool("TOOL_WEB_READER_ENABLED", True))
    scholar_enabled: bool = field(default_factory=lambda: _get_bool("TOOL_SCHOLAR_ENABLED", True))
    scholar_api_base: str = field(
        default_factory=lambda: os.environ.get(
            "SCHOLAR_API_BASE", "https://api.semanticscholar.org/graph/v1/paper/search"
        )
    )
    scholar_api_key: str = field(default_factory=lambda: os.environ.get("SCHOLAR_API_KEY", ""))
    # S3-L1: Per-user quota configuration (enforced via Redis limiter)
    user_quota_calls: int = field(default_factory=lambda: _get_int("TOOL_USER_QUOTA_CALLS", 30))
    user_quota_window_s: int = field(default_factory=lambda: _get_int("TOOL_USER_QUOTA_WINDOW_S", 60))
    # S3-L1 & S3-A2: Overall research time budget and subgraph settings
    research_time_budget_s: float = field(default_factory=lambda: _get_float("RESEARCH_TIME_BUDGET_S", 10.0))
    research_engine: str = field(default_factory=lambda: _get_research_engine())
    research_subgraph_timeout_s: float = field(default_factory=lambda: _get_float("RESEARCH_SUBGRAPH_TIMEOUT_S", 10.0))
    research_max_rounds: int = field(default_factory=lambda: _get_int("RESEARCH_MAX_ROUNDS", 2))
    research_cache_ttl_s: int = field(default_factory=lambda: _get_int("RESEARCH_CACHE_TTL_S", 3600))


@dataclass(frozen=True)
class GenerationConfig:
    max_generation_retries: int = field(default_factory=lambda: _get_int("MAX_GENERATION_RETRIES", 2))
    default_detail_level: str = field(
        default_factory=lambda: os.environ.get(
            "DEFAULT_DETAIL_LEVEL",
            "",  # empty => Jev/heuristic infers it
        )
    )
    rag_top_k: int = field(default_factory=lambda: _get_int("RAG_TOP_K", 12))
    rag_rerank_top_k: int = field(default_factory=lambda: _get_int("RAG_RERANK_TOP_K", 6))
    overview_latency_budget_s: float = field(default_factory=lambda: _get_float("OVERVIEW_LATENCY_BUDGET_S", 30.0))
    detailed_latency_budget_s: float = field(default_factory=lambda: _get_float("DETAILED_LATENCY_BUDGET_S", 180.0))
    enable_dynamic_prompts: bool = field(default_factory=lambda: _get_bool("ENABLE_DYNAMIC_PROMPTS", True))
    thin_seed_word_threshold: int = field(default_factory=lambda: _get_int("THIN_SEED_WORD_THRESHOLD", 250))
    research_queries_per_tool: int = field(default_factory=lambda: _get_int("RESEARCH_QUERIES_PER_TOOL", 3))
    max_search_queries_per_tool: int = field(default_factory=lambda: _get_int("MAX_SEARCH_QUERIES_PER_TOOL", 3))
    seed_dedup_overlap_threshold: float = field(default_factory=lambda: _get_float("SEED_DEDUP_OVERLAP_THRESHOLD", 0.7))
    enable_two_pass: bool = field(default_factory=lambda: _get_bool("ENABLE_TWO_PASS", False))
    branch_expansion_concurrency: int = field(default_factory=lambda: _get_int("BRANCH_EXPANSION_CONCURRENCY", 3))
    min_outline_branches: int = field(default_factory=lambda: _get_int("MIN_OUTLINE_BRANCHES", 4))
    max_outline_branches: int = field(default_factory=lambda: _get_int("MAX_OUTLINE_BRANCHES", 8))


@dataclass(frozen=True)
class LangSmithConfig:
    """
    LangSmith tracing configuration.

    Supports both current LANGSMITH_* variables and legacy LANGCHAIN_* aliases.
    When tracing_enabled is False, instrumentation is a complete no-op.
    """

    tracing_enabled: bool = field(
        default_factory=lambda: _get_bool("LANGSMITH_TRACING", False) or _get_bool("LANGCHAIN_TRACING_V2", False)
    )
    api_key: str = field(
        default_factory=lambda: os.environ.get("LANGSMITH_API_KEY") or os.environ.get("LANGCHAIN_API_KEY", "")
    )
    endpoint: str = field(
        default_factory=lambda: (
            os.environ.get("LANGSMITH_ENDPOINT")
            or os.environ.get("LANGCHAIN_ENDPOINT")
            or "https://api.smith.langchain.com"
        )
    )
    project: str = field(
        default_factory=lambda: (
            os.environ.get("LANGSMITH_AGENT_ID")
            or os.environ.get("LANGSMITH_PROJECT")
            or os.environ.get("LANGCHAIN_PROJECT")
            or "mindweave-dev"
        )
    )
    agent_id: str = field(default_factory=lambda: os.environ.get("LANGSMITH_AGENT_ID", "").strip())
    environment: str = field(
        default_factory=lambda: (
            os.environ.get("LANGSMITH_AGENT_ENVIRONMENT") or os.environ.get("LANGSMITH_ENVIRONMENT") or "local"
        )
    )


@dataclass(frozen=True)
class VisionConfig:
    """Multimodal vision model configuration for image ingestion."""

    extractor: str = field(default_factory=lambda: os.environ.get("IMAGE_EXTRACTOR", "gemini").lower())
    gemini_api_key: str = field(
        default_factory=lambda: os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
    )
    gemini_model: str = field(default_factory=lambda: os.environ.get("GEMINI_VISION_MODEL", "gemini-3.8-flash"))
    openrouter_api_key: str = field(default_factory=lambda: os.environ.get("OPENROUTER_API_KEY", ""))
    openrouter_model: str = field(
        default_factory=lambda: os.environ.get("OPENROUTER_VISION_MODEL", "google/gemini-2.0-flash-001")
    )
    openrouter_api_base: str = field(
        default_factory=lambda: os.environ.get("OPENROUTER_API_BASE", "https://openrouter.ai/api/v1")
    )
    timeout_s: float = field(default_factory=lambda: _get_float("VISION_TIMEOUT_S", 20.0))


@dataclass(frozen=True)
class Settings:
    arq: ArqConfig = field(default_factory=ArqConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    decision_model: DecisionModelConfig = field(default_factory=DecisionModelConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    pinecone: PineconeConfig = field(default_factory=PineconeConfig)
    tools: ToolConfig = field(default_factory=ToolConfig)
    generation: GenerationConfig = field(default_factory=GenerationConfig)
    langsmith: LangSmithConfig = field(default_factory=LangSmithConfig)
    vision: VisionConfig = field(default_factory=VisionConfig)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide singleton. Re-read by clearing the cache in tests if needed."""
    return Settings()
