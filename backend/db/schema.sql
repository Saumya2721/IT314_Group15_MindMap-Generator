-- =====================================================================
-- Mind Map Generator — Database Schema (v3, Supabase Auth)
-- PostgreSQL 15+ on Supabase, with pgvector
-- Group 15, IT314 Software Engineering
--
-- What changed from v2 (full list in the migration summary document):
--   * Authentication is delegated to Supabase Auth (auth.users).
--     The old "users" table becomes public.profiles, whose id IS the
--     auth.users.id (same UUID, 1:1, ON DELETE CASCADE). All password,
--     OAuth, email-verification and session columns are gone.
--   * The "sessions" table is removed: Supabase Auth issues and
--     refreshes JWTs and stores refresh tokens itself.
--   * mind_maps.user_id and chat_threads.user_id now reference
--     public.profiles(id).
--   * Row Level Security is enabled on every application table.
--     Ownership has ONE source of truth: mind_maps.user_id. Every
--     child table proves ownership by walking back to its mind_map.
--   * Fixed a v2 bug: deleting a node that a 'regenerate_node' job
--     targeted (or deleting a whole map / user account that had such
--     a job) failed with a CHECK violation (see section 6).
--
-- Unchanged from v2: every other table, column, CHECK constraint,
-- index, the pgvector/HNSW setup and all same-map integrity triggers.
--
-- Run migrations in supabase/migrations/ (`supabase db push` / `supabase db reset`)
-- for live deployments; this file mirrors the consolidated reference schema.
-- =====================================================================

-- On Supabase, extensions live in the "extensions" schema.
-- gen_random_uuid() is built into Postgres core since v13.
-- Note: Dense vector embeddings and RAG retrieval are canonically hosted in Pinecone (namespaced per map_id).

-- Schema for internal helper functions used by RLS policies. It is NOT
-- exposed through the Supabase Data API (only "public" is), so these
-- functions cannot be called directly as REST/RPC endpoints.
CREATE SCHEMA IF NOT EXISTS private;

-- =====================================================================
-- 0. SHARED TRIGGER: keep updated_at current
-- =====================================================================
CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

-- =====================================================================
-- 1. PROFILES  (replaces v2 "users")
-- Application-specific data about a user. Identity, email, password,
-- OAuth identities and sessions all live in auth.users (Supabase Auth).
-- profiles.id is the SAME UUID as auth.users.id — never a new UUID.
-- =====================================================================
CREATE TABLE public.profiles (
    id          UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    name        VARCHAR(255),          -- display name shown in the app
    role        TEXT NOT NULL DEFAULT 'user',
    suspended_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_profiles_role CHECK (role IN ('user', 'admin'))
);

REVOKE INSERT ON public.profiles FROM authenticated;
GRANT INSERT (id, name) ON public.profiles TO authenticated;
REVOKE UPDATE ON public.profiles FROM authenticated;
GRANT UPDATE (name) ON public.profiles TO authenticated;

CREATE TRIGGER trg_profiles_updated_at
    BEFORE UPDATE ON public.profiles
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- Auto-create a profile whenever Supabase Auth creates a user (email
-- sign-up OR first Google sign-in). SECURITY DEFINER because the
-- insert into auth.users is performed by Supabase's internal auth role,
-- which has no privileges on public.profiles.
-- Keep this function trivial: if it raises, the sign-up itself fails.
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    INSERT INTO public.profiles (id, name)
    VALUES (
        NEW.id,
        -- Google puts the name in full_name/name; for email sign-up the
        -- frontend can pass it via signUp({ options: { data: { name } } }).
        LEFT(NULLIF(BTRIM(COALESCE(
            NEW.raw_user_meta_data ->> 'full_name',
            NEW.raw_user_meta_data ->> 'name'
        )), ''), 255)
    )
    ON CONFLICT (id) DO NOTHING;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.handle_new_user() FROM PUBLIC, anon, authenticated;

CREATE TRIGGER on_auth_user_created
    AFTER INSERT ON auth.users
    FOR EACH ROW EXECUTE FUNCTION public.handle_new_user();

-- Backfill: harmless on a fresh project; creates profiles for any
-- auth users that already existed before this script was run.
INSERT INTO public.profiles (id, name)
SELECT u.id,
       LEFT(NULLIF(BTRIM(COALESCE(
           u.raw_user_meta_data ->> 'full_name',
           u.raw_user_meta_data ->> 'name'
       )), ''), 255)
FROM auth.users u
ON CONFLICT (id) DO NOTHING;

-- =====================================================================
-- 2. SESSIONS — REMOVED
-- Supabase Auth issues access tokens (JWTs), stores/rotates refresh
-- tokens (auth.refresh_tokens) and tracks sessions (auth.sessions).
-- =====================================================================

-- =====================================================================
-- 3. MIND_MAPS
-- =====================================================================
CREATE TABLE public.mind_maps (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    -- DEFAULT auth.uid(): a direct insert by a logged-in user is owned by
    -- that user automatically. A backend connection with no JWT gets NULL
    -- here, so it must pass user_id explicitly (NOT NULL fails otherwise).
    user_id     UUID NOT NULL DEFAULT auth.uid()
                REFERENCES public.profiles(id) ON DELETE CASCADE,
    title       VARCHAR(255) NOT NULL DEFAULT 'Untitled mind map',
    description TEXT,
    is_public   BOOLEAN NOT NULL DEFAULT FALSE,
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Persisted editor viewport (zoom + pan), S2-FE5 / US-08
    view_x      DOUBLE PRECISION DEFAULT 0,
    view_y      DOUBLE PRECISION DEFAULT 0,
    view_zoom   DOUBLE PRECISION DEFAULT 1
);

CREATE INDEX idx_mind_maps_user_id_created ON public.mind_maps (user_id, created_at DESC);
CREATE INDEX idx_mind_maps_user_id_updated ON public.mind_maps (user_id, updated_at DESC);

-- Trigram indexes for case-insensitive dashboard search (S2-FE5 / US-08)
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX idx_mind_maps_title_trgm ON public.mind_maps USING gin (title gin_trgm_ops);
CREATE INDEX idx_mind_maps_description_trgm ON public.mind_maps USING gin (COALESCE(description, '') gin_trgm_ops);

CREATE TRIGGER trg_mind_maps_updated_at
    BEFORE UPDATE ON public.mind_maps
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- Ownership is immutable: every RLS policy derives access from
-- mind_maps.user_id, so a map must never silently change owner
-- (this also keeps chat_threads.user_id in sync, see section 4).
CREATE OR REPLACE FUNCTION public.prevent_mind_map_owner_change()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NEW.user_id IS DISTINCT FROM OLD.user_id THEN
        RAISE EXCEPTION 'mind_map %: owner (user_id) cannot be changed', OLD.id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_mind_maps_owner_immutable
    BEFORE UPDATE OF user_id ON public.mind_maps
    FOR EACH ROW EXECUTE FUNCTION public.prevent_mind_map_owner_change();

-- =====================================================================
-- 4. CHAT_THREADS  (exactly one thread per map; thread_id == LangGraph
--    thread_id; regenerate requests reuse this same thread)
-- =====================================================================
CREATE TABLE public.chat_threads (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    map_id      UUID NOT NULL UNIQUE REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    summary     TEXT DEFAULT NULL
);

CREATE INDEX idx_chat_threads_user_id ON public.chat_threads (user_id);

-- chat_threads.user_id duplicates mind_maps.user_id; make sure they can
-- never disagree (otherwise a thread could "belong" to someone other
-- than the map's owner).
CREATE OR REPLACE FUNCTION public.check_chat_thread_owner_matches_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.mind_maps WHERE id = NEW.map_id AND user_id = NEW.user_id
    ) THEN
        RAISE EXCEPTION 'chat_thread %: user_id % is not the owner of map %',
            NEW.id, NEW.user_id, NEW.map_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_chat_threads_owner_matches_map
    BEFORE INSERT OR UPDATE OF user_id, map_id ON public.chat_threads
    FOR EACH ROW EXECUTE FUNCTION public.check_chat_thread_owner_matches_map();

-- =====================================================================
-- 5. CHAT_MESSAGES  (human-readable transcript for the UI)
-- =====================================================================
CREATE TABLE public.chat_messages (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id   UUID NOT NULL REFERENCES public.chat_threads(id) ON DELETE CASCADE,
    role        VARCHAR(20) NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT NOT NULL,
    metadata    JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_chat_messages_thread_id_created ON public.chat_messages (thread_id, created_at);

-- Summary cursor needs chat_messages to exist before defining its FK.
ALTER TABLE public.chat_threads ADD COLUMN summary_through_message_id UUID
    REFERENCES public.chat_messages(id) ON DELETE SET NULL;

-- S2-DB3 / S3-DB2: backend-managed long-term agent memory.
CREATE TABLE public.agent_memories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    map_id UUID REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'fact' CHECK (kind IN ('preference', 'decision', 'fact')),
    memory_type TEXT NOT NULL DEFAULT 'fact',
    content TEXT NOT NULL,
    importance DOUBLE PRECISION NOT NULL DEFAULT 1.0 CHECK (importance >= 0.0 AND importance <= 1.0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    disabled_at TIMESTAMPTZ,
    last_accessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX uq_agent_memories_active_content
    ON public.agent_memories (user_id, md5(lower(btrim(content))))
    WHERE is_active;
CREATE INDEX idx_agent_memories_user_active ON public.agent_memories (user_id, is_active, created_at DESC);
CREATE INDEX idx_agent_memories_map ON public.agent_memories (map_id) WHERE map_id IS NOT NULL;
CREATE INDEX idx_agent_memories_user_map ON public.agent_memories (user_id, map_id);
CREATE INDEX idx_agent_memories_user_kind_disabled ON public.agent_memories (user_id, kind, disabled_at);


-- =====================================================================
-- 6. GENERATION_JOBS  (async task tracking only — no result payload here)
-- =====================================================================
CREATE TABLE public.generation_jobs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    map_id                  UUID NOT NULL REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    triggered_by_message_id UUID REFERENCES public.chat_messages(id) ON DELETE SET NULL,

    job_type          VARCHAR(20) NOT NULL DEFAULT 'generate'
                      CHECK (job_type IN ('generate', 'regenerate_full', 'regenerate_node', 'chat_turn')),
    target_node_id    UUID,   -- FK to nodes(id) added below, after nodes exists

    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'running', 'completed', 'failed', 'rejected')),
    progress_percent  INT NOT NULL DEFAULT 0 CHECK (progress_percent BETWEEN 0 AND 100),
    error_message     TEXT,

    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at        TIMESTAMPTZ,
    completed_at      TIMESTAMPTZ,
    callback_token_hash VARCHAR(64),
    base_map_version  BIGINT,

    -- CHANGED from v2. v2 required target_node_id IS NOT NULL for every
    -- 'regenerate_node' job, but the FK below is ON DELETE SET NULL, so
    -- deleting that node later (FR-13), deleting the map, or deleting the
    -- user's account violated this CHECK and the delete failed.
    -- Now: only regenerate_node jobs may have a target, and "a target is
    -- required when the job is CREATED" is enforced by the INSERT branch
    -- of trg_generation_jobs_target_node_same_map (section 11).
    CONSTRAINT chk_target_node_matches_job_type CHECK (
        job_type = 'regenerate_node' OR target_node_id IS NULL
    ),

    -- Job lifecycle: what each status implies about the other columns.
    --   pending   -> nothing has happened yet
    --   running   -> started, not finished, 0-99%, no error
    --   completed -> started, finished, 100%, no error
    --   failed    -> started, then broke partway through
    --   rejected  -> never started at all (rejected at intake)
    CONSTRAINT chk_generation_job_lifecycle CHECK (
        (status = 'pending'
            AND started_at IS NULL AND completed_at IS NULL
            AND progress_percent = 0 AND error_message IS NULL)
        OR (status = 'running'
            AND started_at IS NOT NULL AND completed_at IS NULL
            AND progress_percent BETWEEN 0 AND 99 AND error_message IS NULL)
        OR (status = 'completed'
            AND started_at IS NOT NULL AND completed_at IS NOT NULL
            AND progress_percent = 100 AND error_message IS NULL)
        OR (status = 'failed'
            AND started_at IS NOT NULL AND completed_at IS NOT NULL
            AND progress_percent BETWEEN 0 AND 99 AND error_message IS NOT NULL)
        OR (status = 'rejected'
            AND started_at IS NULL AND completed_at IS NOT NULL
            AND progress_percent = 0 AND error_message IS NOT NULL)
    ),

    CONSTRAINT chk_generation_timestamps CHECK (
        (started_at IS NULL OR started_at >= created_at) AND
        (completed_at IS NULL OR completed_at >= created_at) AND
        (completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at)
    )
);

CREATE INDEX idx_generation_jobs_map_id_created         ON public.generation_jobs (map_id, created_at DESC);
CREATE INDEX idx_generation_jobs_status_created         ON public.generation_jobs (status, created_at);
CREATE INDEX idx_generation_jobs_target_node_id         ON public.generation_jobs (target_node_id);
CREATE INDEX idx_generation_jobs_triggered_by_message_id ON public.generation_jobs (triggered_by_message_id);

-- At most one active full-map generation/regeneration per map at a time;
-- node-level regens may run concurrently for different nodes.
CREATE UNIQUE INDEX uq_generation_jobs_active_full_map
    ON public.generation_jobs (map_id)
    WHERE status IN ('pending', 'running') AND job_type IN ('generate', 'regenerate_full');

-- =====================================================================
-- 7. SEED_ASSETS
-- Binary files live in Supabase Storage (private bucket "seed-assets",
-- section 14); storage_key is the object path inside that bucket.
-- content_text holds extracted/OCR text, or the raw text for text assets.
-- =====================================================================
CREATE TABLE public.seed_assets (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_job_id  UUID NOT NULL REFERENCES public.generation_jobs(id) ON DELETE CASCADE,
    asset_type         VARCHAR(20) NOT NULL CHECK (asset_type IN ('pdf', 'image', 'text', 'docx', 'pptx', 'url')),
    file_name          VARCHAR(255),
    storage_key        TEXT,
    mime_type          VARCHAR(100),
    content_text       TEXT,
    file_size_bytes    BIGINT,
    checksum_sha256    VARCHAR(64),
    uploaded_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_seed_asset_size CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
    CONSTRAINT chk_seed_asset_storage CHECK (
        (asset_type IN ('text', 'url') AND storage_key IS NULL)
        OR (asset_type IN ('pdf', 'image', 'docx', 'pptx') AND storage_key IS NOT NULL AND file_name IS NOT NULL)
    ),
    CONSTRAINT chk_seed_asset_checksum CHECK (
        checksum_sha256 IS NULL OR checksum_sha256 ~ '^[0-9A-Fa-f]{64}$'
    )
);

CREATE INDEX idx_seed_assets_job_id ON public.seed_assets (generation_job_id);

-- =====================================================================
-- 8. NODES  (canonical mind-map structure)
-- =====================================================================
CREATE TABLE public.nodes (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    map_id            UUID NOT NULL REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    label             VARCHAR(255) NOT NULL,
    description       TEXT,
    pos_x             DOUBLE PRECISION NOT NULL DEFAULT 0,
    pos_y             DOUBLE PRECISION NOT NULL DEFAULT 0,
    background_color  VARCHAR(7),
    text_color        VARCHAR(7),
    width             DOUBLE PRECISION,   -- NULL = frontend auto-sizes from content
    height            DOUBLE PRECISION,   -- non-NULL once a user manually resizes it
    node_type         VARCHAR(50) NOT NULL DEFAULT 'default',
    source_job_id     UUID REFERENCES public.generation_jobs(id) ON DELETE SET NULL,
    node_data         JSONB,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_nodes_dimensions CHECK (
        (width IS NULL OR width > 0) AND (height IS NULL OR height > 0)
    ),
    CONSTRAINT chk_nodes_background_color CHECK (
        background_color IS NULL OR background_color ~ '^#[0-9A-Fa-f]{6}$'
    ),
    CONSTRAINT chk_nodes_text_color CHECK (
        text_color IS NULL OR text_color ~ '^#[0-9A-Fa-f]{6}$'
    )
);

CREATE INDEX idx_nodes_map_id        ON public.nodes (map_id);
CREATE INDEX idx_nodes_source_job_id ON public.nodes (source_job_id);

CREATE TRIGGER trg_nodes_updated_at
    BEFORE UPDATE ON public.nodes
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- Deferred single-column FK: generation_jobs.target_node_id -> nodes.id.
-- Added here, after nodes exists, to resolve the circular reference with
-- nodes.source_job_id -> generation_jobs.id above.
ALTER TABLE public.generation_jobs
    ADD CONSTRAINT fk_generation_jobs_target_node
    FOREIGN KEY (target_node_id) REFERENCES public.nodes(id) ON DELETE SET NULL
    DEFERRABLE INITIALLY DEFERRED;

-- =====================================================================
-- 9. EDGES  (relationships between nodes)
-- =====================================================================
CREATE TABLE public.edges (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    map_id          UUID NOT NULL REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    source_node_id  UUID NOT NULL REFERENCES public.nodes(id) ON DELETE CASCADE,
    target_node_id  UUID NOT NULL REFERENCES public.nodes(id) ON DELETE CASCADE,
    label           VARCHAR(100),          -- e.g. 'causes', 'contains', 'is-a'
    edge_data       JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_edges_no_self_loop CHECK (source_node_id <> target_node_id)
);

CREATE INDEX idx_edges_map_id         ON public.edges (map_id);
CREATE INDEX idx_edges_source_node_id ON public.edges (source_node_id);
CREATE INDEX idx_edges_target_node_id ON public.edges (target_node_id);

-- Treat NULL labels as equal for uniqueness, so two identical unlabeled
-- edges between the same nodes can't both be inserted (PG15+).
CREATE UNIQUE INDEX uq_edges_source_target_label
    ON public.edges (source_node_id, target_node_id, label) NULLS NOT DISTINCT;

-- =====================================================================
-- 9a. NODE COMMENTS (refinement instructions and collaboration notes)
-- =====================================================================
CREATE TABLE public.node_comments (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    map_id      UUID NOT NULL REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    node_id     UUID NOT NULL REFERENCES public.nodes(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    content     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    body        TEXT GENERATED ALWAYS AS (content) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_node_comment_content_non_empty CHECK (LENGTH(BTRIM(content)) > 0)
);

CREATE INDEX idx_node_comments_node_id ON public.node_comments (node_id);
CREATE INDEX idx_node_comments_map_id ON public.node_comments (map_id);
CREATE INDEX idx_node_comments_node_status ON public.node_comments (node_id, status);

CREATE TRIGGER trg_node_comments_updated_at
    BEFORE UPDATE ON public.node_comments
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- =====================================================================
-- 10. SEED CHUNKS / RETRIEVAL METADATA
-- NOTE: In the decoupled worker architecture, dense vector embeddings and
-- similarity search are owned by Pinecone (namespaced per map_id).
-- The embeddings table below records text chunks and Pinecone vector IDs
-- for relational provenance and audits without requiring pgvector.
-- =====================================================================
CREATE TABLE public.embeddings (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    generation_job_id  UUID NOT NULL REFERENCES public.generation_jobs(id) ON DELETE CASCADE,
    map_id             UUID NOT NULL REFERENCES public.mind_maps(id) ON DELETE CASCADE,
    chunk_text         TEXT NOT NULL,
    pinecone_vector_id VARCHAR(100),
    embedding_model    VARCHAR(100) NOT NULL,
    source             VARCHAR(20) NOT NULL CHECK (source IN ('uploaded_seed', 'web_search', 'arxiv')),
    source_title       TEXT,
    source_url         TEXT,
    retrieved_at       TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT chk_embeddings_source_url CHECK (
        (source IN ('web_search', 'arxiv') AND source_url IS NOT NULL)
        OR (source = 'uploaded_seed')
    )
);

CREATE INDEX idx_embeddings_job_id ON public.embeddings (generation_job_id);
CREATE INDEX idx_embeddings_map_id ON public.embeddings (map_id);
CREATE INDEX idx_embeddings_pinecone_vector_id ON public.embeddings (pinecone_vector_id);

-- =====================================================================
-- 11. SAME-MAP INTEGRITY TRIGGERS
--
-- Every FK above only guarantees "the referenced row exists somewhere."
-- These triggers add the extra guarantee "...and it belongs to the same
-- mind_map as this row." Under Supabase this is ALSO a security control:
-- FK checks ignore RLS, so without these triggers a user could point a
-- row in their own map at a node/job UUID from somebody else's map.
-- =====================================================================

CREATE OR REPLACE FUNCTION public.check_node_source_job_same_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NEW.source_job_id IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1 FROM public.generation_jobs WHERE id = NEW.source_job_id AND map_id = NEW.map_id
        ) THEN
            RAISE EXCEPTION 'node %: source_job_id % does not belong to map %',
                NEW.id, NEW.source_job_id, NEW.map_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_nodes_source_job_same_map
    BEFORE INSERT OR UPDATE OF source_job_id, map_id ON public.nodes
    FOR EACH ROW EXECUTE FUNCTION public.check_node_source_job_same_map();


CREATE OR REPLACE FUNCTION public.check_job_target_node_same_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    -- A node-level regeneration must name its target when it is created.
    -- (It may become NULL later if that node is deleted — see section 6.)
    IF TG_OP = 'INSERT' AND NEW.job_type = 'regenerate_node' AND NEW.target_node_id IS NULL THEN
        RAISE EXCEPTION 'generation_job %: regenerate_node jobs require target_node_id', NEW.id;
    END IF;
    IF NEW.target_node_id IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1 FROM public.nodes WHERE id = NEW.target_node_id AND map_id = NEW.map_id
        ) THEN
            RAISE EXCEPTION 'generation_job %: target_node_id % does not belong to map %',
                NEW.id, NEW.target_node_id, NEW.map_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_generation_jobs_target_node_same_map
    BEFORE INSERT OR UPDATE OF target_node_id, map_id ON public.generation_jobs
    FOR EACH ROW EXECUTE FUNCTION public.check_job_target_node_same_map();


CREATE OR REPLACE FUNCTION public.check_edge_endpoints_same_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.nodes WHERE id = NEW.source_node_id AND map_id = NEW.map_id) THEN
        RAISE EXCEPTION 'edge %: source_node_id % does not belong to map %',
            NEW.id, NEW.source_node_id, NEW.map_id;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.nodes WHERE id = NEW.target_node_id AND map_id = NEW.map_id) THEN
        RAISE EXCEPTION 'edge %: target_node_id % does not belong to map %',
            NEW.id, NEW.target_node_id, NEW.map_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_edges_endpoints_same_map
    BEFORE INSERT OR UPDATE OF source_node_id, target_node_id, map_id ON public.edges
    FOR EACH ROW EXECUTE FUNCTION public.check_edge_endpoints_same_map();


CREATE OR REPLACE FUNCTION public.check_embedding_job_same_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.generation_jobs WHERE id = NEW.generation_job_id AND map_id = NEW.map_id
    ) THEN
        RAISE EXCEPTION 'embedding %: generation_job_id % does not belong to map %',
            NEW.id, NEW.generation_job_id, NEW.map_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_embeddings_job_same_map
    BEFORE INSERT OR UPDATE OF generation_job_id, map_id ON public.embeddings
    FOR EACH ROW EXECUTE FUNCTION public.check_embedding_job_same_map();


-- Belt-and-suspenders: chat_threads has UNIQUE(map_id), so this bad
-- state is structurally almost unreachable already.
CREATE OR REPLACE FUNCTION public.check_job_trigger_message_same_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
    IF NEW.triggered_by_message_id IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1
            FROM public.chat_messages m
            JOIN public.chat_threads t ON t.id = m.thread_id
            WHERE m.id = NEW.triggered_by_message_id AND t.map_id = NEW.map_id
        ) THEN
            RAISE EXCEPTION 'generation_job %: triggered_by_message_id % is not from a thread on map %',
                NEW.id, NEW.triggered_by_message_id, NEW.map_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_generation_jobs_trigger_message_same_map
    BEFORE INSERT OR UPDATE OF triggered_by_message_id, map_id ON public.generation_jobs
    FOR EACH ROW EXECUTE FUNCTION public.check_job_trigger_message_same_map();


-- Same-map integrity trigger for node comments
CREATE OR REPLACE FUNCTION public.check_node_comment_same_map()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.nodes WHERE id = NEW.node_id AND map_id = NEW.map_id
    ) THEN
        RAISE EXCEPTION 'node_comment %: node_id % does not belong to map %',
            NEW.id, NEW.node_id, NEW.map_id;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_node_comments_same_map ON public.node_comments;
CREATE TRIGGER trg_node_comments_same_map
    BEFORE INSERT OR UPDATE OF node_id, map_id ON public.node_comments
    FOR EACH ROW EXECUTE FUNCTION public.check_node_comment_same_map();

-- =====================================================================
-- 12. ROW LEVEL SECURITY
--
-- Who can reach these tables?
--   * anon / authenticated  -> the Supabase Data API (PostgREST/Realtime)
--     using the PUBLIC anon key + the user's JWT. RLS below applies.
--   * FastAPI backend        -> connects as "postgres" (table owner) or
--     uses the service_role key. Both BYPASS RLS, so the backend must
--     check ownership itself (see the backend notes).
--
-- Single source of truth for ownership: mind_maps.user_id = auth.uid().
-- Child tables prove ownership by walking back to their mind_map:
--   nodes, edges, embeddings, generation_jobs, chat_threads -> map_id
--   chat_messages -> chat_threads.map_id
--   seed_assets   -> generation_jobs.map_id
--
-- Write access through the Data API is deliberately narrow:
--   * users may edit their profile name, and create/edit/delete their
--     maps, nodes and edges (canvas editing, FR-11..13);
--   * chat, generation jobs, seed assets and embeddings are READ-ONLY for
--     users — only the FastAPI backend writes them. Otherwise a user
--     could forge assistant messages or "completed" jobs, or queue jobs
--     directly and bypass the backend's rate limiting (DR-01).
-- =====================================================================

-- Helper functions (in the non-exposed "private" schema).
-- SECURITY DEFINER lets them read mind_maps without re-triggering RLS
-- inside every policy; they only ever answer about the CALLER's own
-- ownership (auth.uid()) or about the map's public flag.
CREATE OR REPLACE FUNCTION private.is_map_owner(p_map_id UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.mind_maps m
        WHERE m.id = p_map_id
          AND m.user_id = (SELECT auth.uid())
    );
$$;

CREATE OR REPLACE FUNCTION private.is_public_map(p_map_id UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.mind_maps m
        WHERE m.id = p_map_id
          AND m.is_public
    );
$$;

REVOKE ALL ON SCHEMA private FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA private FROM PUBLIC;
GRANT USAGE ON SCHEMA private TO anon, authenticated;
GRANT EXECUTE ON FUNCTION private.is_map_owner(UUID)  TO authenticated;
GRANT EXECUTE ON FUNCTION private.is_public_map(UUID) TO anon, authenticated;

ALTER TABLE public.profiles        ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.mind_maps       ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.chat_threads    ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.chat_messages   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.generation_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.seed_assets     ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.nodes           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.edges           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.embeddings      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agent_memories   ENABLE ROW LEVEL SECURITY;

-- ---------- profiles: each user sees/edits only their own row ----------
CREATE POLICY profiles_select_own ON public.profiles
    FOR SELECT TO authenticated
    USING (id = (SELECT auth.uid()));

-- Normally the auth trigger creates the profile; this allows a
-- "create my profile if missing" fallback, but only for yourself.
CREATE POLICY profiles_insert_own ON public.profiles
    FOR INSERT TO authenticated
    WITH CHECK (id = (SELECT auth.uid()));

CREATE POLICY profiles_update_own ON public.profiles
    FOR UPDATE TO authenticated
    USING (id = (SELECT auth.uid()))
    WITH CHECK (id = (SELECT auth.uid()));
-- No DELETE policy: deleting the auth user (account deletion) cascades.

-- ---------- mind_maps: owner has full CRUD ----------
CREATE POLICY mind_maps_select_own ON public.mind_maps
    FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid()));

-- Read-only access to maps the owner explicitly marked is_public
-- (default FALSE, so nothing is public by accident).
CREATE POLICY mind_maps_select_public ON public.mind_maps
    FOR SELECT TO anon, authenticated
    USING (is_public);

CREATE POLICY mind_maps_insert_own ON public.mind_maps
    FOR INSERT TO authenticated
    WITH CHECK (user_id = (SELECT auth.uid()));

CREATE POLICY mind_maps_update_own ON public.mind_maps
    FOR UPDATE TO authenticated
    USING (user_id = (SELECT auth.uid()))
    WITH CHECK (user_id = (SELECT auth.uid()));

CREATE POLICY mind_maps_delete_own ON public.mind_maps
    FOR DELETE TO authenticated
    USING (user_id = (SELECT auth.uid()));

-- ---------- nodes: CRUD if you own the parent map ----------
CREATE POLICY nodes_select_own ON public.nodes
    FOR SELECT TO authenticated
    USING (private.is_map_owner(map_id));

CREATE POLICY nodes_select_public ON public.nodes
    FOR SELECT TO anon, authenticated
    USING (private.is_public_map(map_id));

CREATE POLICY nodes_insert_own ON public.nodes
    FOR INSERT TO authenticated
    WITH CHECK (private.is_map_owner(map_id));

CREATE POLICY nodes_update_own ON public.nodes
    FOR UPDATE TO authenticated
    USING (private.is_map_owner(map_id))
    WITH CHECK (private.is_map_owner(map_id));

CREATE POLICY nodes_delete_own ON public.nodes
    FOR DELETE TO authenticated
    USING (private.is_map_owner(map_id));

-- ---------- edges: CRUD if you own the parent map ----------
-- (The same-map trigger additionally guarantees both endpoints are
-- nodes of that same map, so an edge can't reach into another map.)
CREATE POLICY edges_select_own ON public.edges
    FOR SELECT TO authenticated
    USING (private.is_map_owner(map_id));

CREATE POLICY edges_select_public ON public.edges
    FOR SELECT TO anon, authenticated
    USING (private.is_public_map(map_id));

CREATE POLICY edges_insert_own ON public.edges
    FOR INSERT TO authenticated
    WITH CHECK (private.is_map_owner(map_id));

CREATE POLICY edges_update_own ON public.edges
    FOR UPDATE TO authenticated
    USING (private.is_map_owner(map_id))
    WITH CHECK (private.is_map_owner(map_id));

CREATE POLICY edges_delete_own ON public.edges
    FOR DELETE TO authenticated
    USING (private.is_map_owner(map_id));

-- ---------- backend-written tables: owner may READ only ----------
-- Chat history, job progress, uploads and retrieved sources are private
-- even when the map is public (raw ideas stay private — Conflict #5).
CREATE POLICY chat_threads_select_own ON public.chat_threads
    FOR SELECT TO authenticated
    USING (private.is_map_owner(map_id));

CREATE POLICY chat_messages_select_own ON public.chat_messages
    FOR SELECT TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.chat_threads t
        WHERE t.id = chat_messages.thread_id
          AND private.is_map_owner(t.map_id)
    ));

-- Also lets the frontend subscribe to job progress via Supabase Realtime
-- (NFR-12), which honours RLS SELECT policies.
CREATE POLICY generation_jobs_select_own ON public.generation_jobs
    FOR SELECT TO authenticated
    USING (private.is_map_owner(map_id));

CREATE POLICY seed_assets_select_own ON public.seed_assets
    FOR SELECT TO authenticated
    USING (EXISTS (
        SELECT 1 FROM public.generation_jobs j
        WHERE j.id = seed_assets.generation_job_id
          AND private.is_map_owner(j.map_id)
    ));

CREATE POLICY embeddings_select_own ON public.embeddings
    FOR SELECT TO authenticated
    USING (private.is_map_owner(map_id));

-- Agent memory is private, even if a mind map is publicly viewable.
CREATE POLICY agent_memories_select_own ON public.agent_memories
    FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid())
           AND (map_id IS NULL OR private.is_map_owner(map_id)));

-- ---------- node_comments: CRUD if you own the parent map ----------
ALTER TABLE public.node_comments ENABLE ROW LEVEL SECURITY;

CREATE POLICY node_comments_select_own ON public.node_comments
    FOR SELECT TO authenticated
    USING (private.is_map_owner(map_id));

CREATE POLICY node_comments_all_own ON public.node_comments
    FOR ALL TO authenticated
    USING (private.is_map_owner(map_id))
    WITH CHECK (private.is_map_owner(map_id));

-- =====================================================================
-- 13. TABLE PRIVILEGES (defence in depth on top of RLS)
-- Supabase grants ALL on new public tables to anon and authenticated by
-- default. RLS already filters rows; these grants additionally limit
-- which operations/columns the Data API can touch at all.
-- =====================================================================
REVOKE ALL ON
    public.profiles, public.mind_maps, public.chat_threads, public.chat_messages,
    public.generation_jobs, public.seed_assets, public.nodes, public.edges,
    public.embeddings, public.node_comments, public.agent_memories
FROM anon, authenticated;

-- anon: may only read public maps (rows limited by the *_select_public policies)
GRANT SELECT ON public.mind_maps, public.nodes, public.edges TO anon;

-- authenticated
GRANT SELECT, INSERT ON public.profiles TO authenticated;
GRANT UPDATE (name) ON public.profiles TO authenticated;

GRANT SELECT, INSERT, DELETE ON public.mind_maps TO authenticated;
GRANT UPDATE (title, description, is_public) ON public.mind_maps TO authenticated;

GRANT SELECT, INSERT, DELETE ON public.nodes TO authenticated;
GRANT UPDATE (label, description, pos_x, pos_y, background_color, text_color,
              width, height, node_type, node_data)
    ON public.nodes TO authenticated;

GRANT SELECT, INSERT, DELETE ON public.edges TO authenticated;
GRANT UPDATE (source_node_id, target_node_id, label, edge_data)
    ON public.edges TO authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.node_comments TO authenticated;

GRANT SELECT ON public.chat_threads, public.chat_messages,
                public.seed_assets, public.embeddings, public.agent_memories
    TO authenticated;
GRANT SELECT (
    id, map_id, triggered_by_message_id, job_type, target_node_id, status,
    progress_percent, error_message, created_at, started_at, completed_at
) ON public.generation_jobs TO authenticated;

-- service_role (server-side only, bypasses RLS) keeps full access.
GRANT ALL ON
    public.profiles, public.mind_maps, public.chat_threads, public.chat_messages,
    public.generation_jobs, public.seed_assets, public.nodes, public.edges,
    public.embeddings, public.node_comments, public.agent_memories
TO service_role;

-- =====================================================================
-- 14. SUPABASE STORAGE for seed uploads (images / PDFs)
-- Private bucket. Object path convention (set by the backend):
--     <user_id>/<map_id>/<generation_job_id>/<file_name>
-- and seed_assets.storage_key stores that path.
-- Uploads are done by the FastAPI backend (it must parse the file anyway,
-- DR-02); users may only READ files inside their own <user_id>/ folder.
-- =====================================================================
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
    'seed-assets',
    'seed-assets',
    FALSE,
    26214400,
    ARRAY[
        'application/pdf',
        'image/png',
        'image/jpeg',
        'image/webp',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'application/vnd.openxmlformats-officedocument.presentationml.presentation'
    ]
)
ON CONFLICT (id) DO UPDATE
    SET public             = FALSE,
        file_size_limit    = EXCLUDED.file_size_limit,
        allowed_mime_types = EXCLUDED.allowed_mime_types;

CREATE POLICY seed_assets_storage_select_own ON storage.objects
    FOR SELECT TO authenticated
    USING (
        bucket_id = 'seed-assets'
        AND (storage.foldername(name))[1] = (SELECT auth.uid())::text
    );

CREATE POLICY seed_storage_active_account ON storage.objects
    AS RESTRICTIVE FOR ALL TO authenticated
    USING (bucket_id <> 'seed-assets' OR (SELECT private.is_active_account()))
    WITH CHECK (bucket_id <> 'seed-assets' OR (SELECT private.is_active_account()));

-- =====================================================================
-- 15. LANGGRAPH CHECKPOINTER SCHEMA
-- LangGraph's Postgres checkpointer creates its own tables on first run
-- (checkpoints, checkpoint_writes, checkpoint_blobs, ...). If created in
-- "public" they would be exposed through the Data API WITHOUT RLS.
-- Create them in this private schema instead by connecting the
-- checkpointer with search_path=langgraph (see backend notes).
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS langgraph;
REVOKE ALL ON SCHEMA langgraph FROM PUBLIC;
REVOKE ALL ON SCHEMA langgraph FROM anon, authenticated;

-- Optional — live job progress in the UI via Supabase Realtime (NFR-12):
-- ALTER PUBLICATION supabase_realtime ADD TABLE public.generation_jobs;

-- =====================================================================
-- 16. DESIGN NOTES
-- =====================================================================
-- 1. Identity chain: auth.users.id = profiles.id = mind_maps.user_id.
--    One UUID per person, owned by Supabase Auth. Deleting the auth user
--    cascades: profile -> mind_maps -> threads/messages/jobs/assets/
--    nodes/edges/embeddings.
-- 2. No passwords, OAuth ids, refresh tokens or sessions are stored in
--    application tables — Supabase Auth owns all of that.
-- 3. Every PK/FK is single-column. "Same mind_map" integrity is enforced
--    by the triggers in section 11 (which now also block cross-user
--    references). chat_threads.user_id is the only denormalized owner
--    column and is kept equal to mind_maps.user_id by a trigger.
-- 4. chat_threads is one-to-one with mind_maps (UNIQUE(map_id)).
-- 5. generation_jobs.status distinguishes 'rejected' (never started)
--    from 'failed' (started, then broke).
-- 6. Collaboration/sharing (FR-20..25) and admin roles (FR-26/27) are
--    intentionally not modeled yet — Sprint 3. When added, extend the
--    private.is_map_owner() check (e.g. a map_members table) rather
--    than editing every policy.
-- =====================================================================
-- =====================================================================
-- Version history: public.map_snapshots
-- One row per generation job completion (initial generation, full regen,
-- branch regen, or manual). snapshot_data holds the full {nodes, edges}
-- payload for that version; version_number increments per map.
-- =====================================================================
create table public.map_snapshots (
    id              uuid primary key default gen_random_uuid(),
    map_id          uuid not null references public.mind_maps(id) on delete cascade,
    version_number  int not null,
    trigger_source  text not null check (
        trigger_source in ('initial_generation', 'full_regen', 'branch_regen', 'manual')
    ),
    trigger_job_id  uuid references public.generation_jobs(id) on delete set null,
    label           varchar(255),
    snapshot_data   jsonb not null,
    created_by      uuid references public.profiles(id) on delete set null,
    created_at      timestamptz not null default now()
);

create index idx_map_snapshots_map_id
    on public.map_snapshots (map_id);

create unique index uq_map_snapshots_map_version
    on public.map_snapshots (map_id, version_number);

alter table public.map_snapshots enable row level security;

create policy map_snapshots_select_own on public.map_snapshots
    for select to authenticated
    using (
        exists (
            select 1 from public.mind_maps m
            where m.id = map_id and m.user_id = auth.uid()
        )
    );

-- Writes are owned by the backend only (service-role key); no write grants
-- for authenticated/anon are provided.

-- =====================================================================
-- 15. SPRINT 3: ADMIN, PIPELINE CONFIG, RECOVERABLE DELETION & MEMORY VIEWS
-- =====================================================================

-- 15.1 Helper functions for RLS and Admin gating
CREATE OR REPLACE FUNCTION private.is_admin()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.profiles p
        WHERE p.id = (SELECT auth.uid())
          AND p.role = 'admin'
          AND p.suspended_at IS NULL
    );
$$;
REVOKE ALL ON FUNCTION private.is_admin() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION private.is_admin() TO authenticated;

CREATE OR REPLACE FUNCTION private.is_active_account()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.profiles
        WHERE id = (SELECT auth.uid()) AND suspended_at IS NULL
    );
$$;
REVOKE ALL ON FUNCTION private.is_active_account() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION private.is_active_account() TO authenticated;

-- Restrictive policies to ensure admins cannot read user map/chat content
CREATE POLICY mind_maps_admin_no_select ON public.mind_maps
    AS RESTRICTIVE FOR SELECT TO authenticated
    USING (NOT (SELECT private.is_admin()));
CREATE POLICY nodes_admin_no_select ON public.nodes
    AS RESTRICTIVE FOR SELECT TO authenticated
    USING (NOT (SELECT private.is_admin()));
CREATE POLICY edges_admin_no_select ON public.edges
    AS RESTRICTIVE FOR SELECT TO authenticated
    USING (NOT (SELECT private.is_admin()));
CREATE POLICY chat_messages_admin_no_select ON public.chat_messages
    AS RESTRICTIVE FOR SELECT TO authenticated
    USING (NOT (SELECT private.is_admin()));
CREATE POLICY agent_memories_admin_no_select ON public.agent_memories
    AS RESTRICTIVE FOR SELECT TO authenticated
    USING (NOT (SELECT private.is_admin()));

CREATE POLICY agent_memories_active_account ON public.agent_memories
    AS RESTRICTIVE FOR ALL TO authenticated
    USING ((SELECT private.is_active_account()))
    WITH CHECK ((SELECT private.is_active_account()));

DO $$
DECLARE
    tbl text;
    pol text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'profiles',
        'mind_maps',
        'nodes',
        'edges',
        'chat_threads',
        'chat_messages',
        'generation_jobs',
        'seed_assets',
        'embeddings',
        'map_snapshots',
        'node_comments'
    ]
    LOOP
        pol := tbl || '_active_account';
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', pol, tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I AS RESTRICTIVE FOR ALL TO authenticated '
            'USING ((SELECT private.is_active_account())) '
            'WITH CHECK ((SELECT private.is_active_account()))',
            pol,
            tbl
        );
    END LOOP;
END $$;

-- 15.2 Admin Audit Log
CREATE TABLE public.admin_audit_log (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_id uuid NOT NULL,
    action text NOT NULL CHECK (length(btrim(action)) > 0),
    target_user_id uuid,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_admin_audit_log_actor_created
    ON public.admin_audit_log (actor_id, created_at DESC);
CREATE INDEX idx_admin_audit_log_created
    ON public.admin_audit_log (created_at DESC);
ALTER TABLE public.admin_audit_log ENABLE ROW LEVEL SECURITY;

CREATE POLICY admin_audit_log_insert ON public.admin_audit_log
    FOR INSERT TO authenticated
    WITH CHECK (actor_id = (SELECT auth.uid()) AND (SELECT private.is_admin()));
CREATE POLICY admin_audit_log_select ON public.admin_audit_log
    FOR SELECT TO authenticated
    USING ((SELECT private.is_admin()));

REVOKE ALL ON public.admin_audit_log FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON public.admin_audit_log TO authenticated;
GRANT ALL ON public.admin_audit_log TO service_role;

-- 15.3 Persistent Backend Pipeline Settings
CREATE TABLE public.pipeline_config (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    settings jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(settings) = 'object')
);
INSERT INTO public.pipeline_config DEFAULT VALUES ON CONFLICT DO NOTHING;
ALTER TABLE public.pipeline_config ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.pipeline_config FROM PUBLIC, anon, authenticated, service_role;

-- 15.4 Recoverable Account Deletion Requests
CREATE TABLE public.account_deletion_requests (
    user_id uuid PRIMARY KEY,
    actor_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    map_ids uuid[] NOT NULL DEFAULT '{}',
    storage_cleaned_at timestamptz,
    vector_attempt integer NOT NULL DEFAULT 0,
    vectors_cleaned_at timestamptz,
    completed_at timestamptz
);
ALTER TABLE public.account_deletion_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.account_deletion_requests FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.account_deletion_requests TO service_role;

-- 15.4a Durable Pending Vector Cleanup Queue
CREATE TABLE public.pending_vector_cleanups (
    map_id      uuid PRIMARY KEY,
    user_id     uuid NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_pending_vector_cleanups_user_id
    ON public.pending_vector_cleanups (user_id);
ALTER TABLE public.pending_vector_cleanups ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.pending_vector_cleanups FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON public.pending_vector_cleanups TO service_role;

-- 15.4b Full-text + fuzzy RPC map search
CREATE OR REPLACE FUNCTION public.search_maps(
    p_user_id uuid,
    p_query text,
    p_limit integer DEFAULT 20
)
RETURNS TABLE (
    id uuid,
    title varchar(255),
    description text,
    snippet text,
    relevance real
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = ''
AS $fn$
    WITH query_input AS (
        SELECT btrim(coalesce(p_query, '')) AS term,
               websearch_to_tsquery('english'::regconfig, btrim(coalesce(p_query, ''))) AS tsq
    ), matches AS (
        SELECT m.id, m.title, m.description, m.updated_at, q.term, q.tsq,
               to_tsvector('english'::regconfig,
                   coalesce(m.title, '') || ' ' || coalesce(m.description, '')) AS map_vec,
               EXISTS (
                   SELECT 1 FROM public.nodes n
                   WHERE n.map_id = m.id
                     AND (
                       to_tsvector('english'::regconfig, coalesce(n.label,'')) @@ q.tsq
                       OR strpos(lower(n.label), lower(q.term)) > 0
                     )
               ) AS node_match
        FROM public.mind_maps m CROSS JOIN query_input q
        WHERE m.user_id = p_user_id
          AND q.term <> ''
    )
    SELECT m.id, m.title, m.description,
           CASE
             WHEN m.map_vec @@ m.tsq THEN
               ts_headline('english'::regconfig,
                   coalesce(m.description, m.title)::text,
                   m.tsq, 'StartSel=[[, StopSel=]], MaxWords=22, MinWords=5')
             ELSE left(coalesce(m.description, m.title)::text, 180)
           END AS snippet,
           (ts_rank(m.map_vec, m.tsq) + CASE WHEN m.node_match THEN 0.1 ELSE 0 END)::real AS relevance
    FROM matches m
    WHERE (m.map_vec @@ m.tsq OR m.node_match OR
           strpos(lower(m.title), lower(m.term)) > 0 OR
           strpos(lower(coalesce(m.description, '')), lower(m.term)) > 0)
      AND auth.uid() = p_user_id
      AND NOT (SELECT private.is_admin())
      AND (SELECT private.is_active_account())
    ORDER BY relevance DESC, m.updated_at DESC, m.id
    LIMIT least(greatest(coalesce(p_limit, 20), 1), 100);
$fn$;
REVOKE ALL ON FUNCTION public.search_maps(uuid, text, integer) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.search_maps(uuid, text, integer) TO authenticated;

-- 15.5 GDPR Agent Memories Export View
CREATE VIEW public.agent_memories_gdpr_export
WITH (security_invoker = true, security_barrier = true)
AS
SELECT m.user_id,
       jsonb_agg(
           jsonb_build_object(
               'id', m.id,
               'user_id', m.user_id,
               'map_id', m.map_id,
               'kind', m.kind,
               'content', m.content,
               'importance', m.importance,
               'last_accessed_at', m.last_accessed_at,
               'disabled_at', m.disabled_at,
               'created_at', m.created_at,
               'updated_at', m.updated_at
           ) ORDER BY m.created_at, m.id
       ) AS memories
FROM public.agent_memories AS m
WHERE m.user_id = (SELECT auth.uid())
  AND NOT (SELECT private.is_admin())
GROUP BY m.user_id;
REVOKE ALL ON public.agent_memories_gdpr_export FROM PUBLIC, anon;
GRANT SELECT ON public.agent_memories_gdpr_export TO authenticated, service_role;

-- 15.6 Admin Aggregate Analytics Views
CREATE VIEW public.admin_active_users
WITH (security_barrier = true)
AS
    SELECT totals.*
    FROM (
        SELECT
            (SELECT count(*)::bigint FROM public.profiles) AS total_users,
            count(DISTINCT m.user_id) FILTER (WHERE m.updated_at >= now() - interval '7 days')::bigint AS active_users_last_7_days,
            count(DISTINCT m.user_id) FILTER (WHERE m.updated_at >= now() - interval '30 days')::bigint AS active_users_last_30_days
        FROM public.mind_maps m
    ) totals
    WHERE (SELECT private.is_admin());

CREATE OR REPLACE VIEW public.admin_generation_counts
WITH (security_barrier = true)
AS
WITH completed_maps AS (
    SELECT map_id, min(completed_at) AS first_completed_at
    FROM public.generation_jobs
    WHERE job_type = 'generate' AND status = 'completed'
    GROUP BY map_id
),
daily AS (
    SELECT day::date AS day, count(c.map_id) AS count
    FROM generate_series(
        date_trunc('day', now() AT TIME ZONE 'UTC') - interval '6 days',
        date_trunc('day', now() AT TIME ZONE 'UTC'),
        interval '1 day'
    ) AS day
    LEFT JOIN completed_maps c ON (c.first_completed_at AT TIME ZONE 'UTC')::date = day::date
    GROUP BY day
)
SELECT
    count(*) AS total_generations,
    count(*) FILTER (WHERE created_at >= now() - interval '7 days') AS generations_last_7_days,
    count(*) FILTER (WHERE created_at >= now() - interval '30 days') AS generations_last_30_days,
    (SELECT count(*) FROM completed_maps WHERE first_completed_at >= now() - interval '7 days')
        AS maps_generated_last_7_days,
    (SELECT count(*) FROM completed_maps WHERE first_completed_at >= now() - interval '30 days')
        AS maps_generated_last_30_days,
    (SELECT count(*) FROM public.mind_maps) AS total_maps,
    (SELECT jsonb_agg(jsonb_build_object('date', day, 'count', count) ORDER BY day) FROM daily)
        AS maps_created_per_day
FROM public.generation_jobs
HAVING (SELECT private.is_admin());

CREATE VIEW public.admin_generation_failure_rates
WITH (security_barrier = true)
AS
    SELECT totals.*
    FROM (
        SELECT
            count(*) FILTER (WHERE j.status = 'failed')::bigint AS failed_jobs,
            count(*) FILTER (WHERE j.status = 'completed')::bigint AS completed_jobs,
            coalesce(
                round(
                    count(*) FILTER (WHERE j.status = 'failed')::numeric
                    / nullif(count(*) FILTER (WHERE j.status IN ('failed', 'completed')), 0),
                    4
                ), 0
            ) AS failure_rate
        FROM public.generation_jobs j
    ) totals
    WHERE (SELECT private.is_admin());

CREATE VIEW public.admin_job_error_categories
WITH (security_barrier = true)
AS
    SELECT
        category,
        count(*)::bigint AS count
    FROM (
        SELECT
            CASE
                WHEN lower(error_message) LIKE '%rate%' OR lower(error_message) LIKE '%429%' OR lower(error_message) LIKE '%quota%' THEN 'rate_limit'
                WHEN lower(error_message) LIKE '%timeout%' OR lower(error_message) LIKE '%timed out%' OR lower(error_message) LIKE '%deadline%' THEN 'timeout'
                WHEN lower(error_message) LIKE '%validation%' OR lower(error_message) LIKE '%invalid%' OR lower(error_message) LIKE '%schema%' THEN 'validation'
                WHEN lower(error_message) LIKE '%auth%' OR lower(error_message) LIKE '%permission%' OR lower(error_message) LIKE '%forbidden%' THEN 'auth'
                WHEN lower(error_message) LIKE '%network%' OR lower(error_message) LIKE '%connect%' THEN 'network'
                WHEN lower(error_message) LIKE '%provider%' OR lower(error_message) LIKE '%service%' OR lower(error_message) LIKE '%upstream%' THEN 'provider_error'
                ELSE 'other'
            END AS category
        FROM public.generation_jobs
        WHERE status IN ('failed', 'rejected') AND error_message IS NOT NULL
    ) categorized
    WHERE (SELECT private.is_admin())
    GROUP BY category;

CREATE VIEW public.admin_performance_latencies
WITH (security_barrier = true)
AS
    SELECT totals.*
    FROM (
        SELECT
            coalesce(
                round(
                    avg(EXTRACT(EPOCH FROM (j.completed_at - j.started_at)))
                    FILTER (WHERE j.status = 'completed' AND j.job_type IN ('generate', 'regenerate_full', 'regenerate_node') AND j.started_at IS NOT NULL AND j.completed_at IS NOT NULL)::numeric,
                    2
                ),
                0.0
            ) AS avg_generation_latency,
            coalesce(
                round(
                    avg(EXTRACT(EPOCH FROM (j.completed_at - j.started_at)))
                    FILTER (WHERE j.status = 'completed' AND j.job_type = 'chat_turn' AND j.started_at IS NOT NULL AND j.completed_at IS NOT NULL)::numeric,
                    2
                ),
                0.0
            ) AS avg_chat_turn_latency
        FROM public.generation_jobs j
    ) totals
    WHERE (SELECT private.is_admin());

-- =====================================================================
-- End of schema
-- =====================================================================
