# Sprint 1 Details — User Onboarding, Seed Capture, and AI Mind Map Generation

**Project:** Mind Map Generator from Raw Ideas (MindWeave) — IT314 Group 15  
**Sprint Identifier:** Sprint 1 (`S1`)  
**Historical Baseline:** Repository state through commit `a83a8c0` (2026-11-03), prior to Sprint 2 feature branch merges starting at `b810f74` (2026-11-09).  
**Related Diagrams:** [Sprint 1 Class Diagram](./Class-Diagram.md) · [Sprint 1 Sequence Diagrams](./Sequence-Diagrams.md)

---

## 1. Sprint Number and Title

**Sprint 1 — User Onboarding, Seed Capture, and AI Mind Map Generation**

---

## 2. Sprint Objectives

The primary objective of Sprint 1 was to establish the foundational end-to-end user journey from account creation through asynchronous AI mind map synthesis and full-map regeneration:

1. Build secure authentication and session management (email/password signup and login, Google OAuth, password recovery, and dual-defense cookie + Bearer JWT transport).
2. Enable multi-modal seed capture supporting free-text topics/ideas and file uploads (PDF, PNG, JPEG, WEBP) with magic-byte validation and Supabase Storage persistence.
3. Architect a decoupled, asynchronous generation pipeline separating the FastAPI intake/orchestrator from a standalone ARQ/LangGraph LLM worker communicating via Redis queues and signed HTTP callbacks.
4. Enforce structural domain invariants (`DR-01` to `DR-04`) on generated mind maps through Pydantic validation, retry-with-feedback loops, and PostgreSQL integrity triggers/RLS.
5. Deliver a React + `@xyflow/react` visual studio capable of creating maps, monitoring live generation progress, viewing rendered graphs, and regenerating whole maps from preserved seeds.

---

## 3. Problems Addressed

1. **Unstructured Idea Overload:** Users starting from scattered notes, dense PDFs, or images lacked an automated way to synthesize ideas into an explicit, hierarchical concept graph.
2. **HTTP Request Timeouts on LLM Synthesis:** Multi-step ingestion, RAG retrieval, external tool calls, and retry loops exceed typical synchronous HTTP request timeouts. Sprint 1 solved this by introducing an asynchronous `202 Accepted` job model backed by Redis/ARQ and job-scoped callback tokens.
3. **Stuck `pending` Generation Jobs:** Early prototype synchronous/in-process runners risked leaving jobs orphaned if an exception occurred mid-pipeline. Sprint 1 restructured execution into `generate_mindmap` with a single outer `try / except / else / finally` terminal callback guarantee (`complete()` or `fail()` called exactly once) and backend `report_fail` lifecycle constraint enforcement (`chk_generation_job_lifecycle`).
4. **MIME Spoofing & Storage Orphan Risks:** Client-supplied `Content-Type` headers are untrusted; Sprint 1 introduced magic-byte MIME sniffing (`sniff_mime`) and compensating storage cleanup on queue failure or map deletion.
5. **JWT Exposure in `localStorage`:** Rather than storing raw JWTs in `localStorage`, Sprint 1 established HttpOnly cookies (`set_auth_cookies`) paired with tab-scoped `sessionStorage`/in-memory tokens and silent `401` refresh.

---

## 4. User Stories and Requirements Addressed

### User Stories (`docs/requirements/product_user_stories.md` & `docs/requirements/sprint_Grouping.md`)

| ID | Title | Key Acceptance Scope Delivered in Sprint 1 |
|---|---|---|
| **US-01** | Sign Up / Sign In | Email/password signup and login, Google OAuth flow (`/auth/google` and `/auth/google/callback`), forgot/reset password, token refresh, logout, and per-user data isolation via RLS. |
| **US-02** | Submit a Raw Seed | Combined topic, ideas, and up to 5 file uploads (max 25 MB each) for PDF/PNG/JPEG/WEBP; magic-byte validation (`415`/`413`/`422`), storage in `seed-assets` bucket, and normalization into unified seed text. |
| **US-03** | Generate a Mind Map from a Seed | Asynchronous generation (`POST /api/maps/{id}/generate` -> `202 Accepted`), Pinecone ingestion, adaptive detail-level classification, optional Tavily web search & arXiv tools, LangGraph retry-validated synthesis, radial layout, and live progress polling. |
| **US-04** | Regenerate the Whole Map | Full-map regeneration (`POST /api/maps/{id}/regenerate`) preserving original seed chunks in Pinecone (`reconstruct_seed_from_namespace`), replacing graph nodes/edges on completion while preserving existing state on failure. |

### Functional, Non-Functional, and Domain Requirements

- **Functional Requirements:** `FR-01`–`FR-03` (Onboarding & Google Auth), `FR-04`–`FR-06` (Seed Capture & Normalization), `FR-07`–`FR-10` (AI Mind Map Generation, External Tools, Whole-Map Regeneration, Graph Visualization), `FR-35` (Send Seed to LLM), `FR-37` (Handle LLM Service Failures), `FR-39` (Google OAuth), `FR-40` (Research Tool Integration).
- **Domain Requirements:** `DR-01` (Graph-Based Representation), `DR-02` (Single Root Concept), `DR-03` (Unique Node Identification), `DR-04` (Relationship Information), `DR-09` (Single Ownership via `mind_maps.user_id` and `prevent_mind_map_owner_change()`).
- **Non-Functional Requirements (Foundational):** `NFR-06` (Transactional graph persistence), `NFR-07` (Graceful degradation when optional tools fail), `NFR-08`–`NFR-10` (Supabase GoTrue Auth, HttpOnly cookies, RLS isolation).

*(Note: Node-level partial regeneration `US-06` / `FR-15` was explicitly stubbed in Sprint 1 at `POST /api/maps/{map_id}/nodes/{node_id}/regenerate` returning `501 Not Implemented` until Sprint 2.)*

---

## 5. Features Implemented

### 5.1 Authentication & User Session Management
- Backend `AuthService` wrapping Supabase GoTrue (`signup`, `login`, `get_google_auth_url`, `exchange_code_for_session`, `forgot_password`, `reset_password`, `refresh_session`).
- Dual-defense session cookies (`access_token`, `refresh_token`) via `set_auth_cookies` / `clear_auth_cookies`, plus `get_current_user` dependency accepting either `Authorization: Bearer <jwt>` or the HttpOnly `access_token` cookie.
- Frontend `AuthContext`, `apiClient` (with automatic silent refresh on `401`), `LoginPage`, `OAuthCallbackPage` (with relative return-path sanitization), and `ResetPasswordPage`.

### 5.2 Seed Upload, Validation & Storage
- `backend/app/uploads/service.py` enforcing `MAX_FILES = 5`, `MAX_FILE_BYTES = 25 MB`, and magic-byte sniffing (`%PDF-`, PNG, JPEG, RIFF/WEBP).
- Private Supabase Storage bucket `seed-assets` storing objects under `<user_id>/<map_id>/<job_id>/<idx>_<safe_name>`, with short-lived signed URLs (`create_signed_url`) passed via `FileRef` so raw file bytes never cross Redis.
- Worker-side `worker/files.py` (`fetch_all`) downloading signed URLs and `seed/normalizer.py` (`normalize_seed`) + `seed/extractors.py` (PyPDF / Tesseract OCR) converting inputs into `NormalizedSeed`.

### 5.3 Asynchronous Queue, LangGraph Pipeline & Callbacks
- Wire contracts in `contracts/models.py` (`GenerationRequest`, `GenerationResult`, `NodeDraft`, `EdgeDraft`, `SeedAssetDraft`, `GenerationError`).
- `backend/app/services/queue.py` (`enqueue_generation_job`) dispatching `generate_mindmap` tasks to Redis ARQ with deterministic `_job_id`.
- `llm/mindmap_llm/orchestration/graph.py` implementing a 7-node LangGraph `StateGraph(GenerationState)`:
  `ingest` → `classify_routing` → `retrieve` → `generate` → `validate` → (`finalize_success` | retry `generate` | `finalize_failure`).
- Provider and embedding abstractions (`GroqProvider`, `JevDecisionModel` with `LLMBackedDecisionModel`/`HeuristicDecisionModel` fallbacks via `SafeDecisionModel`, `FastEmbedProvider`/`HuggingFaceEmbeddingProvider`), hybrid dense+BM25 `PineconeVectorStore` (namespaced per `map_id`), and `TavilyWebSearchTool` / `ArxivTool`.
- Schema validation (`DraftMindMap`, `validate_draft`, `resolve_to_records`) converting provisional string IDs to UUIDs before calling `JobCallbackClient` (`check_status`, `progress`, `complete`, `fail`).
- Sprint 1 layout in `backend/app/services/generator.py` (`compute_layout`): radial distribution centered at `(450.0, 300.0)` with Level-1 radius `240.0` and Level-2 radius `160.0` (later replaced by Top-to-Bottom tree layout in Sprint 2/3).

### 5.4 Database Schema & Row Level Security
- Core Supabase migrations (`20260930000000_init_schema.sql` through `20261015000000_sync_with_backend_contract.sql`) establishing `profiles`, `mind_maps`, `chat_threads`, `chat_messages`, `generation_jobs`, `seed_assets`, `nodes`, `edges`, and `embeddings`.
- Integrity triggers (`prevent_mind_map_owner_change`, `check_node_map_integrity`, `check_edge_integrity`, `check_job_integrity`, `check_embedding_integrity`) and pgTAP tests (`01_schema_integrity.test.sql`, `02_row_level_security.test.sql`, `03_backend_contract.test.sql`).

### 5.5 Frontend Studio (Sprint 1 Scope)
- `DashboardPage` listing user maps with node counts, latest job status, client-side bookmarking (`localStorage`), and map deletion.
- `CreateMapPage` for submitting topic, thoughts, detail level (`overview`, `balanced`, `detailed`), and file attachments.
- `GeneratingPage` running a 4-step `ArchivalStepper`, polling `GET /api/maps/{id}/jobs/{job_id}`, and transitioning to read/inspect view on completion.
- `EditorPage`, `MindMapCanvas` (React Flow with `RootNode`, `BranchNode`, `ConceptNode`), `NodeInspector`, `CanvasTopBar`, and `CanvasDock` for inspecting nodes and triggering full-map regeneration.

---

## 6. Important Modules and Files Developed or Modified

| Layer | Key Modules & Files (as of `a83a8c0`) |
|---|---|
| **Backend (`backend/`)** | `app/main.py`, `app/auth/{schemas.py,service.py}`, `app/routes/{auth.py,users.py,internal.py}`, `app/maps/routes.py`, `app/contracts/models.py`, `app/core/{config.py,security.py,supabase.py}`, `app/services/{generator.py,mindmap_service.py,queue.py,runner.py}`, `app/uploads/service.py`, `db/{connection.py,models.py,repository.py,schema.sql}` |
| **LLM Worker (`llm/`)** | `mindmap_llm/contracts/models.py`, `mindmap_llm/config.py`, `mindmap_llm/worker/{settings.py,tasks.py,files.py}`, `mindmap_llm/callback/client.py`, `mindmap_llm/orchestration/{deps.py,state.py,graph.py,nodes.py,prompts.py}`, `mindmap_llm/seed/{extractors.py,normalizer.py}`, `mindmap_llm/rag/{ingestion.py,pinecone_store.py,retrieval.py}`, `mindmap_llm/validation/schema.py`, `mindmap_llm/providers/{base.py,groq_provider.py,jev_provider.py,decision_model.py,decision_fallback.py,registry.py}`, `mindmap_llm/embeddings/{base.py,fastembed_provider.py,huggingface_provider.py,registry.py}`, `mindmap_llm/tools/{base.py,registry.py,web_search_tool.py,arxiv_tool.py}` |
| **Frontend (`frontend/`)** | `src/App.jsx`, `src/context/{AuthContext.jsx,MindMapContext.jsx}`, `src/services/{apiClient.js,authService.js,mindMapService.js}`, `src/utils/{graphAdapter.js,layout.js,formatters.js}`, `src/pages/{LoginPage.jsx,OAuthCallbackPage.jsx,ResetPasswordPage.jsx,DashboardPage.jsx,CreateMapPage.jsx,GeneratingPage.jsx,EditorPage.jsx}`, `src/components/canvas/{MindMapCanvas.jsx,MindMapNode.jsx,NodeInspector.jsx,CanvasTopBar.jsx,CanvasDock.jsx}`, `src/components/generator/ArchivalStepper.jsx` |
| **Database (`supabase/`)** | `migrations/20260930000000_init_schema.sql` through `20261015000000_sync_with_backend_contract.sql`, `tests/database/01..03*.sql` |

---

## 7. Sprint Outcome

At the conclusion of Sprint 1 (`a83a8c0`), the platform delivered a working, security-hardened vertical slice: users could register, sign in via email/password or Google OAuth, upload text/PDF/image seeds, trigger asynchronous LangGraph/ARQ mind map generation with Pinecone RAG and optional web/arXiv research, view the resulting graph in an interactive React Flow canvas, and regenerate entire mind maps from preserved seeds. Direct-manipulation canvas editing, node-level regeneration, chat assistance, snapshots, and export were intentionally deferred to Sprint 2.

