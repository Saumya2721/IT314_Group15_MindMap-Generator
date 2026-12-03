# Supabase — Mind Map Generator (Group 15, IT314)

Database, Auth and Storage setup for the FastAPI backend (`backend/`) and the
LLM worker (`llm/`). The backend is the only component that talks to the
database. The LLM worker has no database access: it gets jobs from Redis,
downloads seed files through signed Storage URLs, stores vectors in Pinecone,
and reports results to the backend over authenticated HTTP callbacks.

```
supabase/
├── api.md               Database RPC, view, RLS, and Storage contract reference
├── config.toml          Local Supabase CLI config (no secrets; env() references only)
├── migrations/          25 sequential migrations applied in filename order by `supabase db reset` / `supabase db push`
│   ├── 20260930000000_init_schema.sql                       v3 schema (users, maps, chat, jobs, seeds, nodes, edges, embeddings, RLS)
│   ├── 20260930000100_storage_seed_assets.sql               private "seed-assets" bucket
│   ├── 20261014000000_upgrade_profiles_rls.sql              users -> profiles, narrow RLS + column grants
│   ├── 20261014000100_align_backend_db_contract.sql         callback_token_hash, pinecone_vector_id
│   ├── 20261015000000_sync_with_backend_contract.sql        alignment with backend contract (TEXT job status, 25 MB bucket, indexes)
│   ├── 20261016000000_add_chat_proposed_action.sql          chat_messages proposed_action support
│   ├── 20261107000000 .. 20261114000500 (S2 migrations)     versions, comments, chat_turn jobs, trgm search, snapshots, search_maps RPC
│   ├── 20261120000000_s3_db1_admin_schema.sql               Sprint 3: profiles.role ('user'|'admin'), admin_audit_log
│   ├── 20261120000100_s3_db2_agent_memories.sql             Sprint 3: agent_memories table, RLS, cascade delete
│   ├── 20261121000000_s3_db3_admin_analytics_views.sql      Sprint 3: aggregate-only admin views (no content access)
│   ├── 20261122000000_s3_db3_seed_asset_types.sql           Sprint 3: widen asset_type to include docx, pptx, url
│   ├── 20261122000100_s3_be8_pipeline_config.sql            Sprint 3: public.pipeline_config table
│   ├── 20261123000000_runtime_contract_repairs.sql          Sprint 3: runtime contract repairs & OCC version checks
│   └── 20261130000000_s3_audit_part1_integrity_and_rls.sql  Part 1 audit: active-account RLS, pending_vector_cleanups, seed-assets MIME types
├── manual/
│   └── drop_legacy_pgvector_column.sql   OPTIONAL, DESTRUCTIVE, never run by the CLI
├── tests/database/      14 pgTAP test suites, run with `supabase test db`
│   ├── 01_schema_integrity.test.sql
│   ├── 02_row_level_security.test.sql
│   ├── 03_backend_contract.test.sql      replays the backend's real SQL statements
│   ├── 04 .. 13                         Sprint 2/3 feature, search_maps, admin, memory, repairs tests
│   └── 14_part1_integrity_and_rls.test.sql  active-account RLS, search_maps, vector queue, DOCX/PPTX bucket MIMEs
└── seed.sql             Local seed (intentionally empty)
```

## Data model

```
auth.users (Supabase Auth: email/password, Google, JWTs, sessions)
   │ same UUID, ON DELETE CASCADE (trigger on_auth_user_created creates the row)
public.profiles (id, name, role ['user'|'admin'], suspended_at)
   │
public.mind_maps.user_id   <- the only place ownership is stored
   ├── chat_threads (1 per map) ── chat_messages
   ├── generation_jobs ── seed_assets      (files live in Storage: seed-assets/<user_id>/<map_id>/<job_id>/<n>_<file>)
   ├── nodes ── edges                      (parent/child = directed edge source -> target; root = node with no incoming edge)
   ├── node_comments                       (collaborative / owner comments attached to nodes)
   ├── map_snapshots                       (versioned JSONB graph snapshots for history & rollback)
   ├── map_comment_collaborators           (collaborator access grants for node commenting)
   └── embeddings                          (chunk text + Pinecone vector id; vectors live in Pinecone)

public.agent_memories (id, user_id, map_id, kind, content, importance, last_accessed_at, disabled_at)
   └── owned by user_id; RLS restricts access to owner; admin has zero SELECT access.

public.admin_audit_log (id, actor_id, target_user_id, action, metadata, created_at)
   └── immutable audit log tracking all administrative mutations.

public.pipeline_config (singleton, settings, updated_at, updated_by)
   └── singleton dynamic runtime pipeline settings JSONB (ENABLE_TWO_PASS, RESEARCH_ENGINE, IMAGE_EXTRACTOR, MODEL).

public.account_deletion_requests & public.pending_vector_cleanups
   └── auditable account deletion tombstones and retryable Pinecone vector cleanup queue.

Views: `admin_platform_summary_v`, `admin_daily_activity_v`, `admin_top_users_v`, `admin_job_breakdown_v`, `admin_user_directory_v`, `agent_memories_gdpr_export`.
```

Triggers enforce what foreign keys cannot: every node, edge, job and embedding
references rows **of the same map**. A map's owner can never change. A
generation job follows a strict lifecycle (`pending -> running -> completed | failed`,
or `pending -> rejected`), and only one full-map job can be active per map.

### Who can access what

| Caller | How it connects | RLS |
|---|---|---|
| FastAPI backend | `DATABASE_URL` (asyncpg, `postgres` role) and `SUPABASE_SERVICE_ROLE_KEY` (Storage, auth verification fallback) | Bypassed. The backend checks ownership itself (`assert_map_owner`). |
| Logged-in user via Supabase Data API (`authenticated`) | anon key + user JWT | Own profile, own maps/nodes/edges (read-write), own chat, jobs, seed assets and embeddings (read-only). Never `callback_token_hash`. Can only read their own `seed-assets/<user_id>/` files. |
| Anonymous (`anon`) | anon key | Only maps marked `is_public`, plus their nodes and edges (read-only). |
| LLM worker | none | No database access. |

## What the new migration (20261015000000) changes and why

Every change is driven by the current backend/LLM code. **No table, column or row is dropped.**

| Change | Why (code reference) |
|---|---|
| `generation_jobs.status` `varchar(20)` -> `text` | `routes/internal.py` `report_fail()` uses `$2` both as the new status and in `CASE WHEN $2 = 'rejected'`. With asyncpg, Postgres inferred `varchar` and `text` for the same parameter and refused the statement (`42P08`). **Every worker failure callback returned 500**, and the job stayed `running`, so that map was stuck with "Generation already in progress" (409). The CHECK constraint still limits the column to the five allowed values. |
| `seed-assets` bucket limit 20 MB -> **25 MB**, MIME list = PDF/PNG/JPEG/WEBP, private | `uploads/service.py` accepts up to 25 MB (`MAX_FILE_BYTES`) and only the types `sniff_mime()` returns. Files of 20–25 MB were failing with 502. |
| Storage: only `seed_assets_storage_select_own` (read your own folder) | Uploads and deletes are done by the backend with the service role. |
| `callback_token_hash` hidden from API users (column-level `GRANT SELECT`) | The column is backend-only, used to authenticate worker callbacks. Owners can still read job status and progress. |
| Dropped the `public.match_embeddings()` RPC and its HNSW index | Retrieval moved to Pinecone. `repository.hybrid_retrieve()` raises `NotImplementedError`, so nothing called the function, and it was an unnecessary public endpoint. |
| Added `idx_embeddings_pinecone_vector_id` | Matches `backend/db/schema.sql`. |
| Added `idx_mind_maps_user_id_updated`, `idx_generation_jobs_map_id_created` (replaces `idx_generation_jobs_map_id`), `idx_generation_jobs_triggered_by_message_id` | Serve `GET /api/maps` (`ORDER BY updated_at DESC`), the latest-job and active-job lookups, and the one unindexed foreign key. |
| `SET search_path = ''` on all trigger functions | Supabase security advisor (`function_search_path_mutable`). The function bodies are unchanged. |
| Renamed `users_pkey`/`users_id_fkey` -> `profiles_pkey`/`profiles_id_fkey` | Left over from the `users` -> `profiles` rename. Names now match `backend/db/schema.sql`. |

The deprecated column `public.embeddings.embedding` (pgvector) is **kept**,
because it may hold data in an existing project. The backend never touches it.
`manual/drop_legacy_pgvector_column.sql` removes it when you choose to. That
script refuses to run while any row still holds a vector, unless you
explicitly opt in.

## Applying the migrations

First check which case you are in: `supabase link --project-ref <ref>` and then
`supabase migration list`.

**Take a backup before touching a populated database:**
`supabase db dump --linked -f backup.sql`, or Dashboard -> Database -> Backups.

1. **New / empty project.** Run `supabase db push`. All 5 migrations run in order.
2. **Project already built from these migrations** (`migration list` shows the four 2026-09-30 / 2026-10-14 versions as applied remotely). Run `supabase db push`. Only `20261015000000` is applied. It preserves existing data.
3. **Project built by pasting `backend/db/schema.sql` (or other SQL) into the SQL Editor.** The tables exist but `migration list` shows no remote versions. Do **not** push directly, because the first migration would fail on existing tables. Mark the old versions as applied, then push:
   ```bash
   supabase migration repair --status applied 20260930000000 20260930000100 20261014000000 20261014000100
   supabase db push
   ```
   The new migration was tested on a database built from `backend/db/schema.sql` and reaches the same final schema.

Local development: `supabase start` (or `supabase db reset` to rebuild from migrations and `seed.sql`).

## Tests

```bash
supabase start          # or have a linked/local database running
supabase test db        # runs tests/database/*.sql with pgTAP
```

* `01_schema_integrity`: every column the backend uses, types, indexes, bucket config, integrity triggers, lifecycle CHECKs, cascades.
* `02_row_level_security`: owner, other user and anonymous access, column privileges, Storage folder isolation.
* `03_backend_contract`: the backend's SQL copied verbatim and `PREPARE`d with untyped parameters, as asyncpg does. It runs a full generate -> regenerate -> failures -> delete flow.
* `10_agent_memories`: RLS isolation, user-only access, cascade deletions, and admin zero-SELECT policy on memories.
* `11_admin_audit_log`: verification of role permissions, admin audit log inserts, and aggregate analytics views.
* `13_runtime_contract_repairs`: runtime repairs, asset types (docx/pptx/url), and memory timestamps.
* `14_part1_integrity_and_rls`: active-account `is_active_account()` RLS gating on user tables & `search_maps()`, `pending_vector_cleanups` constraints, and `.docx`/`.pptx` bucket MIME alignment.

## Environment variables (set in `backend/.env`, never committed)

| Variable | Where to find it |
|---|---|
| `SUPABASE_URL` | Dashboard -> Project Settings -> Data API (Project URL) |
| `SUPABASE_ANON_KEY` | Dashboard -> Project Settings -> API Keys (publishable / anon) |
| `SUPABASE_SERVICE_ROLE_KEY` | Dashboard -> Project Settings -> API Keys (secret / service_role). Server only. |
| `DATABASE_URL` | Dashboard -> Connect. Use the Session pooler or a direct connection. The Transaction pooler also works, because the backend sets `statement_cache_size=0`. |

The LLM worker needs **no** database credentials. `DATABASE_URL` in `llm/.env` is unused.
It only reads `SUPABASE_URL` (optional) to allow-list the Storage host for signed URLs.

For local CLI Google sign-in only: `SUPABASE_AUTH_EXTERNAL_GOOGLE_CLIENT_ID` and `SUPABASE_AUTH_EXTERNAL_GOOGLE_SECRET` (see `config.toml`).

## Dashboard settings (hosted project, not covered by migrations)

* **Authentication -> URL Configuration:** set Site URL to your frontend's URL. Add `<frontend>/auth/callback` (Google) and `<frontend>/reset-password` (password reset) to Redirect URLs.
* **Authentication -> Providers -> Google:** enable it and add the client ID and secret (FR-03).
* **Authentication -> Providers -> Email:** "Confirm email" is your choice. The backend reports `email_confirmation_required` either way.
* Storage bucket, RLS, policies and grants are all created by the migrations. No manual steps.
* Realtime is not required: the frontend polls `GET /api/maps/{id}/jobs/{job_id}`.

## Issues outside `supabase/` (tracking status)

All five original cross-repo schema/backend/LLM alignment notes have now been resolved:

1. **`backend/db/schema.sql` parity (Resolved):** Updated `generation_jobs.status` from `VARCHAR(20)` to `TEXT` and synced missing indexes, column grants, `seed-assets` 25 MB / DOCX+PPTX bucket settings, `pending_vector_cleanups`, `_active_account` restrictive policies, and `search_maps`. (`supabase db push` / `supabase db reset` remains canonical for deployments.)
2. **Duplicate edges from the LLM (Resolved):** Added `_resolve_unique_edges` in `llm/mindmap_llm/validation/schema.py` (used by both `resolve_to_records` and `resolve_branch_to_records`) to deduplicate `(source_node_id, target_node_id, label)` triples before Postgres `uq_edges_source_target_label`, alongside retained-edge deduplication in `backend/db/repository.py::replace_node_branch`.
3. **`node_type` length bound in LLM draft schema (Resolved):** Added `min_length=1, max_length=50` on `_DraftNode.node_type` in `llm/mindmap_llm/validation/schema.py` to match `nodes.node_type VARCHAR(50)`.
4. **Storage files cleanup on map deletion (Resolved):** Implemented via `delete_map_storage_files` in `backend/app/uploads/service.py` (recursive pagination + `502` abort if storage deletion fails before deleting the DB row).
5. **`get_or_create_chat_thread()` creation race (Resolved):** Implemented in `backend/db/repository.py` with `INSERT ... ON CONFLICT (map_id) DO NOTHING RETURNING id` and fallback re-select.

For complete RPC signatures, RLS helpers, analytics views, and Storage bucket details, see [`supabase/api.md`](./api.md).
