# Sprint 3 Details — Platform Administration, Long-Term Memory, Observability, Research Subgraph, and Hardening

**Project:** Mind Map Generator from Raw Ideas (MindWeave) — IT314 Group 15  
**Sprint Identifier:** Sprint 3 (`S3`)  
**Historical Baseline:** Repository commits `23c9318` (2026-11-20) through `aac841c` (2026-12-01) plus the final Sprint 3 audit hardening deliverables (`fix/sprint3-audit-hardening` workspace snapshot).  
**Related Diagrams:** [Sprint 3 Class Diagram](./Class-Diagram.md) · [Sprint 3 Sequence Diagrams](./Sequence-Diagrams.md)

---

## 1. Sprint Number and Title

**Sprint 3 — Platform Administration, Long-Term Personalization, Dynamic Context & Research, Observability, and System Hardening**

---

## 2. Sprint Objectives

Sprint 3 focused on production readiness, governance, personalization, multimodal research breadth, and architectural reliability:

1. Implement role-based platform administration (`user` vs `admin`), immutable audit logging, resumable user deletion, and aggregate-only analytics with a strict zero-SELECT privacy boundary over user content.
2. Deliver live runtime pipeline configuration (`GET/PATCH /api/admin/config` -> `GET /internal/config` -> `DynamicConfigManager`) allowing hot-toggling of flags, models, and prompt template versions without redeploying services.
3. Build persistent cross-session long-term agent memory (`agent_memories`) with automatic post-turn extraction, deduplication, `<= 10%` context budget injection, user management UI (`/memory`), and GDPR JSON export.
4. Expand seed ingestion (`DOCX`, `PPTX`, public `seed_url`, Gemini Flash / OpenRouter Vision image extraction, `ExtractorRegistry`) and research capability (`WikipediaTool`, SSRF-guarded `WebPageReaderTool`, `ScholarTool`, `ResearchTimeBudget`, and bounded 2-round `build_research_subgraph`).
5. Eliminate LLM rate/size errors (`HTTP 413`/`429`) via provider-aware `ContextBudgetManager` and distributed Redis sliding-window rate limiting (`RedisRateLimiter`).
6. Instrument the pipeline with LangSmith `@traceable` tracing, deterministic mocks/A-B evaluation (`S3-L4`, `S3-L5`), and pgTAP security tests, followed by Sprint 3 audit hardening (TB tree layout, server-side job cancellation, strict local JWT/PKCE, active-account RLS, and durable vector cleanup).

---

## 3. Problems Addressed

1. **Admin Privacy Risk:** Administrators needed operational telemetry and account moderation without viewing private user mind maps, chat transcripts, or memories. Sprint 3 enforced `RESTRICTIVE` RLS policies (`*_admin_no_select`), `security_barrier` aggregate views, and `require_admin_role()`.
2. **LLM Provider Payload/Rate Failures (`HTTP 413`/`429`):** Fixed prompt heuristics could still exceed Groq/Qwen ceilings when RAG chunks, memories, and external research combined. `ContextBudgetManager` + `context_discovery.py` introduced provider-aware input/output ceilings and deterministic multi-stage pruning.
3. **Single-Process In-Memory Rate Limits:** Multi-replica deployments reset per-process counters. `RedisRateLimiter` introduced an atomic Redis Lua sorted-set sliding window with `NFR-07` in-memory fallback.
4. **Static Format & Topic Limitations:** Users needed to upload Office documents (`DOCX`, `PPTX`), paste public URLs, and generate `research`-purpose maps backed by Wikipedia and Semantic Scholar without SSRF or ZIP-bomb exposure.
5. **Audit-Identified Concurrency & Lifecycle Gaps:** Sprint 3 hardening resolved radial-layout overlap (replacing it with deterministic Top-to-Bottom `compute_layout` & `compute_branch_layout`), added server-side job cancellation (`POST /api/maps/{id}/jobs/{job_id}/cancel` with `409` / `JobTerminatedError` worker abort), enforced directed Kahn DAG validation, locked chat callbacks `FOR UPDATE`, split admin user deletion into 3 resumable transactions, and prevented orphaned Pinecone vectors via `pending_vector_cleanups`.

---

## 4. User Stories and Requirements Addressed

> **Identifier Note:** `docs/requirements/product_user_stories.md` assigns `US-09` and `US-10` to the **descoped** multi-user collaboration stories and numbers Sprint 3 stories `US-11` through `US-19`. `docs/requirements/sprint_Grouping.md` renumbers the **delivered** Sprint 3 stories `US-09` through `US-17`. Both identifiers are cross-referenced below for traceability.

| `sprint_Grouping` ID | `product_user_stories` ID | Title & Scope |
|---|---|---|
| **US-09** | **US-11** | **Admin Oversight** (`S3-DB1`, `S3-BE1`–`BE3`, `S3-FE1`): Role-based `/admin` panel, user suspend/unsuspend/delete, `admin_audit_log`, zero-SELECT privacy views. |
| **US-10** | **US-12** | **Configure the Generation Pipeline** (`S3-BE8`, `S3-FE7`, `S3-L2`): `pipeline_config` table, `/admin/config`, `/internal/config`, `DynamicConfigManager`, `PromptTemplateManager`. |
| **US-11** | **US-13** | **Test in Isolation & Deterministic Fixtures** (`S3-L5`): `MockProvider`, `Fake*Tool` registry, concurrency-safe regeneration (`expected_map_version`), pgTAP tests `09`–`14`. |
| **US-12** | **US-14** | **Long-Term Agent Memory & Personalization** (`S3-DB2`, `S3-BE4`, `S3-L3`, `S3-FE2`): `agent_memories`, extraction/scoring, `<= 10%` prompt injection, `/memory` UI & GDPR export. |
| **US-13** | **US-15** | **LangSmith Observability & Pipeline Tracing** (`S3-OBS`): `@trace_span` instrumentation, `mindweave-dev`/`prod`, A/B evaluation (`S3-L4`), no-op CI fallback. |
| **US-14** | **US-16** | **Automatic Context & Dynamic Token Budgeting** (`S3-L7`): `ContextBudgetManager`, `context_discovery.py`, hierarchical pruning (`rag` -> `history` -> `external` -> emergency fallback). |
| **US-15** | **US-17** | **Multimodal Seed Intake & Expanded Formats** (`S3-BE7`, `S3-FE4`–`FE5`, `S3-DB3`, `S3-T4`): `DOCX`, `PPTX`, SSRF-guarded `seed_url`, `purpose` selector (`general`/`study`/`research`). |
| **US-16** | **US-18** | **Advanced Research Tools & Subgraph** (`S3-A2`–`A4`, `S3-T1`–`T3`): Bounded 2-round `build_research_subgraph`, `WikipediaTool`, `WebPageReaderTool`, `ScholarTool`, `ResearchCache`, shared `expand_branch`. |
| **US-17** | **US-19** | **Vision Model for Image Ingestion** (`S3-L6`): Gemini Flash / OpenRouter multimodal vision extraction with PyTesseract fallback. |

### Descoped / Excluded Items (Explicitly Documented)
- **Multi-User Collaboration & Real-Time Sync (`FR-20`–`FR-25`; `US-09` & `US-10` in `product_user_stories.md`):** Formally descoped due to CRDT/OT complexity and sprint time limits; single-owner isolation (`mind_maps.user_id`) is strictly maintained.
- **Server-Sent Events (`S3-BE6` / `S3-FE6`):** Not implemented; retained bounded 1s–2.5s job status polling (`GenerationProgressView`).
- **Agent Folder Separation Refactor (`S3-A1`):** Deferred; functional upgrades (`chat/`, `research/`, `memory/`, `ingestion/`) were integrated cleanly in place.

---

## 5. Features Implemented

### 5.1 Administration, Privacy Boundary, and Account Lifecycle
- `profiles.role` (`user`|`admin`) + `suspended_at` + `private.is_admin()` + `private.is_active_account()` enforced across 12 user tables and `storage.objects` (`20261130000000_s3_audit_part1_integrity_and_rls.sql`).
- `admin_audit_log` (FKs dropped in `20261123000000` so audit records outlive deleted users).
- 5 `security_barrier` aggregate analytics views (`admin_active_users`, `admin_generation_counts`, `admin_generation_failure_rates`, `admin_job_error_categories`, `admin_performance_latencies`).
- Resumable 3-phase `DELETE /api/admin/users/{user_id}` tracked via `account_deletion_requests`: (1) storage cleanup, (2) ARQ `delete_account_map_vectors` Pinecone cleanup polled outside DB transactions, (3) Supabase Auth + `profiles` deletion + audit log.

### 5.2 Dynamic Pipeline Configuration & Multi-Provider Support
- `pipeline_config` singleton table edited via `PATCH /api/admin/config` and served to the worker at `GET /internal/config` (`X-Internal-Service-Key` verified with `secrets.compare_digest` via `internal_key_matches()`).
- Worker `DynamicConfigManager` polling periodically (`refresh_interval_s = 60`), validating with `DynamicPipelineConfig`, updating `PromptTemplateManager`, and rebuilding `GroqProvider` or `OpenAIProvider` atomically.
- Added `CloudflareEmbeddingProvider` alongside `FastEmbedProvider` and `HuggingFaceEmbeddingProvider`.

### 5.3 Long-Term Memory & Personalization
- `agent_memories` schema extended with `kind`, `importance`, `last_accessed_at`, `disabled_at`, `updated_at`, unique active-content index `uq_agent_memories_active_content`, and `agent_memories_gdpr_export` view.
- `memories/routes.py` & `memories/service.py` implementing user CRUD, GDPR export (`/api/memory/export`), and internal worker endpoints (`GET /internal/memory`, `POST /internal/memory/propose` protected by `require_internal_service` + `worker_memory_owner` + advisory lock + Jaccard deduplication).
- Worker `memory/integration.py` injecting top-$k$ memories (`<= 10%` ceiling) before generation/chat and scheduling `fire_and_forget_memory_extraction` afterward.

### 5.4 Ingestion, Research Subgraph, Context Budgeting & Chat Research
- `ExtractorRegistry` (`ingestion/extractors/registry.py`) dispatching PDF, Image (Gemini/OpenRouter Vision -> Tesseract fallback), DOCX (`python-docx`), PPTX (`python-pptx`), Plain Text, and Office archive ZIP-bomb validation (`office_security.py`).
- Tool policy layer (`tools/policy.py`): `PolicyEnforcedTool` enforcing `asyncio.wait_for` timeouts, `ToolQuotaLimiter` (Redis + in-memory fallback), and `ResearchTimeBudget`.
- Bounded `build_research_subgraph` (`research/subgraph.py`): `plan_queries` -> `dispatch_search` (parallel tools + 1-hour `ResearchCache`) -> `aggregate_and_dedup` (`deduplicate_sources` by DOI/canonical URL) -> `evaluate_sufficiency` (max 2 rounds) -> `finalize_research`.
- `chat/research.py` (`ResearchInvocationGuard(max_invocations=1)`) allowing `qa.py` and `proposals.py` to enrich chat turns within the `15.0s` `TOTAL_CHAT_TURN_TIMEOUT_S` budget.
- `ContextBudgetManager` (`orchestration/context_budget.py`) + `context_discovery.py` enforcing provider-aware input/output limits across Groq, Qwen, OpenAI, and Gemini.

### 5.5 Top-to-Bottom Layout & Audit Hardening
- Deterministic TB tree layout (`compute_layout`, `compute_incremental_layout`, `compute_branch_layout`) with root at $y=80$, row step $200$, card width $260$, sibling gap $40$, and target-node anchoring for branch regeneration after OCC version verification.
- Server-side job cancellation (`POST /api/maps/{id}/jobs/{job_id}/cancel`) with best-effort ARQ abort, optional empty-draft deletion (`pending_vector_cleanups`), worker pre-flight `check_status`, and mid-flight `409` -> `JobTerminatedError` abort.
- Strict local JWT verification (`_try_local_jwt_verify` checking `exp`, `sub`, `aud`, `iss`, `role == 'authenticated'`), stdlib S256 PKCE (`_generate_pkce_pair`), `REPEATABLE READ` read-only graph reads, Kahn cycle + directed BFS validation in `validation/schema.py`, Dashboard offset pagination (`"Load more maps"`), and Editor Back-button autosave flush.

---

## 6. Important Modules and Files Developed or Modified

| Layer | Key Modules & Files Added / Updated in Sprint 3 |
|---|---|
| **Backend (`backend/`)** | `app/routes/{admin.py,internal.py,auth.py,users.py}`, `app/auth/{dependencies.py,service.py}`, `app/memories/{routes.py,schemas.py,service.py}`, `app/services/{pipeline_config.py,rate_limiter.py,generator.py,queue.py,export_service.py}`, `app/core/supabase.py`, `app/maps/{routes.py,schemas.py,graph_validator.py}`, `app/uploads/service.py`, `db/repository.py` |
| **LLM Worker (`llm/`)** | `mindmap_llm/tracing.py`, `mindmap_llm/dynamic_config/{manager.py,prompt_manager.py,schema.py}`, `mindmap_llm/memory/{client.py,extraction.py,integration.py,prompt.py,schemas.py,scoring.py}`, `mindmap_llm/ingestion/extractors/{base.py,registry.py,docx.py,pptx.py,image.py,pdf.py,office_security.py}`, `mindmap_llm/research/{models.py,planner.py,subgraph.py,dedup.py,cache.py}`, `mindmap_llm/tools/{policy.py,wikipedia_tool.py,web_reader.py,scholar_tool.py,fake_tools.py}`, `mindmap_llm/orchestration/{context_budget.py,context_discovery.py,nodes.py,graph.py}`, `mindmap_llm/chat/{agent.py,research.py,intents.py}`, `mindmap_llm/providers/{openai_provider.py,mock_provider.py}`, `mindmap_llm/embeddings/cloudflare_provider.py`, `mindmap_llm/validation/schema.py`, `mindmap_llm/callback/client.py`, `mindmap_llm/worker/{settings.py,tasks.py}`, `tests/evaluation/{ab_runner.py,langsmith_dataset.py}` |
| **Frontend (`frontend/`)** | `src/App.jsx` (`AdminRoute`), `src/pages/admin/{AdminPage.jsx,AdminPipelineConfigPage.jsx,AdminErrorBoundary.jsx}`, `src/pages/memory/MemoryPage.jsx`, `src/pages/{CreateMapPage.jsx,DashboardPage.jsx,EditorPage.jsx,GeneratingPage.jsx}`, `src/services/{adminService.js,memoryService.js,authService.js,mindMapService.js}`, `src/components/canvas/{MapSourcesSidebar.jsx,ResearchDegradedBanner.jsx,EditorWorkspace.jsx,ChatPanel.jsx}`, `src/components/generator/GenerationProgressView.jsx`, `src/utils/uploadValidation.js` |
| **Database & Infra** | `supabase/migrations/20261120000000` through `20261130000000`, `supabase/tests/database/09..14*.sql`, `compose.yaml`, `backend/Dockerfile`, `frontend/nginx.conf`, `.github/workflows/ci.yml` |

---

## 7. Sprint Outcome

At the completion of Sprint 3 and its audit hardening cycle, MindWeave operates as a production-hardened, observable, single-owner multi-tier platform featuring role-gated administration with zero-SELECT privacy, live runtime pipeline configuration, cross-session long-term memory with GDPR export, dynamic provider-aware token budgeting, bounded multi-tool research, multimodal ingestion, deterministic Top-to-Bottom layouts, distributed Redis rate limiting, and resilient cancellation/cleanup guarantees.

