# Mind Map Generator — Supabase Schema, RPC & Storage API (`supabase/api.md`)

Reference specification for PostgreSQL tables, RPC functions, analytical views, Row Level Security (RLS) helpers, Auth triggers, and Storage bucket interfaces managed in `supabase/`.

Companion docs:
- [`README.md`](./README.md) — Migration index (`25` migrations), pgTAP test suites (`14` files), and deployment instructions.
- [`../docs/Design-Documentation/database_er_diagram/relationship_explanation.md`](../docs/Design-Documentation/database_er_diagram/relationship_explanation.md) — Entity-relationship catalog and constraints.

---

## 1. Public PostgreSQL RPC Functions

### `public.search_maps(p_user_id uuid, p_query text, p_limit integer DEFAULT 20, p_offset integer DEFAULT 0, p_sort text DEFAULT 'updated_at_desc')`
- **Defined in**: `20261114000400_s2_db4_search_maps.sql` (hardened in `20261120000000_s3_db1_admin_schema.sql` and `20261130000000_s3_audit_part1_integrity_and_rls.sql`).
- **Grants**: Executable by `authenticated` only (revoked from `anon` and `PUBLIC`).
- **Security**: `SECURITY DEFINER` with `SET search_path = ''`, verifying `private.is_active_account()`, `m.user_id = p_user_id`, and `(m.user_id = auth.uid() OR m.is_public = true)`.
- **Behavior**: Case-insensitive `pg_trgm` / escaped `ILIKE` matching on `title` and `description`, supporting sorting (`updated_at_desc`, `updated_at_asc`, `created_at_desc`, `created_at_asc`, `title_asc`, `title_desc`).

### `public.record_map_snapshot(...)`
- **Defined in**: `20261114000200_s2_db2_snapshots_versioning.sql`.
- **Purpose**: Inserts immutable versioned graph snapshots into `public.map_snapshots` (enforced immutable via `reject_map_snapshot_update()` trigger).

---

## 2. Database Tables & RLS Access Matrix

All application tables in `public` enable Row Level Security. Access for `authenticated` Data API callers is additionally gated by `private.is_active_account()` (blocking suspended or deletion-pending accounts).

| Table | Purpose | Owner (`authenticated`) Access | Anonymous (`anon`) Access | Notes |
| --- | --- | --- | --- | --- |
| `public.profiles` | User profile (`id`, `name`, `role`, `suspended_at`) | `SELECT` own row; `UPDATE` `name` only | None | Auto-created by `handle_new_user()` trigger on `auth.users`. |
| `public.mind_maps` | Map metadata, `version`, viewport (`view_x`, `view_y`, `view_zoom`) | Full CRUD on own maps (`user_id = auth.uid()`) | `SELECT` where `is_public = true` | `trg_mind_maps_owner_immutable` blocks owner reassignment. |
| `public.nodes` | Concept vertices (`label`, `pos_x/y`, `width/height`, `node_type`, `version`, `node_data`) | Full CRUD on owned maps | `SELECT` on public maps | Same-map trigger verifies `source_job_id`. |
| `public.edges` | Directed DAG edges (`source_node_id`, `target_node_id`, `label`, `edge_data`) | Full CRUD on owned maps | `SELECT` on public maps | `CHECK` blocks self-loops; unique `(source, target, label)` `NULLS NOT DISTINCT`. |
| `public.node_comments` | Node-attached comments & instructions (`status`) | Owner / authorized collaborator | None | Same-map trigger enforces node belongs to map. |
| `public.map_comment_collaborators` | Collaborator ACL for node comments | Managed for comment access | None | Checked via `private.is_map_comment_collaborator(map_id)`. |
| `public.map_snapshots` | Immutable version history (`graph`, `nodes_snapshot`, `edges_snapshot`, `version_no`) | Read owned map snapshots | None | Updates blocked by `reject_map_snapshot_update()`. |
| `public.chat_threads` | 1:1 thread per map + `summary`, `summary_through_message_id` | `SELECT` on owned maps | None | Backend writes; trigger enforces owner match. |
| `public.chat_messages` | Chat messages (`role`, `content`, `proposed_action`, `is_confirmed`, `metadata`) | `SELECT` on owned maps | None | Backend writes; admins have zero `SELECT` access. |
| `public.generation_jobs` | Async jobs (`job_type`, `status`, `progress_percent`, `base_map_version`, `callback_token_hash`) | `SELECT` on owned maps (excluding `callback_token_hash`) | None | `chk_generation_job_lifecycle` enforces state invariants; partial unique index limits active full-map jobs. |
| `public.seed_assets` | Seed metadata (`asset_type`: `pdf`/`image`/`text`/`docx`/`pptx`/`url`, `storage_key`, `content_text`) | `SELECT` on owned maps | None | `chk_seed_asset_storage` enforces storage/text invariants. |
| `public.embeddings` | Chunk metadata + `pinecone_vector_id` | `SELECT` on owned maps | None | Vectors stored in Pinecone (`namespace=map_id`). |
| `public.agent_memories` | Long-term memories (`kind`, `memory_type`, `content`, `importance`, `is_active`, `disabled_at`) | Full CRUD on own rows (`user_id = auth.uid()`) | None | Admins have **zero `SELECT` access**. |
| `public.admin_audit_log` | Immutable admin action log (`actor_id`, `action`, `target_user_id`, `metadata`) | Backend / Admin oversight | None | Preserved across user account deletions. |
| `public.pipeline_config` | Singleton runtime pipeline settings (`singleton`, `settings` JSONB) | Backend service role / Admin API | None | Served to workers via `/internal/config`. |
| `public.account_deletion_requests` | Tracks account deletion lifecycle | Backend only | None | Marks deletion state before cascade cleanup. |
| `public.pending_vector_cleanups` | Durable queue of deleted `map_id`s pending Pinecone cleanup | Backend only | None | Written transactionally in `DELETE /api/maps/{id}` and account deletion. |

---

## 3. Aggregate Analytics & Export Views

| View | Purpose | Privacy Boundary |
| --- | --- | --- |
| `public.admin_active_users` | `total_users`, `active_users_last_7_days`, `active_users_last_30_days` | Aggregate counts only; zero content access. |
| `public.admin_generation_counts` | `total_generations`, 7-day and 30-day counts | Aggregate counts only. |
| `public.admin_generation_failure_rates` | `failed_jobs`, `completed_jobs`, `failure_rate` | Aggregate counts only. |
| `public.admin_job_error_categories` | Grouped failure categories (`category`, `count`) | Aggregate counts only. |
| `public.admin_performance_latencies` | `avg_generation_latency`, `avg_chat_turn_latency` | Aggregate timings only. |
| `public.agent_memories_gdpr_export` | Structured memory export projection for GDPR Article 15/20 | Filtered by `user_id = auth.uid()`; excludes maps/chats. |

---

## 4. Private RLS Helper Functions (`private` schema)

- `private.is_map_owner(p_map_id uuid)`
- `private.is_public_map(p_map_id uuid)`
- `private.is_map_comment_collaborator(p_map_id uuid)`
- `private.is_admin()`
- `private.is_active_account()`

*(Placed in `private` so PostgREST does not expose them as public RPC endpoints.)*

---

## 5. Supabase Storage Bucket (`seed-assets`)

- **Visibility**: Private (`public = false`).
- **Max Object Size**: `25 MiB` (`26,214,400` bytes; DOCX/PPTX further capped at `20 MiB` in backend intake).
- **Allowed MIME Types**:
  - `application/pdf`
  - `image/png`, `image/jpeg`, `image/webp`
  - `application/vnd.openxmlformats-officedocument.wordprocessingml.document` (`.docx`)
  - `application/vnd.openxmlformats-officedocument.presentationml.presentation` (`.pptx`)
- **Object Key Convention**: `<user_id>/<map_id>/<job_id>/<index>_<sanitized_filename>`.
- **RLS Policy**: `seed_assets_storage_select_own` permits `authenticated` users to read only objects under their own `<user_id>/` prefix; uploads and deletions run via backend `service_role`.
