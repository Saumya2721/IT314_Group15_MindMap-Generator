# Master AI Agent Guidelines (`AGENT.md`)

This is the definitive reference manual for any AI coding assistant modifying the **Mind Map Generator from Raw Ideas** codebase. Read and uphold these non-negotiable architectural invariants, security rules, and verification checklists before proposing or executing code changes.

---

## 1. Monorepo Architecture & Subsystem Boundaries

The codebase is organized into four strictly decoupled workspaces:

```text
IT314_Group15_MindMap-Generator/
├── backend/                  # FastAPI REST API, Supabase auth, Postgres asyncpg, storage (api.md, app/contracts/)
├── llm/                      # Detached ARQ background worker, LangGraph engine, Pinecone RAG (api.md, mindmap_llm/contracts/)
├── frontend/                 # React 18 SPA, Vite, @xyflow/react canvas, warm editorial UI (api.md)
├── supabase/                 # PostgreSQL migrations, RLS policies, pgTAP tests, storage bucket config (api.md)
├── scripts/                  # GitHub repository configuration & branch protection script (setup_github.sh)
├── docs/                     # Architecture, ER diagrams, engineering guides, and requirements
└── AGENT.md                  # This master agent instruction document
```

### System Boundaries
- **Backend owns persistence**: Only `backend/` connects to PostgreSQL and Supabase GoTrue Auth.
- **Worker is detached**: `llm/` receives jobs exclusively via Redis (`GenerationRequest`), processes text/multimodal assets, and reports back via authenticated HTTP callbacks (`/internal/jobs/{id}/...`). The worker **never** talks to PostgreSQL directly.
- **Frontend is an interactive studio client**: `frontend/` calls backend REST endpoints via `apiClient.js` proxies, rendering the mind map on an interactive React Flow canvas with live editing, outline navigation, snapshot rollback, and topological chat assistant.

---

## 2. Non-Negotiable Architectural & Security Invariants

### Invariant 1: Dual-Defense Authentication Protocol & PKCE OAuth
- **Cookie + Header Hybrid**: The backend accepts both `Authorization: Bearer <token>` and `access_token` HttpOnly cookies.
- **No `localStorage` JWTs**: Frontend code must **never** write raw JWT tokens to `localStorage` (XSS vulnerability). Active session tokens are stored in active tab memory / `sessionStorage`, while long-term session persistence is anchored by HttpOnly cookies.
- **Silent Refresh**: On 401 Unauthorized, frontend automatically attempts `POST /auth/refresh` using the HttpOnly refresh token cookie before rejecting requests.
- **PKCE OAuth Verifier Persistence**: In Google OAuth, `AuthService.get_google_auth_url()` generates an RFC 7636 S256 `code_verifier` / `code_challenge` pair cleanly via stdlib `_generate_pkce_pair()` targeting `/auth/v1/authorize` (without coupling to private `supabase_auth` client storage internals), and the verifier is persisted in an HttpOnly cookie (`oauth_code_verifier`) and tab-scoped `sessionStorage`. `POST /auth/google/callback` extracts this verifier to fulfill the PKCE exchange without losing state.
- **Verification Caching & Cache Invalidation**: `verify_access_token()` supports optional local `HS256` (`SUPABASE_JWT_SECRET`, strictly validating `aud="authenticated"`, `iss` against `{SUPABASE_URL}/auth/v1` when configured, `exp`, `sub`, and `role == "authenticated"`) or asymmetric `RS256`/`ES256` JWKS verification plus a bounded 30s GoTrue token cache; `require_active_profile()` uses a bounded 30s profile cache; and `GET /me` prefers local `asyncpg` profile queries with GoTrue fallback. Logout, password reset, and admin user suspension/unsuspension/deletion must clear caches via `clear_token_cache()` and `clear_profile_cache()`. `create_redis_pool()` must always log redacted Redis URLs (`_redact_redis_url`).
- **SPA Proxy Bypass**: Vite dev proxy must never proxy `/auth/callback` to the backend as a 404; it serves `index.html` for client-side routing.

### Invariant 2: Database Schema & Supabase Storage Cleanup
- **Column Correctness**: The table `public.seed_assets` defines the column as **`storage_key`** (type `TEXT`). Column `storage_path` does **not** exist.
- **Snapshot Schema Alignment**: The table `public.map_snapshots` stores graph snapshots in JSONB columns (`graph`, `nodes_snapshot`, `edges_snapshot`) with version numbering (`version_no`). Endpoints must transparently serialize `nodes_count`, `edges_count`, and `reason`.
- **Transactional Cascade Safety**: `delete_map_storage_files` must paginate storage prefixes recursively (`_list_storage_prefix_recursive`) and clean up files in bucket `seed-assets` **before** executing `DELETE FROM public.mind_maps`; inside that DB transaction, record `pending_vector_cleanups` (`R06`) and best-effort enqueue Pinecone vector cleanup afterward.
- **Fail-Safe Abortion**: If Supabase Storage discovery or deletion fails, `delete_map_storage_files` must propagate the error and abort with `502 Bad Gateway`. The database row must never be deleted if storage cleanup fails, preventing orphaned binary objects.

### Invariant 3: Generation Job Lifecycle State Machine (`chk_generation_job_lifecycle`)
- PostgreSQL table `public.generation_jobs` enforces strict status transitions:
  - Jobs that have started (`started_at IS NOT NULL`) **cannot** have terminal status `rejected`. They must be set to `failed`.
  - Only jobs that never started (`started_at IS NULL`) can be set to `rejected`.
- Internal callback handlers in `backend/app/routes/internal.py` and replacement helpers (`replace_map_graph`, `replace_node_branch` in `backend/db/repository.py`) must strictly uphold this rule: version-conflict handlers cap `progress_percent <= 99` when transitioning to `'failed'`, and displaced jobs set `status = 'rejected', progress_percent = 0` when `started_at IS NULL` vs `'failed'` (`<= 99`) when running.
- `report_progress` returns `409 Conflict` if zero pending/running rows match, `WorkerSettings` enables `allow_abort_jobs = True`, and `JobCallbackClient.progress()` aborts via `JobTerminatedError` on both `404` and `409`.
- Callback failure recovery: If an internal HTTP callback fails, the worker must catch the exception, retry, and ensure the job in PostgreSQL does not hang in `running`.

### Invariant 4: Topological DAG Integrity & Edge Safety
- **Exactly One Root (DR-02)**: The synthesized mind map must have exactly one root node (in-degree = 0). Prompts and `merge_expanded_branches` emit `"node_type": "root"` on the global root, `internal.py` calls `reconcile_root_node_types`, and node creation/update endpoints reject promoting a second `'root'` node. Legacy all-`'default'` graphs remain supported via structural zero-in-degree root resolution (`find_root_node_id`, `is_root_node`, frontend `isRootNode`).
- **DAG Cross-Links Preserved**: Mind maps are directed acyclic graphs, **not** strict hierarchical trees. Cross-links (nodes with multiple parents) are deliberate and must never be pruned or collapsed.
- **Full Reachability (DR-03)**: Every non-root node must be reachable via directed edges originating from the central root node (`_validate_single_root` enforces both Kahn cycle detection and full directed BFS reachability).
- **Unique IDs (DR-01)**: All node identifiers must be unique.
- **No Self-Loops, Locked Cycle/Orphan Validation & Diamond Subtree Preservation**: Edge creation, reconnection (`PATCH /api/maps/{id}/edges/{edge_id}`), single-edge deletion (`DELETE /api/maps/{id}/edges/{edge_id}`), and public batch graph writes (`PUT`/`PATCH /api/maps/{id}/graph`, always running topology validation regardless of `validate_graph=False`) must acquire `lock_map_for_mutation`, reject explicit `null` endpoints on `EdgeUpdate`/`BatchEdgeUpdateItem`, reject self-loops (`source == target`), run cycle detection (`check_edge_creates_cycle`), and validate full reachability (`validate_graph_structure`) before commit. `prepare_locked_branch_regeneration` (`backend/app/services/branch_regen.py`), `_run_regenerate_node`, and `replace_node_branch` isolate `preserved_descendant_ids`, pass them into `allowed_node_ids`, skip re-inserting retained descendants, deduplicate edges against surviving edges, and validate the merged DAG.
- **Root Node Protection**: Direct node deletion (`DELETE /api/maps/{id}/nodes/{node_id}`), action proposals in chat, `AddNodeDialog.jsx`, and canvas mutations must reject deleting the central structural root node (`node_type == 'root'` or unique zero-in-degree root) and prevent creating second roots. Unsupported `tags`/`theme` fields in `UpdateMap` are rejected with HTTP `422`.

### Invariant 5: Regeneration Safety & Unified Server-Side Cancellation (P0 Invariant)
- **Never Delete Existing Maps on Cancellation or Regeneration**:
  - For safety against unlocked storage-vs-edit deletion races, `POST /api/maps/{id}/jobs/{job_id}/cancel` retains empty drafts and Supabase Storage files (`deleted_draft=False`), while `DashboardPage.jsx` filters out empty inactive drafts.
  - Full map regeneration or branch regeneration (`isRegeneration === true` or existing nodes count > 0) **must never** delete the mind map or its existing graph on failure or cancellation.
- **Unified Cancel Flow & Mid-Dispatch Safety (`POST /api/maps/{id}/jobs/{job_id}/cancel`)**: `GenerationProgressView.jsx` exposes a unified **Cancel** action (`"Cancel generation"` / `"Cancel regeneration"`) with a confirmation dialog (`"Keep generating"` / `"Confirm cancel"`). If Cancel is confirmed while initial `generateMap` dispatch is still in flight, it awaits the server `job_id` before calling `cancelJob`, and automatically resumes polling if `cancelJob` fails (`pollResumeTick`), alongside `"Run in background"`.
- **Job-Type Routing (`list_maps`, `get_map`, `search_maps`)**: All three queries share a lateral subquery limited to `job_type IN ('generate', 'regenerate_full', 'regenerate_node')` (active jobs ordered first) and return `latest_job_type` so only active `generate`/`regenerate_full` jobs route to the full-page generator, leaving `chat_turn` and `regenerate_node` in Editor.
- **Polled Job Ref Guard**: Any job polled from `location.state.jobId` in `GeneratingPage.jsx` must be guarded by `polledJobIdRef` to prevent infinite polling loops on component re-renders.
- **Canonical Editor Redirect**: Upon job completion (`job.status === 'completed'`), the client must navigate to `/editor/${targetMapId}` with `{ replace: true, state: { mode: 'editor' } }` to ensure URL and view state are synchronized.

### Invariant 6: Optimistic Concurrency Control (OCC) & Snapshot Consistency
- Graph persistence (`PATCH /api/maps/{id}/graph`) requires `expected_version`. Wholesale (`nodes` + `edges`) public syncs reject missing `expected_version` or half-snapshots (`422`), while internal delta callers (`chat/routes.py`) remain supported. Concurrent `generate`/`regenerate` unique-index conflicts (`ActiveJobAlreadyExists`) translate to HTTP `409`.
- `GET /api/maps/{id}` returns `version` and `latest_job_*`, `GET /api/maps/{id}/graph` reads version/nodes/edges inside a `REPEATABLE READ` read-only transaction, `prepare_locked_branch_regeneration` acquires `lock_map_for_mutation` **before** reading target/active jobs/graph and persists `base_map_version` in both HTTP and chat paths (`regenerate_full` likewise locks and persists `base_map_version`), and `complete_job` defers `compute_branch_layout` until after the OCC version check.
- Frontend `useSaveStatus.js` serializes overlapping debounce/flush/retry saves sequentially via `activeSavePromiseRef` + `rerunRequestedRef`, and `EditorWorkspace.jsx` routes Add Node and edge edits through unified autosave without competing direct CRUD HTTP writes. Completing in-editor regeneration or restoring a snapshot synchronizes `mapVersion` / `mapVersionRef` cleanly (`create_map_snapshot` fails loudly on missing version). `EditorWorkspace` awaits `autosave.flushSave()` before leaving via Back (deduplicated with `backRequestSeqRef` and blocking navigation on save failure), and `EditorPage` skips focus overwrites while local edits are unsaved.

### Invariant 7: Sprint Delivery Status & Scope Boundaries
- **Sprint 1 Delivered**: Thought capture, seed upload, background worker synthesis, and read-only graph visualization.
- **Sprint 2 Delivered**: Interactive canvas with node dragging & Cartesian coordinate persistence, node & edge CRUD, relationship binding, partial branch regeneration, version history & rollback, chat action proposals, multi-format export (PNG/PDF/Markdown), and prompt token budgeting.
- **Sprint 3 Delivered**: Role-based admin oversight (`profiles.role`, user management, aggregate analytics, audit log), long-term agent memory (`agent_memories` table, post-turn proposal, token-budgeted injection, GDPR export), LangSmith end-to-end tracing, automatic context & dynamic token budgeting (`ContextBudgetManager` with provider-aware limits and priority pruning), multi-source ingestion (DOCX, PPTX, SSRF-guarded URL seeds), cloud vision integration (Google Gemini Flash with Tesseract fallback), live research tools (Wikipedia, Page Reader, Scholar), research agent subgraph with Redis caching, runtime pipeline configuration API (`/admin/config`, `/internal/config`), and deterministic Top-to-Bottom tree layout.
- **Scope Adjustments**: Real-time collaborative multi-user editing (presence/SSE) and folder refactor were deferred/scratched in Sprint 3 in favor of hardening core platform administration, memory, and LLM orchestration.

### Invariant 8: Role-Based Admin Oversight & Zero-Content-SELECT Boundary (S3-DB1, S3-BE1)
- **Role Enforcement**: User role is persisted in `profiles.role` (`user` or `admin`, default `user`). All administrative routes (`/admin/*`) strictly enforce the `require_admin_role()` dependency.
- **Zero Content SELECT Invariant**: Admins have **zero SELECT permissions** on user content tables (`mind_maps`, `nodes`, `edges`, `chat_messages`, `agent_memories`). Admin analytics are computed exclusively via aggregate database views (`admin_active_users`, `admin_generation_counts`, `admin_generation_failure_rates`, `admin_job_error_categories`, `admin_performance_latencies`).
- **Audit Logging**: Every administrative action (suspension, unsuspension, deletion, config changes) must write an immutable record to `admin_audit_log` with actor ID, target user ID, action, and JSONB metadata.

### Invariant 9: Long-Term Memory Lifecycle & User Sovereignty (S3-DB2, S3-BE4, S3-L3)
- **Ownership Isolation**: `agent_memories` rows belong exclusively to the creating user (`user_id`). Users can inspect, edit, disable, or delete their memories at `/memory`, and `GET /memory/export` (`gdpr_export`) clearly scopes its notice to Agent Memory Inspector records (excluding maps, nodes, uploads, and chat transcripts).
- **Worker Proposal Write Path**: The LLM worker never writes directly to the database; it sends candidate memories via `POST /internal/memory/propose`, which enforces validation, deduplication, importance decay, and per-user limits (500 rows).
- **Token Budget Ceiling**: At prompt assembly time, retrieved top-$k$ memories must never exceed 10% of the active provider context budget. If memory retrieval fails or times out, generation proceeds without memories (graceful degradation).

### Invariant 10: Provider-Aware Context Budgeting & Dynamic Pruning Hierarchy (S3-L7)
- **`ContextBudgetManager` Rule**: All prompt assembly must dynamically allocate token budgets across system prompt, seed summary, long-term memories, RAG chunks, and conversation turns based on active provider ceilings (e.g. Groq 8k/6k input ceiling, Qwen OTPM clamp, Gemini Flash 32k/128k).
- **Strict Pruning Order**: When assembled context exceeds provider ceilings, pruning must execute strictly in this order:
  1. Lowest-scoring RAG context chunks.
  2. Oldest conversational turns beyond the sliding window.
  3. Dense external tool payloads from Wikipedia, Page Reader, or Scholar.
  System instructions and active seed core focus are **never** pruned.

### Invariant 11: Multi-Source Ingestion, Vision Extractor Fallback & SSRF Defense (S3-R1, S3-L6, S3-T2)
- **Extractor Registry**: All file uploads route through `ingestion.extractors.registry.get_extractor_for_mime()`.
- **Vision Model Fallback Chain**: Images are extracted using Google Gemini Flash (`gemini-3.8-flash`) by default. If the API is unreachable, empty, or unconfigured, it must fall back seamlessly to local `pytesseract`.
- **SSRF Guard on URL Seeds & Page Reader**: URL seeds and Page Reader tools must validate target hostnames against public IP ranges, reject private/loopback/cloud-metadata addresses (e.g. `127.0.0.1`, `169.254.169.254`, `10.0.0.0/8`), enforce $\le 3$ redirects, $\le 1\text{ MB}$ response size, and a 5-second timeout.

### Invariant 12: Distributed Redis Rate Limiting & Tool Policy Limits (S3-BE5, S3-L1)
- **Redis Limiter & NFR-07 Fallback**: Quotas for generation requests, chat turns, and memory proposals are tracked primarily in Redis using sliding-window counters (`app/services/rate_limiter.py`), falling back gracefully (`NFR-07`) to a per-process in-memory sliding window when Redis raises an exception instead of failing closed with HTTP 503.
- **Tool Policies**: External research tools (Tavily, Wikipedia, Scholar) must enforce per-call timeouts ($\le 5\text{s}$) and bounded total research budget ($\le 10\text{s}$) inside the research subgraph.

### Invariant 13: Deterministic Top-to-Bottom Tree Geometry & React Flow Handles
- **Vertical Tree Direction**: Mind maps flow vertically top-to-bottom ($Y$ advances by tree level with level step $\Delta y = 200.0$, starting from root apex at $y=80.0$).
- **Parent Centering**: Parent nodes are centered horizontally above the bounding span of their children ($\text{pos\_x} = \frac{\text{child}_1.\text{pos\_x} + \text{child}_k.\text{pos\_x}}{2}$).
- **React Flow Handles**: All edges must connect from parent handle `sourceHandle: 'source-bottom'` to child handle `targetHandle: 'target-top'` to ensure clean vertical bezier routing.
- **Incremental Placement**: New nodes appended during chat proposals or manual canvas creation (`frontend/src/components/canvas/useCanvasState.js`) are placed in Top-to-Bottom alignment: children at $\text{parent}.\text{pos\_y} + 200.0$ with horizontal sibling spacing ($+300.0$ along $X$) and collision avoidance.

---

## 3. Monorepo Execution & Tooling Nuances

- **Directory Roots for Pytest**: Each Python workspace sets its own `pythonpath` in `pyproject.toml`. Pytest must always be executed from the workspace root:
  - Backend: `Set-Location "backend"; python -m pytest tests -q`
  - LLM: `Set-Location "llm"; python -m pytest tests -q`
- **Mypy Path Resolution**:
  - In `backend/pyproject.toml`: `mypy_path = ["app", "."]` is required because code imports `from core.config import settings`.
  - In `llm/pyproject.toml`: `mypy_path = "mindmap_llm"` is required.
- **FastAPI Idiom vs Ruff B008**:
  - FastAPI dependency injection (`= Depends(...)`, `= Form(...)`, `= File(...)`) triggers Ruff `B008` unless explicitly ignored. `B008` is ignored in `backend/pyproject.toml`.
- **Preserve Existing Comments & Docstrings**: Do not strip or alter unrelated comments, docstrings, or license headers.

---

## 4. Master Pre-Flight & Post-Flight Quality Matrix

Every agent task must verify that the corresponding quality gates pass with **0 errors** before concluding work:

### Backend Quality Suite
```powershell
Set-Location "backend"
python -m ruff format --check .     # Formatting check
python -m ruff check .              # Ruff linter (0 errors)
python -m mypy app                  # Mypy typecheck (0 errors)
python -m pytest tests/unit -q      # Pytest unit tests (100% passing)
```

### LLM & Worker Quality Suite
```powershell
Set-Location "llm"
python -m ruff format --check .             # Formatting check
python -m ruff check .                      # Ruff linter (0 errors)
python -m mypy mindmap_llm                  # Mypy typecheck (0 errors)
python -m pytest tests -q                   # Pytest unit tests
```

### Frontend Quality Suite
```powershell
Set-Location "frontend"
npm run format:check                # Prettier format check
npm run lint                        # ESLint (0 errors)
npm run test                        # Vitest unit test suite (100% passing)
npm run build                       # Vite production build (0 errors)
```

### Database & Migrations
```powershell
supabase test db                    # pgTAP schema and policy test suite
```

---

## 5. LangSmith Observability & Quality-Gate Evaluation

### Environment Variables
Set these variables in `llm/.env` (never commit real credentials):
```dotenv
LANGSMITH_TRACING=true
LANGSMITH_ENDPOINT=https://apac.api.smith.langchain.com
LANGSMITH_API_KEY=ls-...             # from https://smith.langchain.com → Settings → API Keys
LANGSMITH_AGENT_ID=mindweave-dev     # project name in dashboard
LANGSMITH_AGENT_ENVIRONMENT=local
```

### Architecture & Instrumentation
- `configure_langsmith()` runs once at worker process initialization in `llm/mindmap_llm/worker/settings.py::on_startup`.
- When `LANGSMITH_TRACING=false` (or unset), tracing is a complete no-op (zero network overhead, safe fallback).
- Auto-instrumentation via LangGraph captures all graph transitions (`ingest`, `classify_routing`, `retrieve`, `generate`, `validate`).
- Explicitly instrumented spans (`@trace_span`):
  - `generate_mindmap`: Root chain span for full generation jobs
  - `regenerate_mindmap` & `regenerate_full`: Spans for full map regeneration
  - `regenerate_node_task` & `regenerate_node`: Spans for node-level regeneration
  - `chat_turn_task`: Root span for conversational turns
  - `generate_node` & `generate_branch_node`: LLM node synthesis spans
  - `plan_research_queries`: Sub-query planning LLM span
  - `groq_generate`: Raw LLM completions with token usage metadata
  - `reconstruct_seed_from_namespace`: Vector store seed reconstruction span

### Dashboard Projects
- **Dev environment**: `LANGSMITH_AGENT_ID=mindweave-dev`
- **Prod environment**: `LANGSMITH_AGENT_ID=mindweave-prod`

### Quality-Gate Dataset
Run the one-time benchmark seed loader:
```powershell
Set-Location "llm"
python tests/evaluation/langsmith_dataset.py
```
This uploads the S2-L13 benchmark cases into the `mindweave-eval-seeds` dataset on LangSmith for tracking generation quality gates.
