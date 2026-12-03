# Mind Map Generator — Backend API

FastAPI service powering the Mind Map Generator. Handles user authentication, database persistence via PostgreSQL / Supabase, seed file uploads via Supabase Storage, and generation job dispatching via Upstash Redis / ARQ.

---

## Architecture & Responsibilities

The backend acts as the central orchestrator and security boundary for the system:
- **Authentication & RBAC**: Dual-Defense architecture combining secure `HttpOnly` session cookies with in-memory Bearer token fallback, optional local JWT (`SUPABASE_JWT_SECRET` enforcing strict `aud`/`iss`/`sub`/`role` or JWKS) verification, bounded 30s token/profile caches invalidated on logout/reset/admin mutations, and stdlib S256 PKCE Google OAuth (`_generate_pkce_pair`). Includes strict role-based access control (`profiles.role` = `user` | `admin`) via `require_admin_role()` and `is_active_account()` RLS gating.
- **Admin Oversight & Zero Content Access**: Provides user governance (suspension/unsuspension/deletion releasing DB transactions before bounded ARQ polling for vector cleanup) and aggregate-only analytics. Strict privacy rule guarantees admins cannot read user mind maps, nodes, edges, chat threads, or memories. All actions log to `admin_audit_log`.
- **Long-Term Agent Memory**: Implements REST endpoints for managing `agent_memories` (global & map-scoped), enabling user sovereignty (edit, disable, delete), scoped GDPR JSON export (agent memories; excludes maps, nodes, uploads, and chat transcripts), and internal worker proposals with deduplication.
- **Data Persistence**: Direct asynchronous PostgreSQL access using `asyncpg` connection pools (`GET /me` local lookups, unified active-first `LEFT JOIN LATERAL` map listing/detail/search projections excluding `chat_turn` and exposing `latest_job_type`, `GET /api/maps/{id}` exposing `version` + `latest_job_*`, `GET /api/maps/{id}/graph` under `REPEATABLE READ` read-only snapshot isolation, and sync chat operations offloaded via `asyncio.to_thread`). Manages mind maps, nodes, edges, chat threads, version snapshots, agent memories, and background jobs.
- **Optimistic Concurrency Control (OCC) & Validation**: Map graph updates (`PATCH`/`PUT /api/maps/{id}/graph`) require non-null `expected_version` on wholesale snapshots and reject half-snapshots (`422`); full/node regenerations (`app/services/branch_regen.py::prepare_locked_branch_regeneration`) lock the map before reading graph/active-job state and persist `base_map_version`; `UpdateMap` (`PATCH /api/maps/{id}`) rejects unsupported `tags`/`theme` fields; duplicate concurrent generation/regeneration requests translate `ActiveJobAlreadyExists` to `409`; and snapshot creations/restores guarantee consistency across concurrent editors.
- **Topological Integrity & Layout**: Enforces single structural root invariants across generated and legacy all-`'default'` graphs, preserves shared multi-parent diamond descendants during branch deletions and regenerations (`preserved_descendant_ids` + `replace_node_branch` edge deduplication and `validate_graph_structure`), blocks self-loops, explicit `null` edge endpoints, and root deletions, validates full graph reachability on edge reconnections (`EdgeUpdate`), single-edge deletions, and public `/graph` writes (`validate_graph_structure`), computes deterministic Top-to-Bottom tree coordinates (`compute_branch_layout` anchored to persisted targets after OCC checks), and validates/escapes node colors in SVG exports (`build_full_graph_svg`).
- **Redis-Backed Distributed Rate Limiting**: Enforces sliding-window rate limits across multi-instance deployments for generation, chat, and memory proposals, falling back gracefully (`NFR-07`) to a per-process in-memory sliding window when Redis is unavailable.
- **Dynamic Runtime Pipeline Configuration**: Hot-toggles pipeline flags (`ENABLE_TWO_PASS`, `RESEARCH_ENGINE`, `IMAGE_EXTRACTOR`, model selection) via `/admin/config` and serves them to workers via `/internal/config`.
- **Storage & Queue Management**: Handles binary uploads (PDF, DOCX, PPTX, images, text) into the private Supabase Storage bucket `seed-assets` under `<user_id>/<map_id>/...`, paginates storage cleanup recursively (`_list_storage_prefix_recursive`) while aborting on discovery/deletion errors (`502`), records `pending_vector_cleanups`, publishes redacted-URL Redis/ARQ jobs, and supports safe server-side cancellation (`POST /api/maps/{id}/jobs/{job_id}/cancel` with best-effort ARQ `abort()`, returning `deleted_draft=false` so empty drafts stay safely intact and hidden on Dashboard).
- **Internal Callbacks**: Exposes token-protected `/internal/jobs/{job_id}/...` and `/internal/chat/{job_id}/complete` endpoints with `FOR UPDATE` locking and `chk_generation_job_lifecycle` enforcement (`409` on progress updates to terminal jobs, `progress_percent <= 99` on conflict failures, and `rejected (0)` vs `failed (<= 99)` on displaced jobs).

---

## Directory Structure

```text
backend/
├── app/
│   ├── main.py               # Application entrypoint & middleware configuration
│   ├── auth/                 # Authentication services, schemas, and password hashing
│   ├── chat/                 # Conversational assistant router & action proposal execution
│   ├── contracts/            # Wire contracts (GenerationRequest, FileRef, JobType)
│   ├── core/                 # Config (settings), Supabase admin client, security helpers
│   ├── maps/                 # Map CRUD, graph mutation, nodes/edges, DAG graph validator
│   ├── memories/             # Long-term agent memory CRUD, GDPR export, & worker proposal endpoints
│   ├── memory/               # Short-term sliding-window chat context, summary, & callback router
│   ├── routes/               # API routers (admin, auth, users, internal worker callbacks)
│   ├── services/             # ARQ queue, branch_regen, export_service, generator, mindmap_service, rate_limiter, runner, pipeline_config
│   ├── snapshots/            # Map snapshot versioning, history, and restore handlers
│   └── uploads/              # Multipart file ingestion and Supabase Storage cleanup
├── db/
│   ├── connection.py         # asyncpg pool lifecycle & transaction context helpers
│   ├── models.py             # Domain dataclasses for DB rows & records
│   └── repository.py         # Asyncpg query repository for maps, nodes, edges, jobs, snapshots
├── tests/
│   └── unit/                 # Pytest unit tests (auth constraints, contracts, graph, DAG regen, storage cleanup)
└── pyproject.toml            # Dependencies, Ruff, Mypy, and Pytest configuration
```

---

## Key Endpoints (Sprint 3 Complete)

### Authentication & Profiles
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/auth/signup`, `/auth/login`, `/auth/logout` | Session management with HttpOnly cookies & Bearer tokens (`signup` enforces email format/`<=254` chars and `>=8`-char upper/lower/digit/symbol password; `login` remains unrestricted for existing accounts). |
| `POST` | `/auth/reset-password` | Update password for recovery session, enforcing `>=8`-char upper/lower/digit/symbol policy (`400` before calling Supabase). |
| `GET` | `/auth/google`, `/auth/google/callback` | Google OAuth with PKCE verifier cookie persistence. |
| `GET` | `/me` | Hydrate profile and role (`user` / `admin`) for authenticated session. |

### Mind Maps & Canvas Operations
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/maps` | List user-owned mind maps with search and sorting. |
| `POST` | `/api/maps` | Create a draft or manual mind map (`title`). |
| `POST` | `/api/maps/{id}/generate` | Start graph synthesis from uploaded files, inline text, `seed_url`, and `purpose`. |
| `POST` | `/api/maps/{id}/regenerate` | Regenerate the full mind map graph from existing or updated seed inputs. |
| `GET` | `/api/maps/{id}` | Fetch map metadata (`version`, `latest_job_id`, `latest_job_status`, `latest_job_progress`, `latest_job_type`). |
| `PATCH` | `/api/maps/{id}` | Update map title, description, visibility, or viewport (rejects unsupported `tags`/`theme` with `422`). |
| `POST` | `/api/maps/{id}/generate` | Dispatch full-map generation job to worker (`409` on duplicate active job). |
| `POST` | `/api/maps/{id}/jobs/{job_id}/cancel` | Cancel an active job (`rejected`/`failed` + ARQ abort); retains draft safely (`deleted_draft=false`). |
| `GET` | `/api/maps/{id}/graph` | Fetch nodes, edges, and version under `REPEATABLE READ` read-only isolation. |
| `PATCH` | `/api/maps/{id}/graph` | Persist node positions & graph with `expected_version` OCC lock (`PUT`/`PATCH` always validate topology). |
| `POST` | `/api/maps/{id}/nodes` | Add concept node to map. |
| `PATCH`| `/api/maps/{id}/nodes/{node_id}` | Update node label/description. |
| `DELETE`| `/api/maps/{id}/nodes/{node_id}` | Delete node and clean up incident edges. |
| `POST` | `/api/maps/{id}/nodes/{node_id}/regenerate` | Dispatch partial branch regeneration. |
| `POST` | `/api/maps/{id}/edges` | Create edge connecting source and target nodes. |
| `PATCH`| `/api/maps/{id}/edges/{edge_id}` | Update edge label or route with cycle detection. |
| `DELETE`| `/api/maps/{id}/edges/{edge_id}` | Remove relationship edge. |
| `GET` | `/api/maps/{id}/snapshots` | List version snapshots with node/edge counts. |
| `POST` | `/api/maps/{id}/snapshots` | Create manual map snapshot. |
| `POST` | `/api/maps/{id}/snapshots/{snapshot_id}/restore` | Rollback map graph to previous version snapshot. |
| `POST` | `/api/maps/{id}/export` | Convert client-generated SVG/Markdown/graph exports into PDF or other target formats. |
| `GET` | `/api/maps/{id}/jobs` | List synthesis, regeneration, and chat jobs for a map. |
| `GET` | `/api/maps/{id}/jobs/{job_id}` | Poll job progress, status, and error details. |
| `POST` | `/api/maps/{id}/jobs/{job_id}/cancel` | Cancel an in-progress generation or regeneration job. |
| `GET` | `/api/maps/{id}/nodes/{node_id}/comments` | List collaborative comments attached to a node. |
| `POST` | `/api/maps/{id}/nodes/{node_id}/comments` | Add a comment to a node. |
| `GET` | `/api/maps/{id}/chat` | Fetch conversation history for map assistant. |
| `POST` | `/api/chat/messages` | Send query or refinement instruction to the conversational assistant. |
| `POST` | `/api/chat/actions/{message_id}/confirm` | Confirm (`is_confirmed=true`) or atomically dismiss (`is_confirmed=false`) a proposed chat action (`400` on empty proposal, `409` on race). |

### Long-Term Agent Memory
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/memory` | List user memories (optional `?map_id=...` filter, paginated). |
| `PATCH`| `/memory/{id}` | Edit memory content or toggle active/disabled state. |
| `DELETE`| `/memory/{id}` | Permanently delete memory row. |
| `GET` | `/memory/export` | Download full GDPR JSON export of user memories. |
| `POST` | `/internal/memory/propose` | Internal worker proposal endpoint (validation, dedup, decay). |
| `GET` | `/internal/memory/top` | Retrieve top-$k$ relevant memories for generation context. |

### Admin Oversight & Governance (`require_admin_role`)
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/admin/users` | Paginated list of platform users (metadata only, zero user content). |
| `POST` | `/admin/users/{user_id}/suspend` | Suspend user account and log action to `admin_audit_log`. |
| `POST` | `/admin/users/{user_id}/unsuspend` | Restore user account access. |
| `DELETE`| `/admin/users/{user_id}` | Cascade-delete user account and clean up storage files. |
| `GET` | `/admin/stats` | Aggregate metrics (generation count, latency, failure rate). |
| `GET` | `/admin/dashboard` | Composite admin dashboard payload from privacy-safe aggregate views. |
| `GET` | `/admin/audit-log` | Chronological administrative audit log with JSONB details. |
| `GET` | `/admin/config` | Read runtime pipeline configuration (`public.pipeline_config`). |
| `PATCH` | `/admin/config` | Update runtime pipeline configuration (`public.pipeline_config`). |
| `GET` | `/internal/config` | Internal worker endpoint to fetch active pipeline settings. |
| `GET` | `/api/health` | Liveness probe endpoint. |
| `GET` | `/api/health/ready` | Readiness probe checking PostgreSQL and Redis connectivity. |

For full request/response schemas and `/internal/*` worker callback contracts, see [`backend/api.md`](./api.md).

---

## Getting Started

### 1. Prerequisites
- Python 3.12+
- Access to Supabase PostgreSQL and Supabase Storage bucket (`seed-assets`)
- Upstash Redis instance (for background job queue)

### 2. Environment Configuration
Copy `.env.example` to `.env` in the `backend/` directory:
```bash
cp .env.example .env
```
Ensure the following variables are configured:
```ini
DATABASE_URL=postgresql://postgres:...@...pooler.supabase.com:6543/postgres
SUPABASE_URL=https://<your-project>.supabase.co
SUPABASE_ANON_KEY=eyJ...
SUPABASE_SERVICE_ROLE_KEY=eyJ...
REDIS_URL=rediss://default:...@...upstash.io:6379
INTERNAL_SERVICE_KEY=your-worker-callback-secret
# Optional: enable local HS256 JWT verification instead of JWKS/GoTrue roundtrips
SUPABASE_JWT_SECRET=your-supabase-jwt-secret
```

### 3. Running the Server

Using `uv`:
```bash
uv sync
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Or using standard Python virtual environment:
```bash
python -m venv .venv
source .venv/bin/activate       # On Windows: .venv\Scripts\activate
pip install -e .
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

- API Base: `http://localhost:8000`
- Interactive OpenAPI Docs: `http://localhost:8000/docs`
- Liveness / Readiness Checks: `http://localhost:8000/api/health` and `http://localhost:8000/api/health/ready` (`Dockerfile` `HEALTHCHECK`)

---

## Quality & Testing Commands

All quality gates must pass before submitting changes:

```bash
# 1. Format check
python -m ruff format --check .

# 2. Linter check
python -m ruff check .

# 3. Static type analysis
python -m mypy app

# 4. Unit test suite
python -m pytest tests/unit -q
```
