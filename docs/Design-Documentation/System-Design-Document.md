# MindWeave — Comprehensive System Design Document (SDD)

**Project:** IT314 Group 15 Mind Map Generator (**MindWeave**)  
**Scope:** Integrated Architecture & Design across Sprint 1, Sprint 2, Sprint 3, and Post-Sprint 3 Audit Hardening  
**Related Documents:**
- Sprint Documentation: [Sprint 1 Overview](../Sprint-Details/Sprint-1/Sprint-1-Overview.md) | [Sprint 2 Overview](../Sprint-Details/Sprint-2/Sprint-2-Overview.md) | [Sprint 3 Overview](../Sprint-Details/Sprint-3/Sprint-3-Overview.md)
- Standalone Diagram Specifications: [System Architecture](./Diagrams/System-Architecture.md) | [Use Case Diagram](./Diagrams/Use-Case-Diagram.md) | [Overall Class Diagram](./Diagrams/Overall-Class-Diagram.md) | [Component Diagram](./Diagrams/Component-Diagram.md) | [Deployment Diagram](./Diagrams/Deployment-Diagram.md) | [Activity Diagrams](./Diagrams/Activity-Diagrams.md) | [State Diagrams](./Diagrams/State-Diagrams.md) | [Database ER Diagram](./Diagrams/Database-ER-Diagram.md)

---

## 1. Introduction

### 1.1 Purpose
This System Design Document (SDD) defines the software architecture, module decomposition, API contracts, database schema, asynchronous AI/RAG pipeline, security controls, and deployment topology of **MindWeave**, an AI-powered collaborative mind mapping platform developed for **IT314 (Software Engineering) Group 15**. Every interface, class, schema, and execution sequence documented herein is verified directly against the repository implementation.

### 1.2 Scope
MindWeave enables authenticated users to create structured, editable, hierarchical mind maps from multimodal seed inputs (free-form topics, ideas, URLs, PDF, DOCX, PPTX, TXT/MD files, and images/OCR/VLM), enrich knowledge graphs through autonomous academic and web research, edit graphs interactively on a zoomable infinite canvas, collaborate with a context-aware AI assistant capable of generating single-use confirmed `ActionProposal` graph edits, manage immutable version snapshots, retain personalized long-term preferences across sessions, export maps in JSON/SVG/PNG/PDF formats, and administer users and runtime LLM configurations through an administrative control plane.

### 1.3 Evolution Across Sprints
1. **Sprint 1 (`a83a8c0`)**: Delivered core authentication (Email/Password + Google OAuth2 PKCE), project dashboard, multimodal seed ingestion (PDF/image/text), initial LangGraph + Pinecone RAG generation worker, synchronous/asynchronous fallback paths, and read/basic-drag React Flow canvas. See [Sprint 1 Overview](../Sprint-Details/Sprint-1/Sprint-1-Overview.md).
2. **Sprint 2 (`51434ce`)**: Added full interactive node/edge CRUD with Optimistic Concurrency Control (OCC), client undo/redo and viewport persistence, search & filter, node comments with branch regeneration and topological sub-tree layout placement, immutable version snapshots, multi-format export (`JSON`/`SVG`/`PNG`/`PDF`), conversational AI chat with rolling summarization, and confirmation-gated `ActionProposal` execution. See [Sprint 2 Overview](../Sprint-Details/Sprint-2/Sprint-2-Overview.md).
3. **Sprint 3 (`aac841c` + Audit Hardening)**: Delivered Admin RBAC console and 3-phase cascade user deletion, hot-reloaded `DynamicConfigManager` and prompt versioning (`AdminPipelineConfigPage`), long-term agent memory with Jaccard deduplication and GDPR export (`MemoryPage`), multi-round autonomous Research Subgraph (`ArXiv`, `Semantic Scholar`, `Tavily`, `Wikipedia`, SSRF-hardened `WebPageReaderTool`), model-aware `ContextBudgetManager`, DOCX/PPTX extractors with zip-bomb protection, two-pass outline+parallel branch expansion, Redis sliding-window rate limiting with in-memory fallback, and server-side job cancellation (`cancel_job`) + callback safety hardening. Descoped multi-user collaboration (`FR-20`–`FR-25` / `S3-A1` / SSE `S3-BE6`/`FE6`) in favor of strict single-owner security (`assert_map_owner`). See [Sprint 3 Overview](../Sprint-Details/Sprint-3/Sprint-3-Overview.md).

---

## 2. System Overview

MindWeave separates interactive user-facing state management from compute-intensive AI extraction, research, retrieval, and graph synthesis through a **decoupled three-tier runtime**:

1. **Client Tier (`frontend/`)**: A React 18 Single Page Application (`Vite` + `@xyflow/react` v12) served behind an `Nginx` reverse proxy (`frontend/nginx.conf`), authenticating via `HttpOnly` JWT cookies or Bearer tokens and polling asynchronous job progress.
2. **Backend API & Orchestration Tier (`backend/`)**: A stateless `FastAPI` service (`uvicorn`) managing authentication (`Supabase` GoTrue + local JWT/JWKS cache), PostgreSQL persistence (`asyncpg` connection pool), optimistic concurrency (`version` / `ETag` + `FOR UPDATE`), Supabase Storage signed URLs, SVG/converter export, Redis rate limiting, and ARQ job dispatch + HMAC callback ingestion.
3. **Worker & AI Pipeline Tier (`llm/mindmap_llm/`)**: An isolated `ARQ` Redis worker (`WorkerSettings`) executing multimodal extraction, hybrid dense+BM25 Pinecone RAG, bounded external research, two-pass/single-pass LangGraph generation, structural DAG/tree validation, conversational AI intent classification & Q&A, long-term memory extraction, and vector namespace cleanup — **without direct database credentials**, communicating exclusively over authenticated HTTP internal endpoints.

---

## 3. Design Goals & Constraints

### 3.1 Architectural Design Goals
- **Package & Credential Decoupling**: `backend` and `llm` share zero runtime Python package imports and run in separate containers. The `worker` container omits `DATABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`, reading uploaded seeds via time-limited signed URLs and committing results strictly via HMAC-authenticated `/internal/*` callbacks.
- **Transactional Integrity & Concurrency Safety**: Concurrent canvas mutations, node regenerations, snapshot restores, and AI `ActionProposal` confirmations enforce `lock_map_for_mutation` (`SELECT id FROM public.mind_maps ... FOR UPDATE`) and map-level `version` OCC checks, preventing lost updates and race-induced cycle corruption.
- **Bounded Cost & Latency**: Research tools execute inside `PolicyEnforcedTool` enforcing per-tool quotas (`ToolQuotaLimiter` backed by Redis) and wall-clock ceilings (`ResearchTimeBudget`); prompts stay within model limits via `ContextBudgetManager`.
- **Single-Owner Security Model**: After Sprint 3 descoped multi-user collaboration, every map, node, edge, comment, snapshot, chat thread, and memory endpoint enforces owner equality (`assert_map_owner` / `memory_owner`) or admin role (`require_admin_role`).

### 3.2 Operational & Academic Constraints
- **Polling Instead of SSE**: Real-time job updates (`S3-BE6`/`FE6`) use bounded HTTP polling (`GET /api/maps/{id}/jobs/{job_id}` / `/jobs/latest`) rather than Server-Sent Events (`descoped` per [sprint_Grouping.md](../requirements/sprint_Grouping.md)).
- **Nginx & Proxy Caps**: Uploads are capped at `160m` in `frontend/nginx.conf` with `proxy_read_timeout 310s`, while Nginx rejects external requests targeting `/internal/*` or `/api/internal/*` with `HTTP 404`.
- **Degraded Execution Resilience**: `RedisRateLimiter` falls back to thread-safe per-process in-memory sliding windows (`check_in_memory`, NFR-07) if Redis is unreachable; `DynamicConfigManager` keeps `_last_known_valid_config` if `/internal/config` polling fails.

---

## 4. Technology Stack

All versions and dependencies below are verified from `frontend/package.json`, `backend/pyproject.toml`, `llm/pyproject.toml`, `compose.yaml`, and Dockerfiles:

| Layer | Technology / Library | Purpose in MindWeave |
| :--- | :--- | :--- |
| **Frontend Core** | React `^18.3.1`, Vite `^6.2.0`, React Router `^6.30.0` | SPA shell, protected & admin route guards (`ProtectedRoute`, `AdminRoute`) |
| **Canvas & Export UI** | `@xyflow/react` `^12.4.4`, `html2canvas` `^1.4.1`, `jspdf` `^4.2.1`, `katex` `^0.19.1` | Interactive node/edge canvas, client PNG/PDF export, KaTeX math rendering |
| **Frontend Quality** | `vitest` `^4.1.12`, `@testing-library/react` `^16.3.3`, `eslint` `^10.14.0`, `prettier` `^3.9.10` | Component/hook unit tests, linting, and code style enforcement |
| **Backend Web Framework** | Python `>=3.12`, `FastAPI >=0.115`, `uvicorn[standard] >=0.30`, `pydantic-settings >=2.4` | Async REST API, dependency injection, lifespan pool initialization, OpenAPI 3.1 |
| **Backend Data & Auth** | `asyncpg >=0.29.0`, `supabase >=2.9`, `httpx >=0.27`, `arq >=0.26.0`, `redis >=5.0.0` | PostgreSQL pool & transactions, Supabase GoTrue/Storage integration, ARQ dispatch |
| **LLM Orchestration & RAG** | `langgraph >=0.2.0`, `langsmith >=0.14.0`, `pinecone >=5.0.0`, `pinecone-text >=0.9.0`, `fastembed >=0.3.0` | Graph generation & branch expansion state machines, hybrid dense+BM25 RAG, tracing |
| **LLM & VLM Providers** | `groq >=0.9.0`, `google-genai >=0.1.1`, `OpenAIProvider` (OpenRouter/OpenAI-compatible `httpx`) | Structured JSON generation, chat Q&A/proposals, VLM OCR fallback, JevAI decision scoring |
| **Document Extractors** | `pypdf >=4.0.0`, `python-docx >=1.1.2`, `python-pptx >=1.0.2`, `pytesseract >=0.3.10`, `pillow >=10.0.0`, `lxml >=5.0.0` | PDF outlines, OOXML extraction with zip-bomb checks, Tesseract OCR |
| **Infrastructure** | `redis:7-alpine` (AOF), `nginx:alpine`, Supabase PostgreSQL/Auth/Storage, Docker Compose | Containerized isolation, reverse proxy, persistent relational DB and object storage |

---

## 5. Overall System Architecture

MindWeave implements an **asynchronous webhook-driven pipeline** for long-running AI workloads paired with **low-latency synchronous transactional endpoints** for direct user interactions.

```mermaid
flowchart TB
    Browser["Browser (React 18 SPA + @xyflow/react)"] -->|"HTTPS :5173"| Nginx["Nginx Reverse Proxy\nBlocks /internal/* & /api/internal/* (404)"]
    Nginx -->|"/api/*, /auth/*, /me"| Backend["FastAPI Backend (:8000)"]
    Backend <-->|"SQL Pool + Locks"| Postgres["Supabase PostgreSQL (17 Tables + 6 Views)"]
    Backend <-->|"Auth & Storage Signed URLs"| Supabase["Supabase Auth (PKCE) & Storage"]
    Backend <-->|"ARQ Enqueue & Lua Rate Limit"| Redis["Redis 7 Alpine (AOF, :6379)"]
    Redis <-->|"ARQ Dequeue & Tool Cache"| Worker["ARQ LLM Worker (172.29.171.2)"]
    Worker -->|"Signed URL Fetch"| Supabase
    Worker -->|"HMAC / Internal-Key HTTP Callbacks"| Backend
    Worker <-->|"Hybrid Dense + BM25 Search"| Pinecone["Pinecone Vector Store"]
    Worker -->|"Structured JSON / Chat / VLM"| LLMs["Groq / OpenRouter / Gemini / JevAI"]
    Worker -->|"SSRF-Guarded Search & Scrape"| Web["ArXiv / Scholar / Tavily / Wikipedia / Web"]
```

- Detailed layered breakdown & trust boundary table: [System Architecture Diagram](./Diagrams/System-Architecture.md)
- Container & network topology: [Deployment Diagram](./Diagrams/Deployment-Diagram.md)

---

## 6. Architectural Component Design

Each tier is partitioned into cohesive domain modules communicating over typed Pydantic schemas (`contracts/models.py`) or SQL repository helpers (`db/repository.py`). For the complete visual dependency graph, see [Component Diagram](./Diagrams/Component-Diagram.md).

| Subsystem | Module Path | Key Responsibilities |
| :--- | :--- | :--- |
| **Auth & Security** | `backend/app/routes/auth.py`, `backend/app/auth/`, `backend/app/core/supabase.py` | Cookie (`HttpOnly`) & Bearer JWT auth, HS256/RS256/ES256 JWKS verification cache (30s TTL), Google OAuth2 S256 PKCE, `require_active_profile`, `require_admin_role`. |
| **Maps & Graph Mutations** | `backend/app/maps/routes.py`, `graph_validator.py`, `schemas.py` | Map CRUD/search, node/edge CRUD & batch sync, DAG cycle checks, single-root checks, job cancel (`cancel_job`), map deletion cleanup. |
| **Backend Orchestration & Layout** | `backend/app/services/mindmap_service.py`, `generator.py`, `queue.py`, `rate_limiter.py` | Job creation + 256-bit HMAC callback token hashing, TB tree coordinate layout (`compute_layout`, `compute_branch_layout`), ARQ enqueueing, Redis sliding-window rate limiter. |
| **Uploads & Export** | `backend/app/uploads/service.py`, `backend/app/services/export_service.py` | Magic-byte MIME sniffing, filename sanitization, signed URL issuance, Storage cleanup, full-graph SVG builder, external raster converter adapter. |
| **Snapshots & Versioning** | `backend/app/snapshots/` | Immutable snapshot storage (`nodes_snapshot`, `edges_snapshot`), pre-mutation auto-backups, full atomic graph restore. |
| **Chat & Rolling Memory** | `backend/app/chat/`, `backend/app/memory/` | Chat history pagination, `MemoryContextAssembler`, `TokenBudgetManager`, `RollingSummarizer`, CAS `ActionProposal` confirmation (`is_confirmed`). |
| **Long-Term Memory & Admin** | `backend/app/memories/`, `backend/app/routes/admin.py`, `services/pipeline_config.py` | `pg_advisory_xact_lock` + 0.80 Jaccard deduplication (`500` limit), GDPR export, admin KPI views, 3-phase cascade delete, audit logging, hot config CRUD. |
| **Worker Ingestion & Config** | `llm/mindmap_llm/worker/`, `dynamic_config/`, `ingestion/` | ARQ tasks (`WorkerSettings`), 60s background config poller (`DynamicConfigManager`), PDF/DOCX/PPTX/Image/Text extractors with zip-bomb guard. |
| **RAG, Research & Orch** | `llm/mindmap_llm/rag/`, `research/`, `tools/`, `orchestration/`, `validation/`, `chat/`, `memory/` | `StructureAwareChunker`, `PineconeVectorStore`, `PolicyEnforcedTool` + 5 research tools, `ContextBudgetManager`, LangGraph generation & branch expansion, `DraftMindMap` validation, chat agent, LTM extraction. |

---

## 7. Frontend Design

The React 18 frontend (`frontend/src/`) uses a clean separation between routing/contexts, page containers, domain services, and canvas state hooks:

### 7.1 Routing & Role Guards (`frontend/src/App.jsx`)
- **Public Routes**: `/login` (`PublicAuthRoute`), `/reset-password`, `/auth/callback` (PKCE code exchange handler).
- **Authenticated User Routes (`ProtectedRoute`)**: `/dashboard` (`DashboardPage`), `/create` (`CreateMapPage`), `/generating` (`GeneratingPage`), `/editor/:id` (`EditorPage`), `/memory` (`MemoryPage`).
- **Administrator Routes (`AdminRoute`, requires `user.role === 'admin'`)**: `/admin` (`AdminPage` wrapped in `AdminErrorBoundary`), `/admin/config` (`AdminPipelineConfigPage`).

### 7.2 Editor State & Hooks (`frontend/src/components/canvas/`, `frontend/src/pages/EditorWorkspace.jsx`)
- **Graph Rendering**: `@xyflow/react` custom nodes (`RootNode.jsx`, `BranchNode.jsx`, `ConceptNode.jsx`, `MindMapNode.jsx`) plus synchronized tree `OutlineView.jsx`, `NodeInspector.jsx`, and `EdgeInspector.jsx`.
- **Modular Hooks**:
  - `useCanvasState.js`: Local client undo/redo history stacks, node/edge edits, connection cycle guard (`utils/connectionGuards.js`), and OCC retry triggers.
  - `useCanvasViewport.js`: Viewport pan/zoom persistence synced back to `mind_maps` (`view_x`, `view_y`, `view_zoom`).
  - `useSaveStatus.js`: Debounced dirty-state batch sync (`SaveStatusBadge.jsx`) communicating via `services/mindMapService.js`.
  - `useCommentsChat.js`: Node comment CRUD/resolution, branch regeneration requests, chat polling, and `ActionProposal` Confirm/Reject UI actions in `ChatPanel.jsx`.
  - `useExportHistory.js`: Coordinates `VersionHistoryPanel.jsx` and `ExportModal.jsx` (client-side `html2canvas` + `jsPDF` plus server SVG/JSON/PNG/PDF).
- **Transparency & Controls**: `MapSourcesSidebar.jsx` displays RAG/research provenance; `ResearchDegradedBanner.jsx` surfaces non-fatal tool timeouts/degradation returned in `tool_calls`.

---

## 8. Backend Design

### 8.1 Authentication & Authorization (`backend/app/core/supabase.py`, `backend/app/auth/`)
1. **Local JWT Verification + Cache**: `_try_local_jwt_verify` validates HMAC HS256 (`SUPABASE_JWT_SECRET`) or asymmetric RS256/ES256 JWKS keys with strict `exp`, `sub`, `aud == 'authenticated'`, `iss`, and `role == 'authenticated'` enforcement, falling back to GoTrue verification if needed. Validated tokens and profile records are cached in-process (`_TOKEN_CACHE`, `_PROFILE_CACHE`, max 2048 entries, 30s TTL) and explicitly invalidated on logout, password reset, suspension, or deletion.
2. **Active Profile & RBAC**: `get_current_user` invokes `require_active_profile` to return `HTTP 403` when `profiles.suspended_at IS NOT NULL`. `require_admin_role` verifies `profiles.role == 'admin'`.
3. **OAuth PKCE & Open-Redirect Protection**: `GET /api/auth/google` generates a CSPRNG S256 PKCE verifier/challenge (`_generate_pkce_pair`), stores `oauth_code_verifier` in an `HttpOnly` `SameSite=lax` cookie, and `GET /api/auth/callback` checks redirect targets against an explicit `allowed_hosts` set before redirecting (`307`).

### 8.2 Transactional Lock Hierarchy & Layout Engine
1. **Row-Level Lock Hierarchy**: All graph writers (`batch_update_graph`, `create/update/delete_node_route`, `create/update/delete_edge_route`, `restore_snapshot`, `confirm_action`, `report_complete`) acquire `lock_map_for_mutation(conn, map_id)` (`SELECT id FROM public.mind_maps WHERE id = $1 FOR UPDATE`) inside an `asyncpg` transaction (`transaction(pool)`), verify `expected_version == mind_maps.version` (raising `OptimisticConcurrencyError` -> `HTTP 409`), validate DAG acyclicity and single-root invariants (`maps/graph_validator.py`), and bump `version = version + 1`.
2. **Top-Down Hierarchical Layout (`backend/app/services/generator.py`)**:
   - Full maps (`compute_layout`) run a BFS tree walk from the root with `_ROOT_Y = 80.0`, `_ROW_HEIGHT = 200.0`, `_CARD_WIDTH = 260.0`, `_SIBLING_GAP_X = 40.0`, `_COMPONENT_GAP_X = 120.0`, resolving horizontal subtree spans cleanly without overlapping siblings.
   - Branch regeneration (`compute_branch_layout`) anchors the newly expanded subtree beneath the target parent node's coordinates (`x`, `y`) without shifting unrelated branches of the canvas.

### 8.3 Rate Limiting (`backend/app/services/rate_limiter.py`)
`RedisRateLimiter` executes an atomic Lua script over Redis sorted sets (`ZREMRANGEBYSCORE` -> `ZCARD` -> `ZADD` -> `EXPIRE`) for categories:
- `generation`: `30` requests / `3600s` (`GEN_RATE_LIMIT_PER_HOUR`)
- `export`: `30` requests / `3600s`
- `chat`: `20` requests / `60s` (`CHAT_RATE_LIMIT_PER_MINUTE`)
- `memory_propose`: `30` requests / `60s` (`MEMORY_PROPOSE_RATE_LIMIT_PER_MINUTE`)
- `default`: `120` requests / `60s`  
If Redis raises a connection error, `check_in_memory` maintains an `NFR-07` thread-safe per-process fallback window.

### 8.4 Job Cancellation & Internal Callbacks (`routes/maps.py`, `routes/internal.py`)
- `POST /api/maps/{map_id}/jobs/{job_id}/cancel` locks the `generation_jobs` row (`FOR UPDATE`): if `started_at IS NULL`, it sets `status = 'rejected'`; if already started, it sets `status = 'failed'`. It then issues best-effort `Job(str(job_id)).abort(timeout=0.05)` in ARQ and optionally cleans up empty draft maps (`pending_vector_cleanups` + Storage delete).
- `verify_callback_auth` checks either per-job HMAC token hash (`sha256(token) == callback_token_hash` via `hmac.compare_digest`) or owner user JWT. Before persisting results, `report_complete` verifies the job has not already transitioned to a terminal cancelled state (`failed`/`rejected`), preventing stale worker results from overwriting or reviving cancelled jobs (`HTTP 409`).

---

## 9. LLM & Worker Architecture

The `llm/mindmap_llm/` package implements a modular, observable (`@trace_span` -> LangSmith) AI pipeline executed asynchronously by ARQ (`worker/settings.py`, `worker/tasks.py`).

### 9.1 Multimodal Seed Ingestion (`ingestion/extractors/`, `seed/normalizer.py`)
`ExtractorRegistry` dispatches uploaded `FileRef` payloads fetched via signed URLs:
- **PDF (`pdf.py`)**: `pypdf` text extraction + bookmark outline preservation (`extract_pdf_outline`).
- **Office OOXML (`docx.py`, `pptx.py`, `office_security.py`)**: `validate_office_archive` enforces decompression zip-bomb bounds (`max_uncompressed_bytes`, `max_ratio`, `max_entries`) before extracting headings, body text, speaker notes, and tables.
- **Images (`image.py`)**: Magic-byte MIME sniffing (`sniff_image_mime`) -> Vision LLM OCR (`extract_text_with_gemini` or `extract_text_with_openrouter`) -> local `pytesseract` OCR fallback.
- **URL Seeds (`tools/web_reader.py`)**: SSRF-protected HTML-to-Markdown scraper (`_SimpleHTMLToMarkdownParser`).

### 9.2 Research Subgraph & Tool Policy (`research/`, `tools/policy.py`)
- `classify_seed_mode` and `plan_research` determine whether a seed needs external enrichment (`topic_only` / sparse vs `document_rich`).
- `build_research_subgraph` executes multi-round targeted queries across up to five tools (`ArxivTool`, `ScholarTool`, `TavilyWebSearchTool`, `WikipediaTool`, `WebPageReaderTool`), deduplicates results (`deduplicate_sources` by canonical DOI and URL), caches responses in Redis (`ResearchCache`), and feeds chunks to Pinecone.
- `PolicyEnforcedTool` enforces kill switches (`ToolDisabledError`), per-run/hourly quotas (`ToolQuotaLimiter`), per-tool timeouts (`ToolTimeoutError`), and wall-clock ceilings (`ResearchTimeBudget`).

### 9.3 Context Budget & Dynamic Configuration (`orchestration/context_budget.py`, `dynamic_config/`)
- `DynamicConfigManager` loads configuration via `GET /internal/config` (`X-Internal-Service-Key`) on worker startup and refreshes every `60s` in a background task, rebuilding `LLMProvider` (`GroqProvider`, `OpenAIProvider`, `MockProvider`) and updating `PromptTemplateManager` atomically while preserving `_last_known_valid_config` on network or validation failure.
- `ContextBudgetManager.allocate` probes model context limits (`context_discovery.py`) and strictly prunes components in priority order — **1. retrieved RAG chunks -> 2. raw seed content -> 3. long-term memories** — while guaranteeing a `MIN_FLOOR` for system prompts and response headroom.

### 9.4 Generation, Validation & Chat Execution
1. **Whole-Map Synthesis (`orchestration/graph.py`, `expansion.py`)**: Depending on `DynamicPipelineConfig.flags` and `detail_level`, LangGraph executes either single-pass `draft -> validate` (Kahn cycle detection, directed BFS single-root check, `score_draft` structural repair loop in `validation/schema.py`) or **two-pass generation** (`generate_outline -> parallel expand_branch -> merge_expanded_branches`).
2. **Branch / Node Regeneration (`_run_regenerate_node`)**: Reconstructs prior seed context (`reconstruct_seed_from_namespace` from Pinecone + optional new research), preserves ancestor labels, injects open `node_comments`, expands the targeted subtree via `expand_branch`, and validates via `validate_branch_draft`.
3. **Conversational Agent (`chat/agent.py`, `intents.py`)**: `run_chat_turn` operates inside a `15.0s` budget, classifying intent (`small_talk`, `map_qa`, `edit_graph`, `regenerate_node`), guarding research calls (`ResearchInvocationGuard`), and returning either grounded prose answers or structured single-use `ActionProposal` payloads.
4. **Long-Term Memory Hooks (`memory/integration.py`, `scoring.py`)**: Retrieves top-K memories via `/internal/memory` before generation/chat and fires non-blocking background memory extraction (`extract_and_propose_memories_async` -> `POST /internal/memory/propose`) after terminal completion.

---

## 10. Database & Storage Design

MindWeave persists relational state in **Supabase PostgreSQL (`17` public tables + `6` SQL views)** and stores binary seed uploads in **Supabase Storage (`seed-uploads` bucket)** while indexing vector chunks in **Pinecone namespaces (`map_{map_id}`)**.

For the complete entity diagram, foreign keys, and column attributes, see [Database ER Diagram](./Diagrams/Database-ER-Diagram.md).

### 10.1 Core Table Groups
- **Identity & RBAC**: `auth.users` (Supabase managed), `public.profiles` (`role` `'user'|'admin'`, `suspended_at`), `public.admin_audit_log` (FKs detached so audit records survive user deletion), `public.account_deletion_requests` (3-phase cleanup tracker).
- **Graphs & Versioning**: `public.mind_maps` (OCC `version`, viewport state), `public.nodes` (coordinates, colors, dimensions, `node_data`), `public.edges` (`UNIQUE(source_node_id, target_node_id, label)`), `public.node_comments` (`status` `'open'|'resolved'`), `public.map_snapshots` (immutable JSON graph snapshots). Note: `public.map_comment_collaborators` exists in migrations (`20261114000100`), though multi-user sharing was descoped in Sprint 3.
- **Jobs, Seeds & RAG Metadata**: `public.generation_jobs` (`status`, `callback_token_hash`, `base_map_version`), `public.seed_assets` (`storage_key`, `checksum_sha256`, extracted text), `public.embeddings` (`pinecone_vector_id`, `source`, `source_url`), `public.pending_vector_cleanups` (retry queue for Pinecone cleanup).
- **Chat, Memory & Config**: `public.chat_threads` (`summary`, `summary_through_message_id`), `public.chat_messages` (`proposed_action` JSONB, `is_confirmed` tri-state), `public.agent_memories` (`kind` `'preference'|'decision'|'fact'`, `importance` `0..1`, `is_active`, unique partial index on active normalized content), `public.pipeline_config` (RLS-locked backend singleton JSONB).

### 10.2 Concurrency & Cleanup Mechanisms
- **Advisory Locks for Memory Deduplication**: `memories/service.py` acquires `pg_advisory_xact_lock(hashtext(user_id))` before computing token Jaccard similarity (`>= 0.80`) and checking the `500`-memory user ceiling (`MEMORY_PER_USER_LIMIT`).
- **Orphan Vector & Storage Prevention**: `delete_map` and `admin.delete_user` first delete Storage objects (`delete_map_storage_files` / `delete_user_storage_files`), insert `pending_vector_cleanups` records atomically with DB cascade deletion, and dispatch `delete_account_map_vectors` to ARQ.

---

## 11. API & Interface Design

All public API endpoints are prefixed with `/api` (plus `/auth/*` and `/me` compatibility aliases), verified in `backend/app/main.py`, `routes/auth.py`, `routes/users.py`, `maps/routes.py`, `chat/routes.py`, `snapshots/routes.py`, `memories/routes.py`, `routes/admin.py`, and `routes/internal.py`:

| Domain | Endpoints & Methods | Auth / Guard | Key Request / Response Behavior |
| :--- | :--- | :--- | :--- |
| **Health** | `GET /api/health`, `GET /api/health/ready` | Public | Liveness probe and PostgreSQL/Redis readiness check (`503` if degraded). |
| **Auth & Profile** | `POST /api/auth/{signup,login,forgot-password,reset-password,refresh,logout}`, `GET /api/auth/google`, `GET /api/auth/callback`, `POST /api/auth/google/callback`, `GET /api/me` | Public (`signup`/`login`/OAuth) or `get_current_user` | Issues `HttpOnly` `access_token`/`refresh_token` cookies + PKCE `oauth_code_verifier`; returns active profile + `role`. |
| **Maps & Search** | `POST /api/maps`, `GET /api/maps?q&limit&offset&sort`, `GET/PATCH/DELETE /api/maps/{map_id}`, `GET /api/maps/{map_id}/export?format` | `current_user_id` + `assert_map_owner` | Full-text search + `X-Total-Count` header; `PATCH` checks `If-Match`/body `version`; `export` outputs JSON/SVG/PNG/PDF. |
| **Generation & Jobs** | `POST /api/maps/{id}/generate`, `POST /api/maps/{id}/regenerate`, `POST /api/maps/{id}/nodes/{nid}/regenerate`, `GET /api/maps/{id}/jobs/{latest,{job_id}}`, `POST /api/maps/{id}/jobs/{job_id}/cancel` | `current_user_id` + `RedisRateLimiter` | Multipart uploads (`files[]`, `topic`, `detail_level`, `purpose`, `seed_url`) -> `202 Accepted`; `cancel` marks `rejected`/`failed` + aborts ARQ job. |
| **Graph, Nodes & Edges** | `GET /api/maps/{id}/graph`, `POST/PATCH/PUT /api/maps/{id}/graph{/batch}`, `POST /api/maps/{id}/graph/validate`, `POST/GET/PATCH/DELETE /api/maps/{id}/{nodes,edges}[/{eid}]` | `current_user_id` + OCC | `REPEATABLE READ` consistent snapshot read on `GET /graph`; batch & single mutations enforce DAG validity & `version` OCC (`409`). |
| **Comments & Branch** | `POST/GET/PATCH/DELETE /api/maps/{id}/nodes/{nid}/comments[/{cid}]`, `GET /api/maps/{id}/nodes/{nid}/branch` | `current_user_id` + `assert_map_owner` | Node-anchored review comments (`open`/`resolved`) and BFS ancestor/descendant context retrieval. |
| **Snapshots** | `POST/GET /api/maps/{id}/snapshots`, `GET/DELETE /api/maps/{id}/snapshots/{sid}`, `POST /api/maps/{id}/snapshots/{id}/restore`, `POST /api/snapshots/{sid}/restore` | `current_user_id` + OCC | Creates/lists immutable graph versions and restores target graph atomically inside `lock_map_for_mutation`. |
| **Chat & Proposals** | `POST /api/chat/messages`, `GET /api/chat/history/{map_id}`, `POST /api/chat/actions/{message_id}/confirm` | `current_user_id` + `check_rate_limit` | Queues `chat_turn_task` (`202`); returns paginated turns; executes single-use CAS confirmation of `ActionProposal`. |
| **Long-Term Memory** | `GET /api/memories/export`, `GET/PATCH/DELETE /api/memories[/{id}]` (plus `/api/memory` alias) | `current_user_id` | Paginated LTM list, toggle `is_active` / edit content, delete, and GDPR Article 15/20 JSON export. |
| **Admin & Config** | `GET /api/admin/{dashboard,stats,audit-log,config}`, `PATCH /api/admin/config`, `GET /api/admin/users[/{id}]`, `POST /api/admin/users/{id}/{suspend,unsuspend}`, `DELETE /api/admin/users/{id}` | `require_admin_role` | Analytics views, user suspension/3-phase cascade delete, audit history, live pipeline configuration updates. |
| **Internal Worker APIs** | `GET/POST /internal/jobs/{id}[/{progress,complete,fail}]`, `POST /internal/chat/{id}/complete`, `GET /internal/config`, `GET /internal/memory`, `POST /internal/memory/propose` | `verify_callback_auth` / `require_internal_service` | Worker status checks, progress/completion callbacks, config polling, and job-scoped LTM retrieval/proposal. Blocked at Nginx. |

---

## 12. Overall Class Diagram

The integrated object and contract model spans backend FastAPI services/schemas (`MindMapBackendService`, `AuthService`, `MemoryService`, `RedisRateLimiter`, `PipelineConfig`, `GenerationRequest`/`GenerationResult`, `ChatTurnRequest`/`ActionProposal`) and worker/LLM abstractions (`WorkerSettings`, `DynamicConfigManager`, `PromptTemplateManager`, `ContextBudgetManager`, `ExtractorRegistry`, `PineconeVectorStore`, `LLMProvider`, `DecisionModel`, `EmbeddingProvider`, `Tool`/`PolicyEnforcedTool`, `DraftMindMap`, `MemoryClient`, `JobCallbackClient`).

- Full annotated Backend & LLM Class Diagrams: [Overall Class Diagram](./Diagrams/Overall-Class-Diagram.md)

---

## 13. Major Sequence Diagrams

Key system workflows cross tier boundaries asynchronously while preserving transactional locks and cancellation safety. Detailed sprint-by-sprint sequence diagrams are organized in the Sprint Details deliverables; below is the unified end-to-end **Async Seed-to-Graph Generation & Memory Loop** across all Sprint 1–3 components:

```mermaid
sequenceDiagram
    actor User
    participant SPA as React SPA + Nginx
    participant API as FastAPI Maps/Internal
    participant DB as PostgreSQL (asyncpg)
    participant Storage as Supabase Storage
    participant Redis as Redis / ARQ
    participant Worker as Worker + LangGraph + Research
    participant Pinecone as Pinecone Vector DB
    participant LLM as LLM / VLM Provider

    User->>SPA: Submit topic + files (PDF/DOCX/Image/URL)
    SPA->>API: POST /api/maps/{id}/generate (multipart)
    API->>Redis: RedisRateLimiter.check(user, generation)
    API->>Storage: Upload seeds & sign FileRefs
    API->>DB: Tx: insert generation_jobs (pending, callback_token_hash) + seed_assets
    API->>Redis: enqueue_generation_job(GenerationRequest)
    API-->>SPA: 202 Accepted (job_id)

    Redis->>Worker: Dequeue generate_mindmap
    Worker->>API: GET /internal/jobs/{id} (pre-flight cancel check)
    Worker->>API: GET /internal/config (DynamicPipelineConfig if stale)
    Worker->>Storage: Fetch files via signed FileRef URLs
    Worker->>Worker: ExtractorRegistry (PDF/DOCX/PPTX zip-guard + VLM/Tesseract OCR)
    Worker->>Pinecone: StructureAwareChunker + upsert_chunks (map_{id})
    opt Policy requests external research
        Worker->>Worker: Research Subgraph (PolicyEnforcedTool + ResearchCache)
        Worker->>Pinecone: Upsert deduplicated research chunks
    end
    Worker->>API: GET /internal/memory (top-K LTM)
    Worker->>Pinecone: Hybrid Dense + BM25 query
    Worker->>Worker: ContextBudgetManager.allocate
    Worker->>LLM: Structured Draft / Two-Pass Outline + Branch Expansion
    LLM-->>Worker: Draft JSON -> validate_draft (Kahn + BFS + quality loop)
    Worker->>API: GET /internal/jobs/{id} (pre-commit cancel check)
    Worker->>API: POST /internal/jobs/{id}/complete (HMAC Bearer token)
    API->>DB: Tx: lock_map_for_mutation -> verify active/OCC -> compute_layout -> persist graph + bump version
    API-->>Worker: 200 OK
    Worker->>LLM: Fire-and-forget extract_memories_from_interaction
    Worker->>API: POST /internal/memory/propose (advisory lock + Jaccard 0.80 dedupe)

    loop Poll Interval
        SPA->>API: GET /api/maps/{id}/jobs/{job_id}
        API-->>SPA: completed (100%)
    end
    SPA->>API: GET /api/maps/{id}/graph
    API-->>SPA: Nodes & Edges -> Render React Flow Canvas
```

- **Auth, Generation, & Full Regen Sequences (Sprint 1):** [Sprint 1 Sequences](../Sprint-Details/Sprint-1/Sequence-Diagrams.md)
- **OCC Canvas Edit, Comments+Branch Regen, Chat+ActionProposal, Snapshot+Export (Sprint 2):** [Sprint 2 Sequences](../Sprint-Details/Sprint-2/Sequence-Diagrams.md)
- **Admin 3-Phase Delete, Config Hot-Reload, Research+Budget+Memory, Job Cancel (Sprint 3):** [Sprint 3 Sequences](../Sprint-Details/Sprint-3/Sequence-Diagrams.md)

---

## 14. Activity Diagrams

Three operational workflows capture decision points, validation gates, and failure handling across the system:
1. **Asynchronous Mind Map Generation & Research Pipeline** (`RedisRateLimiter` -> `ExtractorRegistry` -> `Research Subgraph` -> `ContextBudgetManager` -> `LangGraph` -> `compute_layout`).
2. **Conversational AI Turn & ActionProposal Confirmation** (`classify_intent` -> `ResearchInvocationGuard` -> `RollingSummarizer` -> Single-use CAS + OCC check).
3. **Three-Phase Admin Account Deletion** (Storage cleanup -> `auth.users` DB cascade -> Asynchronous ARQ Pinecone namespace deletion).

- Complete Mermaid Activity Diagrams: [System Activity Diagrams](./Diagrams/Activity-Diagrams.md)

---

## 15. State Diagrams

Four entity lifecycles govern backend consistency and UI rendering:
1. **`generation_jobs.status`**: `pending` -> `running` -> `completed` | `failed` | `rejected` (enforcing `cancel_job` differentiation based on `started_at IS NULL` vs `started_at IS NOT NULL`).
2. **`chat_messages.is_confirmed`**: `PendingReview (NULL)` -> `ConfirmedApplied (TRUE)` | `RejectedByUser (FALSE)` | `ConflictAborted (409)`.
3. **`profiles` & `account_deletion_requests`**: `Active` <-> `Suspended` -> `DeletionRequested` -> `StorageCleaned` -> `AuthAndDBDeleted` -> `VectorsCleaned`.
4. **`node_comments.status`**: `open` <-> `resolved`.

- Complete Mermaid State Diagrams: [System State Diagrams](./Diagrams/State-Diagrams.md)

---

## 16. Component Diagram

Illustrates static package dependencies and provided/consumed interfaces across all `frontend/src/*`, `backend/app/*`, and `llm/mindmap_llm/*` modules, highlighting strict package isolation between Backend and Worker over HTTP/Redis boundaries.

- Complete Component Diagram: [System Component Diagram](./Diagrams/Component-Diagram.md)

---

## 17. Deployment Diagram

Illustrates the four Docker Compose services (`frontend`, `backend`, `worker`, `redis`), the optional `export-converter` sidecar, network segmentation (`worker_config` `172.29.171.0/29` with static worker IP `172.29.171.2`), Supabase connectivity via `host.docker.internal`, external SaaS dependencies (`Pinecone`, LLM APIs, `LangSmith`), and CI/CD verification pipelines in `.github/workflows/ci.yml`.

- Complete Deployment Diagram: [System Deployment Diagram](./Diagrams/Deployment-Diagram.md)

---

## 18. Design Decisions & Architectural Justifications

| Decision | Choice Implemented | Alternative Considered | Rationale & Trade-Off |
| :--- | :--- | :--- | :--- |
| **Worker Credential Isolation** | Worker has zero DB/Supabase keys; communicates via HMAC `/internal/*` APIs and signed Storage URLs. | Direct `asyncpg` connection from worker to PostgreSQL. | Eliminates blast radius if untrusted seed parsing or web scraping is compromised; centralizes lock ordering (`lock_map_for_mutation`) in Backend API. Adds minor HTTP callback latency. |
| **Polling vs SSE (`S3-BE6`/`FE6`)** | Short-interval HTTP polling (`GET /jobs/{id}`) with `JobCallbackClient` progress updates. | Server-Sent Events (SSE) push stream. | SSE was descoped per Sprint 3 roadmap; HTTP polling works cleanly across stateless worker scaling, restarts, and Nginx timeouts with minimal complexity. |
| **Single-Owner Security vs Collab (`FR-20`–`FR-25`)** | Strict `assert_map_owner` across all map/comment/snapshot/chat routes. | Role-based multi-user sharing (`map_comment_collaborators`). | Multi-user sharing introduced complex auth/conflict edges beyond Sprint 3 capacity; enforcing single-owner eliminated horizontal privilege-escalation risks before submission. |
| **Optimistic Concurrency + `FOR UPDATE`** | Map-level `version` integer (`ETag` / payload) + row lock `lock_map_for_mutation`. | Last-write-wins overwrites or full distributed locks across requests. | Prevents silent overwrites between user canvas edits, background worker callbacks, and AI `ActionProposal` confirmations while keeping reads non-blocking (`REPEATABLE READ`). |
| **Hybrid Dense + BM25 Pinecone RAG** | Vector chunks indexed in `map_{uuid}` namespaces with both dense embeddings (`FastEmbed`/`CF`/`HF`) and sparse BM25 vectors. | `pgvector` only inside PostgreSQL. | Offloads vector similarity scaling from PostgreSQL and pairs semantic similarity with exact keyword recall for citations and technical terms. |
| **Three-Phase Cascade Deletion** | Storage deletion -> `auth.users` cascade (preserving FK-detached `admin_audit_log`) -> ARQ Pinecone cleanup (`account_deletion_requests`). | Synchronous single HTTP request deleting Storage, DB, and Pinecone inline. | Prevents dangling Storage/Pinecone orphans if external vector APIs transiently fail while ensuring compliance traceability in `admin_audit_log`. |
| **Lua Sliding-Window Rate Limiter + In-Memory Fallback** | Redis sorted-set Lua script with `check_in_memory` fallback. | Nginx-only IP rate limiting. | Enforces user-authenticated per-category quotas (`generation`, `chat`, `export`, `memory_propose`) without becoming a hard availability single point of failure if Redis blips. |

---

## 19. Conclusion

Across Sprints 1–3 and post-Sprint 3 audit hardening, **MindWeave** evolved from a foundational seed-to-mindmap prototype into a production-hardened, observable, multi-tier AI software system. By combining transactional PostgreSQL optimistic concurrency, strict internal/external security boundaries, bounded multi-source autonomous research, model-aware context budgeting, hot-reloadable pipeline governance, and personalized long-term memory, the architecture satisfies both functional richness and rigorous software engineering maintainability, testability, and security standards.

