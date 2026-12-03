# Mind Map Generator — Backend API Reference (`backend/api.md`)

Authoritative REST and Internal Callback API specification for the FastAPI backend (`backend/app/main.py`).

Companion docs:
- [`architecture.md`](./architecture.md) — Request flows, job lifecycle state machine, compensating transactions, and layout engine.
- [`../llm/api.md`](../llm/api.md) — Redis/ARQ wire contracts (`GenerationRequest`, `GenerationResult`, `ChatTurnRequest`, `ChatCompleteCallback`).
- Interactive OpenAPI UI when running locally: `http://localhost:8000/docs`.

---

## 1. Authentication & Security Model

- **Dual-Defense User Auth**: User endpoints accept either:
  - `Authorization: Bearer <access_token>` header, **or**
  - `access_token` `HttpOnly` cookie (with `refresh_token` `HttpOnly` cookie for `/auth/refresh`).
- **Admin Role Guard**: All `/api/admin/*` (and `/admin/*`) endpoints enforce `require_admin_role()` (`profiles.role == 'admin'`, non-suspended). Admins are blocked (`403`) from user memory endpoints and have zero read access to user content tables.
- **Worker Callback Auth**: Job callbacks (`/internal/jobs/{job_id}/*`, `/internal/chat/{job_id}/complete`) authenticate with the per-job single-use Bearer token (`callback_token_hash = sha256(token)`).
- **Internal Service Key**: Worker memory and pipeline configuration endpoints (`/internal/memory/*`, `/internal/config`) validate `X-Internal-Service-Key` against `INTERNAL_SERVICE_KEY` (or `PIPELINE_CONFIG_SERVICE_KEY` for `/internal/config`).
- **Rate Limiting**: Distributed Redis sliding-window counters (`services/rate_limiter.py`) with per-process in-memory fallback (`NFR-07`) enforce quotas on generation, export, chat, and memory proposals, returning `HTTP 429` with `Retry-After`.

---

## 2. Health & Root Endpoints

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/` , `/app` | Public | Basic service greeting (`{"message": "Welcome to Mind Map Generator API"}`). |
| `GET` | `/api/health` | Public | Liveness probe returning `status`, `service`, and `db_connected`. |
| `GET` | `/api/health/ready` | Public | Readiness probe verifying live PostgreSQL (`SELECT 1`) and Redis (`PING`) connectivity (`200` when ready, `503` otherwise). |

---

## 3. Authentication & Profile Endpoints

Routers mounted at both `/api/auth/*` and `/auth/*` (`routes/auth.py`), and `/api/users/me` + `/me` (`routes/users.py`).

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `POST` | `/api/auth/signup` | Public | Register user with `{email, password, name?}`. Trims/validates email (`<= 254` chars, `[^\s@]+@[^\s@]+\.[^\s@]+`) and password strength (`>= 8` chars, upper, lower, digit, symbol) returning `400` before calling Supabase Auth; returns `email_confirmation_required`. |
| `POST` | `/api/auth/login` | Public | Sign in with `{email, password}` (does not enforce new-password complexity on existing accounts). Sets `access_token` and `refresh_token` `HttpOnly` cookies and returns session tokens + user role. |
| `GET` | `/api/auth/google` | Public | Generates Google OAuth URL with RFC 7636 S256 PKCE (`code_verifier`, `code_challenge`), setting `oauth_code_verifier` cookie. Optional `?redirect_to=`. |
| `GET` | `/api/auth/callback` | Public | Redirects browser OAuth callback (`?code=...`) safely to `${FRONTEND_URL}/auth/callback` (open-redirect validated). |
| `POST` | `/api/auth/google/callback` | Public | Exchanges `{code, code_verifier?}` (falling back to `oauth_code_verifier` cookie) for session tokens and sets `HttpOnly` cookies. |
| `POST` | `/api/auth/forgot-password` | Public | Sends password reset email (`{email, redirect_to?}`). |
| `POST` | `/api/auth/reset-password` | User | Updates password (`{new_password}`) for authenticated recovery token, enforcing password strength (`>= 8` chars, upper, lower, digit, symbol; `400` on weak password), and clears token cache. |
| `POST` | `/api/auth/refresh` | Cookie / Body | Refreshes session using `{refresh_token}` or `refresh_token` cookie; updates `HttpOnly` cookies. |
| `POST` | `/api/auth/logout` | Optional | Clears token cache and deletes `access_token` and `refresh_token` cookies. |
| `GET` | `/me` , `/api/users/me` | User | Returns `{id, email, profile}` preferring local `asyncpg` lookup with Supabase fallback. |

---

## 4. Mind Maps, Generation & Jobs

All endpoints require user authentication and enforce map ownership (`assert_map_owner`).

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/maps` | Create blank map (`{title}`). Returns `201`. |
| `GET` | `/api/maps` | List owned maps with optional `?q=`, `?limit=20`, `?offset=0`, `?sort=updated_at_desc`. Projects `latest_job_id`, `latest_job_status`, `latest_job_progress`, `latest_job_type` (`generate`, `regenerate_full`, `regenerate_node`). |
| `GET` | `/api/maps/{map_id}` | Fetch map metadata including `version` and `latest_job_*`. |
| `PATCH` | `/api/maps/{map_id}` | Update `title`, `description`, `is_public`, `view_x`, `view_y`, `view_zoom` (supports optional `expected_version`/`version` OCC; rejects `tags`/`theme` with `422`). |
| `DELETE` | `/api/maps/{map_id}` | Deletes Supabase Storage objects under `seed-assets` first (aborts with `502` on failure), records `pending_vector_cleanups`, deletes map row, and enqueues Pinecone vector cleanup. |
| `GET` | `/api/maps/{map_id}/export` | Export full layout as `?format=png\|pdf\|svg`, `?scale=1.0..4.0` (default `2.0`), `?theme=light\|dark`. Uses `ExportConversionAdapter` for PNG/PDF (`502` if converter unavailable). |
| `POST` | `/api/maps/{map_id}/generate` | Multipart form (`topic`, `ideas`, `detail_level`, `purpose=general\|study\|research`, `seed_url`, `file`/`files`). Validates magic bytes (`<=25 MB`, DOCX/PPTX `<=20 MB`) and public URL (SSRF check), uploads to Storage, enqueues ARQ job (`202`, or `409` on active job). |
| `POST` | `/api/maps/{map_id}/regenerate` | Full-map regeneration (`{instruction, detail_level?}`) under `lock_map_for_mutation` + `base_map_version`. Returns `202` (or `409` if active job exists). |
| `POST` | `/api/maps/{map_id}/nodes/{node_id}/regenerate` | Partial branch regeneration (`{instruction?, detail_level?}`) locking map, capturing `branch_context` (`preserved_descendant_ids`), creating pre-regen snapshot, and enqueuing `regenerate_node_task` (`202`). Alias: `POST /api/nodes/{node_id}/regenerate`. |
| `GET` | `/api/maps/{map_id}/jobs/latest` | Latest generation/regeneration job for the map. |
| `GET` | `/api/maps/{map_id}/jobs/{job_id}` | Poll specific job status/progress. Alias: `GET /api/jobs/{job_id}`. |
| `POST` | `/api/maps/{map_id}/jobs/{job_id}/cancel` | Cancel active job (`status='rejected'` if `started_at IS NULL`, else `'failed'` with `progress<=99`), issues ARQ `abort()`, and safely retains draft/storage (`deleted_draft=false`). |

---

## 5. Graph, Nodes, Edges, Comments & Snapshots

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/maps/{map_id}/graph` | Reads `{version, nodes, edges}` inside a `REPEATABLE READ` read-only transaction. |
| `PUT`, `PATCH` | `/api/maps/{map_id}/graph` | Persist graph (`nodes`, `edges`, `expected_version`). Wholesale public sync requires `expected_version` (`422` on half-snapshots) and always enforces `validate_graph_structure`. Alias: `POST /api/maps/{map_id}/graph/batch`. |
| `POST` | `/api/maps/{map_id}/graph/validate` | Dry-run topological validation (`DR-01`..`DR-04`, single root, acyclic, reachable). |
| `POST` | `/api/maps/{map_id}/nodes` | Create node (`201`); blocks adding a second `root` node (`422`). |
| `GET` | `/api/maps/{map_id}/nodes` | List nodes on map. |
| `GET` | `/api/maps/{map_id}/nodes/{node_id}` | Get single node. |
| `PATCH` | `/api/maps/{map_id}/nodes/{node_id}` | Update node properties; guards against invalid root promotion/demotion. |
| `DELETE` | `/api/maps/{map_id}/nodes/{node_id}` | Cascade-delete branch while protecting structural root (`400`/`422`) and preserving shared diamond descendants (`get_removable_subtree_ids`). |
| `GET` | `/api/maps/{map_id}/nodes/{node_id}/branch` | Retrieve isolated branch subgraph (`nodes`, `edges`, `descendant_ids`, `parent_edge`). |
| `POST` | `/api/maps/{map_id}/edges` | Create directed edge (`201`) under map lock; blocks self-loops and cycles (`422`). |
| `GET` | `/api/maps/{map_id}/edges` | List edges on map. |
| `GET` | `/api/maps/{map_id}/edges/{edge_id}` | Get single edge. |
| `PATCH` | `/api/maps/{map_id}/edges/{edge_id}` | Update edge label or endpoints under map lock; rejects `null` endpoints, cycles, or orphaned subgraphs (`422`). |
| `DELETE` | `/api/maps/{map_id}/edges/{edge_id}` | Delete edge under map lock; validates remaining graph reachability (`422` if disconnecting nodes). |
| `POST`, `GET` | `/api/maps/{map_id}/nodes/{node_id}/comments` | Create (`201`) or list comments on a node. |
| `PATCH`, `DELETE` | `/api/maps/{map_id}/nodes/{node_id}/comments/{comment_id}` | Update (`content`, `status`) or delete (`204`) a node comment. |
| `POST`, `GET` | `/api/maps/{map_id}/snapshots` | Create manual immutable snapshot (`201`) or list snapshots with `nodes_count`, `edges_count`, `version_number`. |
| `GET`, `DELETE` | `/api/maps/{map_id}/snapshots/{snapshot_id}` | Retrieve full snapshot payload or delete snapshot. |
| `POST` | `/maps/{map_id}/snapshots/{identifier}/restore` | Restore snapshot by UUID or `version_number`, reconciling nodes/edges non-destructively and returning `new_version`. Aliases: `POST /api/maps/{map_id}/snapshots/{identifier}/restore`, `POST /api/snapshots/{snapshot_id}/restore`. |

---

## 6. Conversational Assistant & Memory Endpoints

### Chat (`chat/routes.py`, `maps/routes.py`)
| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/maps/{map_id}/chat` | Retrieve chat messages for the map thread. |
| `POST` | `/api/chat/messages` | Persist user turn (`{map_id, content, proposed_action?, target_node_id?}`), build memory context, and enqueue `chat_turn_task` (`202`, rate-limited). |
| `GET` | `/api/chat/history/{map_id}` | Paginated chat history with parsed `proposed_action` and `metadata`. |
| `POST` | `/api/chat/actions/{message_id}/confirm` | Confirm (`is_confirmed=true`, takes pre-edit snapshot and applies graph delta) or atomically dismiss (`is_confirmed=false`, `409` on concurrent race) a proposed action (`400` if empty). |

### Long-Term Agent Memory (`memories/routes.py`, mounted at `/api/memory`, `/memory`, `/api/memories`, `/memories`)
| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/memory` | List memories (`?map_id=`, `?is_active=`, `?include_global=true`, `?limit=50`, `?offset=0`). Forbidden (`403`) for admins. |
| `GET` | `/api/memory/export` | GDPR Article 15/20 JSON export of user's `agent_memories` records. |
| `GET` | `/api/memory/{memory_id}` | Get single owned memory (`404` if not found/owned). |
| `PATCH` | `/api/memory/{memory_id}` | Update `content`, `is_active`, `kind`, `memory_type`, or `importance` (`409` on duplicate active content). |
| `DELETE` | `/api/memory/{memory_id}` | Hard-delete memory row. |

### Short-Term Memory Helpers (`memory/routes.py`, mounted at `/api/memory/*`)
| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/memory/context` | Assemble token-budgeted short-term context for `?map_id=`. |
| `POST` | `/api/memory/callback` | Store rolling summary from authenticated job callback. |
| `GET` | `/api/memory/summary/{map_id}` | Retrieve rolling chat summary for a map. |
| `POST` | `/api/memory/propose` | Deprecated (`410 Gone` — worker proposals use `/internal/memory/propose`). |

---

## 7. Admin Oversight & Governance (`routes/admin.py`)

Mounted at `/api/admin/*` and `/admin/*`. All routes require `require_admin_role()`.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/admin/dashboard` | Admin status overview and summary counts. |
| `GET` | `/api/admin/users` | Paginated user directory (`?limit=`, `?offset=`), metadata only (no user content). |
| `GET` | `/api/admin/users/{user_id}` | User profile and aggregate map/job counts (no content titles/nodes). |
| `POST` | `/api/admin/users/{user_id}/suspend` | Suspend user, clear token/profile caches, and log to `admin_audit_log`. |
| `POST` | `/api/admin/users/{user_id}/unsuspend` | Unsuspend user, clear caches, and log to `admin_audit_log`. |
| `DELETE` | `/api/admin/users/{user_id}` | Delete Supabase Storage files, record `account_deletion_requests` + `pending_vector_cleanups`, delete user account, clear caches, and dispatch/poll `delete_account_map_vectors`. |
| `GET` | `/api/admin/stats` | Aggregate platform analytics from `admin_active_users`, `admin_generation_counts`, `admin_generation_failure_rates`, `admin_job_error_categories`, and `admin_performance_latencies`. |
| `GET` | `/api/admin/audit-log` | Chronological `admin_audit_log` entries (`?limit=`, `?offset=`). |
| `GET` | `/api/admin/config` | Effective `PipelineConfig` merged from env defaults and `public.pipeline_config`. |
| `PATCH` | `/api/admin/config` | Update `PipelineConfigPatch` overrides (`enable_two_pass`, `research_engine`, `image_extractor`, `prompt_template_version`, `llm_provider`, `llm_model`, `temperature`, `max_output_tokens`, `langsmith_tracing`) and audit-log changes. |

---

## 8. Internal Worker Endpoints (`routes/internal.py`, `memories/routes.py`)

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/internal/jobs/{job_id}` | Callback Token or Owner | Pre-flight terminal check returning `status`, `already_terminal`, `receipt_id`. |
| `POST` | `/internal/jobs/{job_id}/progress` | Callback Token | Monotonic progress update (`0..99`, returns `409` if job is already terminal). |
| `POST` | `/internal/jobs/{job_id}/complete` | Callback Token | Persist generated/regenerated graph (`compute_layout` / `compute_branch_layout`), seed assets, and chat summary (`409` on lifecycle conflict, idempotent `200` if already completed). |
| `POST` | `/internal/jobs/{job_id}/fail` | Callback Token | Record `failed` (`progress<=99`) or `rejected` (`started_at IS NULL`, `progress=0`) state (`409` if already completed). |
| `POST` | `/internal/chat/{job_id}/complete` | Callback Token | Persist assistant reply, `proposed_action`, citations metadata, and rolling chat summary. |
| `GET` | `/internal/memory` | `X-Internal-Service-Key` + `X-Internal-Job-ID` + Callback Token | Fetch active user/map memories for worker prompt injection (`/api/internal/memory` alias). |
| `POST` | `/internal/memory/propose` | `X-Internal-Service-Key` + `X-Internal-Job-ID` + Callback Token | Validate, deduplicate (exact + Jaccard $\ge 0.80$), rate-limit, and store extracted memory (`201` created, `200` deduplicated/limit). |
| `GET` | `/internal/config` | `X-Internal-Service-Key` (`PIPELINE_CONFIG_SERVICE_KEY` or `INTERNAL_SERVICE_KEY`) | Return active non-secret pipeline flags, LLM config, and prompt template version (`/api/internal/config` alias). |
