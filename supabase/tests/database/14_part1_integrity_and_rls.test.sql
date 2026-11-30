-- Part 1 Audit pgTAP Tests: R04 bucket allowlist, R05 suspension RLS, R06 pending_vector_cleanups
BEGIN;
CREATE EXTENSION IF NOT EXISTS pgtap WITH SCHEMA extensions;
SELECT plan(10);

SELECT has_table('public', 'pending_vector_cleanups', 'pending_vector_cleanups table exists');
SELECT ok(
    NOT has_table_privilege('authenticated', 'public.pending_vector_cleanups', 'SELECT'),
    'authenticated clients cannot read pending_vector_cleanups'
);

INSERT INTO auth.users (id, email) VALUES
    ('a9900000-0000-0000-0000-000000000001', 'suspended990@example.invalid'),
    ('a9900000-0000-0000-0000-000000000002', 'active990@example.invalid');

INSERT INTO public.mind_maps (id, user_id, title, is_public) VALUES
    ('b9900000-0000-0000-0000-000000000001', 'a9900000-0000-0000-0000-000000000001', 'Suspended map', false),
    ('b9900000-0000-0000-0000-000000000002', 'a9900000-0000-0000-0000-000000000002', 'Active public map', true);
INSERT INTO public.nodes (id, map_id, label) VALUES
    ('c9900000-0000-0000-0000-000000000001', 'b9900000-0000-0000-0000-000000000001', 'Suspended root'),
    ('c9900000-0000-0000-0000-000000000002', 'b9900000-0000-0000-0000-000000000002', 'Active root');
INSERT INTO public.node_comments (map_id, node_id, user_id, content) VALUES
    ('b9900000-0000-0000-0000-000000000001', 'c9900000-0000-0000-0000-000000000001',
     'a9900000-0000-0000-0000-000000000001', 'Suspended comment');

UPDATE public.profiles SET suspended_at = now()
WHERE id = 'a9900000-0000-0000-0000-000000000001';

-- 1. Suspended authenticated user cannot read own maps, nodes, comments, profiles, or call search_maps
SELECT set_config('request.jwt.claims',
    '{"sub":"a9900000-0000-0000-0000-000000000001","role":"authenticated"}', true);
SET LOCAL ROLE authenticated;

SELECT is((SELECT count(*)::int FROM public.mind_maps), 0, 'suspended user cannot SELECT maps');
SELECT is((SELECT count(*)::int FROM public.nodes), 0, 'suspended user cannot SELECT nodes');
SELECT is((SELECT count(*)::int FROM public.node_comments), 0, 'suspended user cannot SELECT node_comments');
SELECT is((SELECT count(*)::int FROM public.profiles), 0, 'suspended user cannot SELECT profiles');
SELECT is((SELECT count(*)::int FROM public.search_maps(
    'a9900000-0000-0000-0000-000000000001', 'Suspended', 10)), 0,
    'suspended user cannot query search_maps RPC');
SELECT throws_ok($$INSERT INTO public.mind_maps (user_id, title)
    VALUES ('a9900000-0000-0000-0000-000000000001', 'Blocked write')$$,
    '42501', null, 'suspended user cannot insert new mind_maps');

-- 2. Active authenticated user retains access
SELECT set_config('request.jwt.claims',
    '{"sub":"a9900000-0000-0000-0000-000000000002","role":"authenticated"}', true);
SELECT is((SELECT count(*)::int FROM public.mind_maps
           WHERE id = 'b9900000-0000-0000-0000-000000000002'), 1,
    'active user retains SELECT on own maps');

-- 3. Anon caller can still read is_public maps
RESET ROLE;
SET LOCAL ROLE anon;
SELECT is((SELECT count(*)::int FROM public.mind_maps
           WHERE id = 'b9900000-0000-0000-0000-000000000002'), 1,
    'anon caller still reads public maps');

SELECT * FROM finish();
ROLLBACK;
