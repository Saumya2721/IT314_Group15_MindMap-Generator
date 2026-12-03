# Backend Agent Instructions (`backend/AGENT.md`)

This guide outlines rules, architectural constraints, and verification protocols that any AI coding assistant must review before making modifications to `backend/`.

---

## 1. Scope & System Boundaries

- **Separation of Concerns**: The backend owns PostgreSQL persistence, Supabase authentication, file intake into Supabase Storage, and job queue dispatching.
- **Never Run LLM Synthesis in Request Handlers**: All generation tasks must be enqueued via `app.services.queue.enqueue_generation_job` to the Redis ARQ queue. Handlers must respond immediately with the `job_id`.
- **Worker Detachment**: The worker communicates back only through authenticated callback routes in `app/routes/internal.py`.

---

## 2. Non-Negotiable Invariants

### A. Dual-Defense Authentication Protocol & Verification Caching
- **Cookie & Bearer Hybrid**: Authentication middleware (`app/core/supabase.py::current_user_id`) must check:
  1. `Authorization: Bearer <token>` header (primary for API / active tab sessions).
  2. `access_token` HttpOnly cookie (fallback for browser restoration).
- **Session Tokens**: Login, registration, and refresh endpoints must set both `access_token` and `refresh_token` as `HttpOnly`, `SameSite=Lax`, `Secure` (in production) cookies, while also returning the session object in the response JSON.
- **Verification & Profile Caching**: `verify_access_token()` supports optional local `HS256` (`SUPABASE_JWT_SECRET`, enforcing strict `aud="authenticated"`, `iss` against `{SUPABASE_URL}/auth/v1` when set, `exp`, `sub`, and `role == "authenticated"`) or asymmetric JWKS verification and a bounded 30s GoTrue token cache; `require_active_profile()` uses a bounded 30s profile cache (`_PROFILE_CACHE`); and `GET /me` (`async def`) prefers local `asyncpg` pool queries before falling back to Supabase. Logout, password reset, and admin suspend/unsuspend/delete routes must call `clear_token_cache()` and `clear_profile_cache()`. Redis URLs logged during queue startup must be credential-redacted (`_redact_redis_url`).
- **Stdlib PKCE OAuth**: `AuthService.get_google_auth_url()` must generate RFC 7636 S256 PKCE pairs via `_generate_pkce_pair()` targeting `/auth/v1/authorize`, without coupling to private `supabase_auth` storage attributes.

### B. Generation Job Lifecycle State Machine (`chk_generation_job_lifecycle`)
- PostgreSQL table `public.generation_jobs` enforces strict lifecycle constraints:
  - Jobs that have started (`started_at IS NOT NULL`) **cannot** have status `rejected`. Terminal state must be `failed`, with `progress_percent BETWEEN 0 AND 99`.
  - Only jobs that were never picked up (`started_at IS NULL`) may have status `rejected` (`progress_percent = 0`).
- Internal completion/failure endpoints (`complete_job`, `report_fail`, `report_chat_complete` in `app/routes/internal.py`), conflict recovery branches (capping `progress_percent` at `0..99`), replacement helpers (`replace_map_graph`, `replace_node_branch` transitioning displaced pending jobs to `rejected` and running jobs to `failed`), and `cancel_job` must lock job rows `FOR UPDATE` inside transactions and strictly uphold this logic.
- `report_progress` in `app/routes/internal.py` checks terminal status / `RETURNING` row updates and returns `409 Conflict` when updating an already-terminal job so workers stop promptly.
- `cancel_job` issues best-effort ARQ `abort()` and intentionally retains empty drafts and Storage objects (`deleted_draft = False`) to eliminate unlocked storage-vs-edit deletion races; `DashboardPage.jsx` filters out empty inactive drafts.
- `generate`, `regenerate`, and branch regeneration routes catch `ActiveJobAlreadyExists` and translate duplicate concurrent job inserts to HTTP `409 Conflict`.

### C. Supabase Storage Cleanup & Column Correctness
- **Table Schema**: Table `public.seed_assets` defines the column as **`storage_key`** (type `TEXT`). Column `storage_path` does **not** exist.
- **Fail-Safe Cleanup & Vector Queue on Map Deletion**: In `DELETE /api/maps/{map_id}`, `delete_map_storage_files` must recursively paginate prefixes (`_list_storage_prefix_recursive`) and remove files in bucket `seed-assets` **before** executing `DELETE FROM public.mind_maps`; inside that DB transaction, persist `pending_vector_cleanups`, then best-effort enqueue Pinecone vector deletion.
- **No Orphaned Storage Objects**: If Supabase Storage prefix discovery or deletion fails, `delete_map_storage_files` must propagate the error and abort the route with `502 Bad Gateway`. The database row must never be deleted if storage cleanup fails.

### D. Multi-User Authorization & RLS
- All user-facing routes must enforce ownership check via `assert_map_owner(pool, map_id, uid)`.
- Supabase RLS policies on user tables and `search_maps` gate access with `is_active_account()` so suspended or deletion-pending accounts cannot read or mutate data via Data APIs.
- Users must never be able to inspect, mutate, or delete another user's mind maps or jobs.

### E. Snapshot Schema Alignment, Metadata & OCC Locks
- Database table `map_snapshots` stores graphs in `graph`, `nodes_snapshot`, and `edges_snapshot` JSONB columns with `version_no`. `create_map_snapshot` requires a valid `map_version` and raises on missing version instead of fabricating a silent fallback. Endpoints must compute and return `nodes_count` and `edges_count`.
- `GET /api/maps/{id}` returns `version` and `latest_job_*` metadata; `GET /api/maps/{id}/graph` reads version, nodes, and edges inside `conn.transaction(isolation="repeatable_read", readonly=True)`.
- Graph updates via `PUT`/`PATCH /api/maps/{id}/graph` (`BatchGraphUpdateRequest`, `MindMapService.batch_update_graph`) reject half-snapshots (`nodes` without `edges` or vice versa) and require non-null `expected_version` on wholesale snapshots (`422`), while preserving internal delta callers (such as `chat/routes.py`).
- `regenerate_full` and node-level regeneration (`app/services/branch_regen.py::prepare_locked_branch_regeneration`, shared by `maps/routes.py` and `mindmap_service.py`) must acquire `lock_map_for_mutation` **before** reading target/active jobs/nodes/edges, persist `base_map_version`, and inspect `('pdf', 'image', 'docx', 'pptx')` seed types. If versions diverge, reject with `409 Conflict` or `conflict_skipped`.
- `UpdateMap` (`PATCH /api/maps/{id}`) rejects unsupported `tags`/`theme` fields whether submitted alone or alongside updatable fields (`422`).
- Restoring a snapshot bumps `map_version` and returns `new_version` so clients can synchronize their OCC refs.

### F. Topological Edge Integrity, Root Protection & Multi-Parent DAG Branch Regen
- `POST /api/maps/{id}/edges`, `PATCH /api/maps/{id}/edges/{edge_id}`, `DELETE /api/maps/{id}/edges/{edge_id}`, and public `PUT`/`PATCH /api/maps/{id}/graph` (always running validation regardless of `validate_graph=False`) must acquire `lock_map_for_mutation`, verify same-map endpoint ownership, reject explicit `null` endpoints on `EdgeUpdate`/`BatchEdgeUpdateItem` (`422`), reject self-loops (`source_node_id == target_node_id`), run `check_edge_creates_cycle`, and run `validate_graph_structure` inside the transaction before commit so detaching a node's last parent returns `422 GraphValidationError`.
- Single-root invariants (`maps/graph_validator.py`, `maps/routes.py`, `chat/routes.py`, `internal.py::reconcile_root_node_types`): `create_node_route`, `update_node_route`, `delete_node_route`, and chat `delete_nodes` check structural zero-in-degree roots (`find_root_node_id` / `is_root_node`) alongside `node_type == 'root'`, blocking root deletion and preventing creation/promotion of a second `'root'` node while keeping legacy all-`'default'` graphs functional.
- `DELETE /api/maps/{id}/nodes/{node_id}` and `prepare_locked_branch_regeneration` / `replace_node_branch` use `get_removable_subtree_ids` so shared multi-parent diamond descendants (`preserved_descendant_ids`) and their downstream subtrees are included in worker `allowed_node_ids`, skipped during node insertion (with explicit branch-boundary `ValueError` checks), deduplicated against surviving retained edges, and checked with `validate_graph_structure`.

### G. Chat Action Proposals & Root Node Protection
- `POST /api/chat/actions/{message_id}/confirm` must reject empty/missing `proposed_action` payloads (`400`) before mutating DB state, and dismissals (`is_confirmed=False`) must execute via atomic conditional `UPDATE ... RETURNING id` returning `409 Conflict` on concurrent execution races.
- Action proposals confirming edits must take an automated safety snapshot (`create_map_snapshot`) before applying modifications.
- Proposals attempting to delete a root node (`node_type == 'root'`) must be rejected with HTTP 400.

### H. Admin Role Guard & Zero-Content-SELECT Boundary (S3-DB1, S3-BE1, S3-BE2, S3-BE3)
- All `/admin/*` routes must strictly depend on `require_admin_role()`. Any non-admin user must receive an immediate `403 Forbidden`.
- **Absolute Content Privacy**: Administrative queries and routes must **never** perform `SELECT` queries on content tables (`mind_maps`, `nodes`, `edges`, `chat_messages`, `agent_memories`). Admin usage metrics must read exclusively from the aggregate views (`admin_platform_summary_v`, `admin_daily_activity_v`, `admin_top_users_v`, `admin_job_breakdown_v`, `admin_user_directory_v`).
- **Audit Logging**: Every administrative action (suspension, unsuspension, deletion, config changes) must append an immutable record to `admin_audit_log` with actor ID, target user ID, action, and JSONB metadata.
- **Bounded Vector Cleanup Outside DB TX & Cache Invalidation**: `DELETE /admin/users/{user_id}` must commit/exit its short DB transaction before enqueueing and polling Redis for `delete_account_map_vectors` (`12 * 0.2s`), updating completion/retry state in a subsequent short transaction, and suspend/unsuspend/delete mutations must invalidate `_PROFILE_CACHE` and token caches (`clear_profile_cache`, `clear_token_cache`).

### I. Long-Term Memory Ownership Isolation & Proposal Hygiene (S3-DB2, S3-BE4)
- User-facing memory routes (`/memory`, `/memory/{id}`, `/memory/export`) must enforce strict user ownership (`user_id == current_user_id`). Users can only view, mutate, disable, or export their own memories, and `gdpr_export` must disclose that the export covers `agent_memories` records only (excluding maps, nodes, uploads, and chat transcripts).
- Internal worker memory proposals (`POST /internal/memory/propose`) must validate memory kinds (`preference`, `decision`, `fact`), perform normalized text deduplication, apply importance decay, and enforce the per-user memory ceiling (500 rows).

### J. Distributed Redis Rate Limiting & NFR-07 Fallback (S3-BE5)
- Rate limiting across generation, chat turns, and memory proposals must route through `app/services/rate_limiter.py`, which uses distributed Redis counters as the primary backend and automatically falls back (`NFR-07`) to its per-process in-memory sliding window when Redis raises an exception instead of failing with HTTP 503. Standalone in-memory-only limiters bypassing `rate_limiter.py` remain prohibited.

### K. Pipeline Dynamic Configuration (S3-BE8)
- Runtime pipeline flags (`ENABLE_TWO_PASS`, `RESEARCH_ENGINE`, `IMAGE_EXTRACTOR`, model selection) are stored in `public.pipeline_config` (`singleton`, `settings`).
- For route and payload details, keep [`./api.md`](./api.md) synchronized with router changes.
- Only admins may modify settings via `PATCH /admin/config`.
- Workers fetch settings via `GET /internal/config` without database connections.

### L. Deterministic Top-to-Bottom Tree Layout (`generator.py`)
- Mind map graph generation and incremental chat additions must lay out trees vertically:
  - Root placed at $y = 80.0$, level step $\Delta y = 200.0$.
  - Parents centered horizontally above children bounding intervals.
  - Newly added nodes placed at $\text{parent}.\text{pos\_y} + 200.0$ to the right of existing siblings with zero card collisions.
  - `regenerate_node` completion in `internal.py` defers `compute_branch_layout` until after the OCC version check and positions regenerated children relative to the persisted target node coordinate while avoiding collisions with retained nodes.

### M. Canonical Routing, Queries, Health & Export Safety
- Generation dispatches solely through `POST /api/maps/{id}/generate` (`quick-generate` is retired); node/snapshot routes must expose single `/api/...` paths without duplicate `/api/api/...` prefixes.
- List, detail, and search queries (`GET /api/maps`, `GET /api/maps/{id}`, `search_maps`) share a `LEFT JOIN LATERAL` projection filtering `job_type IN ('generate', 'regenerate_full', 'regenerate_node')` ordered active-first (`(status IN ('pending', 'running')) DESC, created_at DESC, id DESC`) and returning `latest_job_type` so `chat_turn` jobs never hijack generation routing; synchronous chat helpers (`save_message`, `get_paginated_history`, `confirm_proposed_action`) must be offloaded via `asyncio.to_thread`.
- Container `HEALTHCHECK` in `backend/Dockerfile` probes `/api/health/ready`.
- SVG exports (`export_service.py::build_full_graph_svg`) must validate hex color values and XML-escape rendered styling attributes.

---

## 3. Environment & Execution Specifics

- **Working Directory**: Always set location to `backend/` before running tests or linters:
  ```powershell
  Set-Location "backend"
  ```
- **Module Resolution**: The project relies on `app` being in `sys.path`. Running commands from the repo root will fail unless `PYTHONPATH=backend/app` is exported.
- **Ruff FastAPI Idiom**: FastAPI parameter defaults like `= Depends(...)`, `= Form(...)`, and `= File(...)` are valid and expected. Rule `B008` is explicitly ignored in `pyproject.toml`.

---

## 4. Verification Quality Checklist

Before finalizing any changes to `backend/`, execute all four quality gates:

```powershell
# 1. Formatting
python -m ruff format --check .

# 2. Linting (Must report 0 errors)
python -m ruff check .

# 3. Static Type Analysis (Must report 0 errors across app source files)
python -m mypy app

# 4. Unit Test Suite (Must report 100% passed)
python -m pytest tests/unit -q
```

