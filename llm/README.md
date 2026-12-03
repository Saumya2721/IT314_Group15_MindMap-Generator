# Mind Map Generator — LLM Worker

Decoupled asynchronous worker implementing **US-02** (seed normalization), **US-03** (generate mind map from seed), **US-04** (regenerate whole map), **US-06** (partial branch regeneration), and **US-07** (conversational chat assistant & action proposals) using **LangGraph**, **ARQ / Redis**, **Pinecone**, and a pluggable LLM/Decision Model architecture.

---

## Architecture Overview

The worker is completely decoupled from PostgreSQL and Supabase. The backend owns persistence, user authentication, and Supabase Row Level Security (RLS). The worker never touches PostgreSQL or user secrets directly.

```
[Frontend Client]
       │ Realtime polling on generation_jobs and chat messages
       ▼
[FastAPI Backend] ── owns Postgres, enforces JWT/RLS ─────────────────────────┐
       │ Enqueues GenerationRequest / ChatTurn to Redis                        │
       ▼                                                                       │
[ARQ Worker] (this codebase)                              [HTTP POST Callback] │
       │                                                  (Progress/Complete)  │
       ├─► 1. Pulls job from Redis Queue                                       │
       ├─► 2. Fetches file assets from signed Storage URLs                     │
       ├─► 3. Extracts text & token-budgets seed data (abstract-aware)         │
       ├─► 4. Embeds & upserts to Pinecone (per-map namespace)                 │
       ├─► 5. Executes LangGraph pipeline or Chat Turn state machine           │
       │      (Single-pass synthesis or two-pass branch expansion)             │
       └─► 6. Sends validated NodeDraft/EdgeDraft or Chat Answer ──────────────┘
```

---

## Sprint 3 Core Capabilities

### 1. LangSmith Observability & Quality Datasets (`S3-OBS`)
- End-to-end tracing across generation, branch regeneration, chat turns, and research agent executions with `@trace_span` / `@traceable`.
- Dual LangSmith project tracking (`mindweave-dev`, `mindweave-prod`).
- Continuous evaluation benchmarks evaluating schema validity, node count, depth, and latency across seed sets.

### 2. Automatic Context & Dynamic Token Budgeting (`S3-L7`, `context_budget.py`)
- Provider-aware `ContextBudgetManager` that computes dynamic token partitions for system instructions, seed summaries, long-term memories, RAG chunks, and conversation history.
- Automatically adjusts ceilings to match active model constraints (Groq 8k/6k input, Qwen OTPM clamp, Gemini Flash 32k/128k), eliminating HTTP 413 and 429 errors.
- Strict multi-stage priority pruning: prunes low-similarity RAG chunks first, then older chat turns, then dense external tool payloads.

### 3. Long-Term Agent Memory Node (`S3-L3`, `memory/`)
- Post-turn memory extraction proposing durable preferences, decisions, and domain facts to the backend via `POST /internal/memory/propose`.
- Normalized text deduplication and importance decay calculations.
- Top-$k$ memory prompt injection capped at $\le 10\%$ of context budget with graceful fallback if the backend is unavailable.

### 4. Bounded Research Agent Subgraph (`S3-A2`, `S3-A4`, `research/`)
- Multi-step research loop with query planner, parallel tool execution, canonical URL/DOI deduplication, and a 1-hour Redis cache.
- Hard time budget ($\le 10\text{s}$) and maximum 2 iteration rounds.
- Degraded-run status reporting when search tools are unreachable.

### 5. Extractor Registry & Multi-Modal Ingestion (`S3-R1`, `S3-L6`, `S3-T4`, `S3-T2`)
- MIME-type extractor registry (`ingestion/extractors/registry.py`) providing unified interfaces across formats.
- Cloud Vision Extractor: Google Gemini Flash vision model (`gemini-3.8-flash`) as primary image parser with automatic PyTesseract fallback.
- Document Parsers: Native DOCX (`python-docx`) and PPTX (`python-pptx`) extraction preserving headings and slide hierarchies.
- SSRF-Guarded Page Reader: Fetches and converts web pages to clean Markdown with private IP blocklists, $\le 3$ redirects, $\le 1\text{ MB}$ payload cap, $5\text{s}$ timeout, and recursive inline formatting collection (`_collect_inline`) preserving text and `.tail` segments across nested markup (`<strong>`, `<em>`, `<a>`, `<br>`).

### 6. New Research Tools (`S3-T1`, `S3-T3`)
- Wikipedia API Tool: Fetches article summaries and hierarchical section outlines for topic seeds.
- Semantic Scholar Tool: Fetches academic paper abstracts, citations, and publication metadata for research-purpose maps.

### 7. Dynamic Runtime Configuration & Tool Policies (`S3-L1`, `S3-L2`)
- `DynamicConfigManager` fetches runtime settings from backend `GET /internal/config` without database connections.
- Tool policy layer enforcing per-tool timeouts and Redis-backed quotas.

---

## Sprint 2 Core Capabilities

### 1. Partial Node & Branch Regeneration (`JobType.REGENERATE_NODE`)
Allows users to select an existing concept on the canvas and regenerate only that subtree. The pipeline retrieves neighborhood context, merges `preserved_descendant_ids` from `branch_context` into `allowed_node_ids` for multi-parent DAG preservation (`_run_regenerate_node`), and pulls branch-specific Pinecone embeddings to synthesize fresh subtopics while preserving external parent links.

### 2. Conversational Assistant & Action Proposals (`mindmap_llm.chat`)
- **Intent Classification**: Evaluates user chat queries to differentiate general inquiries/QA from graph modification instructions.
- **Topological QA (`chat/qa.py`)**: Answers questions with grounding citations and cited node IDs that highlight on the interactive canvas.
- **Action Proposals (`chat/agent.py`)**: Formulates structured delta proposals (`create_nodes`, `update_nodes`, `delete_nodes`, `create_edges`, `delete_edges`) returned to the frontend as actionable diff cards.

### 3. Dynamic Token Budgeting & LLM Hardening
- **Abstract-Aware Compaction (`format_seed_content`)**: Identifies titles, abstracts, and key section headings in long academic PDFs, compressing raw 12k+ token prompts into ~3.2k tokens to prevent HTTP 413 Payload Too Large errors.
- **Groq OTPM Clamping (`groq_provider.py`)**: Clamps requested output tokens to 900 for Qwen 27B on-demand models to respect Groq's 1,000 OTPM limit and prevent HTTP 429 Rate Limit Exceeded errors.
- **Edge Label Guarantee**: Automatically infers or defaults edge relationship labels to `"relates to"` if omitted, ensuring all edges render meaningful taxonomy badges.
- **Root Type & Graph Validation**: Prompts (`orchestration/prompts.py`) and two-pass merging (`merge_expanded_branches`) emit `"node_type": "root"` on the global root so UI and backend root protections align out of the box.
- **Terminal Delivery & Cancellation Safety**: `WorkerSettings.allow_abort_jobs = True` enables ARQ job aborts, `JobCallbackClient` locks `_terminal_sent` only after delivery succeeds, Redis replay queueing succeeds, or the backend returns HTTP `409` (so `tasks._send_terminal` still runs `fail()` fallback when both Redis replay and HTTP delivery fail), and `progress()` treats both HTTP `404` and `409` plus pre-flight `check_status()` as `JobTerminatedError`.
- **Configurable Two-Pass Generation**: Full two-pass generation pipeline (Outline Generation → Parallel Branch Expansion → Graph Synthesis via `merge_expanded_branches`) available via `ENABLE_TWO_PASS=True`.

---

## LangGraph Pipeline & Progress Milestones

The pipeline runs through `orchestration.graph.run_generation`, reporting real-time progress via callback to the backend at 5 key milestones:

```
[Ingest] (10%) ──► [Routing] (20%) ──► [Retrieve] (40%) ──► [Generate] (70%) ──► [Validate] (85%)
                                                                  ▲                    │
                                                                  │                    ▼
                                                            (retry loop) ◄── [Validation Error]
                                                                                       │
                                                                                       ▼
                                                                           [Finalize] (100%)
```

1. **Ingest (10%)**: Seed text & files are chunked and embedded into Pinecone (skipped on regeneration to preserve the original seed).
2. **Classify Routing (20%)**: Decision model determines detail level (`overview`, `balanced`, `detailed`) and tool usage (`web_search`, `arxiv_search`).
3. **Retrieve (40%)**: Performs hybrid dense + sparse vector search in Pinecone and reranks candidates.
4. **Generate (70%)**: LLM synthesizes structured JSON node/edge mind map hierarchy.
5. **Validate (85%)**: Validates schema rules (DR-01 through DR-04: single root, Kahn cycle rejection & full directed reachability from root, unique IDs). Retries up to `MAX_GENERATION_RETRIES` on schema errors.
6. **Finalize (100%)**: Prepares wire contract drafts (`NodeDraft`, `EdgeDraft`) and reports completion.

---

## Role of Decision Model (Jev / System One)

The decision model is used exclusively for fast classification and reranking, never for generating mind map content:

| Stage | Call Site | Operation |
|---|---|---|
| Seed Intake | `seed.normalizer::_classify_is_supported_upload` | Classify valid uploads |
| Routing | `orchestration.nodes::classify_routing_node` | Detail level inference |
| Tool Invocation | `orchestration.nodes::classify_routing_node` | Research tool routing |
| Context Retrieval | `rag.retrieval::rerank_context` | Candidate chunk reranking |

**Graceful Degradation (NFR-07)**: Every decision model call routes through `SafeDecisionModel`. If Jev / TypeSafe is disabled, unreachable, or times out, it automatically falls back to the primary LLM, and finally to deterministic heuristics.

---

## Repository Structure

```text
llm/
├── mindmap_llm/
│   ├── callback/          # Internal HTTP callback client (progress, complete, fail, abort on 404/409)
│   ├── chat/              # Conversational QA, intent classification, action proposals, memory
│   ├── contracts/         # Wire contract models (GenerationRequest, GenerationResult, NodeDraft, EdgeDraft)
│   ├── dynamic_config/    # Runtime pipeline configuration client fetched from /internal/config
│   ├── embeddings/        # Pluggable embedding providers (HuggingFace, Cloudflare, FastEmbed)
│   ├── ingestion/         # Multi-modal extractors (PDF, DOCX, PPTX, Vision, SSRF-guarded Web Reader)
│   ├── memory/            # Post-turn long-term memory extraction, decay/dedup scoring, & proposal client
│   ├── orchestration/     # LangGraph state machine, nodes, two-pass expansion, token budgeting, prompts
│   ├── providers/         # Primary LLM and decision model adapters (Groq, OpenAI, Jev, fallback chain)
│   ├── rag/               # Pinecone hybrid vector store (per-map namespace), chunking, retrieval
│   ├── research/          # Bounded research subgraph, Redis cache, query planner, dedup
│   ├── scripts/           # Index management (create_pinecone_index.py) and local tester (run_local.py)
│   ├── seed/              # Document normalizers (PDF, text, OCR image parsing)
│   ├── tools/             # Research tools (Tavily, Wikipedia, Semantic Scholar, arXiv, Page Reader)
│   ├── validation/        # Pydantic draft validation & Kahn cycle / reachability checks
│   └── worker/            # ARQ worker settings (`allow_abort_jobs=True`), file fetcher, task entrypoints
├── tests/                 # Pytest test suite with zero external dependencies (incl. `evaluation/`)
└── pyproject.toml         # uv dependencies & tool configuration
```

---

## Setup & Running

### 1. Prerequisites
- Python 3.12+ (managed via `uv`)
- Redis 6+ (for ARQ job queue)
- Pinecone account & API key
- LLM & Embedding API keys (e.g., Google Gemini, Groq, OpenRouter, Cloudflare Workers AI, or local FastEmbed/HuggingFace)

### 2. Environment Configuration
Copy `.env.example` to `.env` and fill in your keys:
```bash
cp .env.example .env
```

Key environment variables (see `.env.example` and [`llm/api.md`](./api.md)):
- `REDIS_URL`: Connection string for Redis (e.g. `redis://localhost:6379`)
- `PINECONE_API_KEY`: Pinecone API key
- `PINECONE_INDEX`: Pinecone index name (default: `mindmap-chunks`)
- `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` & `EMBEDDING_DIMENSION`: E.g. `cloudflare` + `@cf/baai/bge-small-en-v1.5` (384 dimension, recommended in `.env.example`) or `huggingface` (`all-MiniLM-L6-v2`, 384 dimension)
- `GOOGLE_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`: Configured LLM provider keys
- `INTERNAL_SERVICE_KEY` / `BACKEND_BASE_URL`: Backend callback and `/internal/config` / `/internal/memory` auth

### 3. Initialize Pinecone Index
Run once before first deployment to create the serverless Pinecone index with the matching vector dimension:
```bash
uv sync
uv run python mindmap_llm/scripts/create_pinecone_index.py
```

### 4. Run the ARQ Worker
Start the worker listening for generation, branch regeneration, chat turn, and vector cleanup tasks:
```bash
uv run arq mindmap_llm.worker.settings.WorkerSettings
```

### 5. Local Development Run (Without Redis)
To test mind map generation locally without needing an ARQ worker or backend server:
```bash
# Generate a new map
python mindmap_llm/scripts/run_local.py generate <map-uuid> --topic "Machine Learning" --ideas "Supervised, Unsupervised, RL"

# Full regeneration
python mindmap_llm/scripts/run_local.py regenerate <map-uuid> --instruction "Expand on reinforcement learning algorithms"
```

---

## Academic research (S3-T3)

The worker runs `scholar` for generation requests with `purpose: "research"`.
It stores the title, available abstract, publication year, citation count,
and DOI link alongside each resulting chunk. Set `TOOL_SCHOLAR_ENABLED=false`
to disable it. The existing tool policy supplies the timeout and per-user
quota. Set an optional `SCHOLAR_API_KEY` in the worker environment.

| Provider | Rate limits | Abstracts | API terms |
| --- | --- | --- | --- |
| Semantic Scholar | Introductory keys get 1 request per second. Keyless traffic shares a limit. | Plain text when available. | The standard terms limit use and require attribution for public displays. Expanded use requires a separate agreement. [API access](https://www.semanticscholar.org/product/api) · [API license](https://api.semanticscholar.org/license/) |
| OpenAlex | Search costs count toward a daily budget. Free keys allow up to 30 requests per second overall. | Inverted index when available. Text must be reconstructed in order. | The catalog is CC0. Individual works may have their own licenses. [Rate limits](https://help.openalex.org/api/authentication/) · [Catalog terms](https://openalex.org/transparency) · [Work licenses](https://help.openalex.org/data/licenses/) |

The worker uses Semantic Scholar's direct abstract field and the project's
existing client. Missing abstracts fall back to the paper title for retrieval.
Check the linked license before making API-derived content publicly available.

## Testing

Run the automated test suite:
```bash
uv run pytest tests -q
```

All unit and integration tests run entirely in-process with **zero external dependencies**:
- LLM responses are simulated via `FakeLLMProvider`
- Decision calls are simulated via `FakeDecisionModel`
- Embeddings are generated via `FakeEmbeddingProvider`
- Pinecone namespaces and vector queries are simulated in-memory via `FakeVectorStore`
- Backend HTTP callbacks are captured and asserted via `FakeCallbackClient` and httpx mock transports

---

## Requirements Traceability

| Requirement | Implementation Component |
|---|---|
| **FR-04/05/06** (Seed capture, combining inputs) | `seed/normalizer.py`, `worker/files.py` |
| **FR-07/08/10** (Generate, tool augmentation, structured output) | `orchestration/`, `rag/`, `tools/` |
| **FR-09** (Regenerate entire map) | `orchestration/nodes.py::reconstruct_seed_from_namespace` |
| **FR-28/29** (Configurable providers & tools) | `providers/registry.py`, `embeddings/registry.py`, `tools/registry.py` |
| **DR-01..04** (Single root, graph connectivity, unique IDs) | `validation/schema.py` |
| **DR-05** (Preserve source meaning) | `orchestration/prompts.py` prompt constraints |
| **DR-07** (Multiple abstraction levels) | `detail_level` parameter & inference |
| **NFR-01/02** (Latency budgets) | `config.py::GenerationConfig` |
| **NFR-07** (Graceful error handling) | `providers/decision_fallback.py`, `worker/tasks.py` |
