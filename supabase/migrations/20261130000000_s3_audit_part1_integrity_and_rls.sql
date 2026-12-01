-- =====================================================================
-- Audit Part 1: Storage MIME Allowlist, Suspension RLS, and Vector Cleanup
-- Covers R04 (Office MIME types in seed-assets), R05 (is_active_account RLS + RPC),
-- and R06 (durable pending_vector_cleanups for map deletions).
-- =====================================================================

BEGIN;

-- ---------------------------------------------------------------------
-- R04: Align seed-assets bucket allowlist with backend DOCX/PPTX intake
-- ---------------------------------------------------------------------
UPDATE storage.buckets
   SET public = false,
       file_size_limit = 26214400,
       allowed_mime_types = array[
           'application/pdf',
           'image/png',
           'image/jpeg',
           'image/webp',
           'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
           'application/vnd.openxmlformats-officedocument.presentationml.presentation'
       ]
 WHERE id = 'seed-assets';

-- ---------------------------------------------------------------------
-- R05: Enforce private.is_active_account() across all user-facing tables
-- and SECURITY DEFINER search_maps RPC.
-- Note: Scoped TO authenticated so anon public map viewing remains intact.
-- ---------------------------------------------------------------------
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

-- ---------------------------------------------------------------------
-- R06: Track Pinecone namespaces of deleted maps for guaranteed cleanup
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.pending_vector_cleanups (
    map_id      uuid PRIMARY KEY,
    user_id     uuid NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_pending_vector_cleanups_user_id
    ON public.pending_vector_cleanups (user_id);

ALTER TABLE public.pending_vector_cleanups ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.pending_vector_cleanups FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON public.pending_vector_cleanups TO service_role;

COMMIT;
