"""Targeted unit tests covering all deployment review fixes implemented on main."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import main
import pytest
from contracts.models import GenerationResult
from core.supabase import current_user_id
from fastapi.testclient import TestClient
from maps.graph_validator import reconcile_root_node_types, validate_graph_structure
from services.branch_regen import prepare_locked_branch_regeneration

from db.repository import ActiveJobAlreadyExists, replace_map_graph, replace_node_branch, search_maps


def _tx_pool():
    pool = MagicMock()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=None)
    conn.fetchval = AsyncMock(return_value=1)
    conn.fetch = AsyncMock(return_value=[])
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock()

    tx = MagicMock()
    tx.__aenter__ = AsyncMock(return_value=conn)
    tx.__aexit__ = AsyncMock(return_value=None)
    conn.transaction.return_value = tx

    acq = MagicMock()
    acq.__aenter__ = AsyncMock(return_value=conn)
    acq.__aexit__ = AsyncMock(return_value=None)
    pool.acquire.return_value = acq
    return pool, conn


def test_2_conflict_handlers_cap_failed_progress_at_99():
    """#2: Conflict handlers in report_complete never write progress_percent=100 with status='failed'."""
    uid = uuid4()
    for jtype in ("regenerate_node", "regenerate_full"):
        job_id, map_id, node_id = uuid4(), uuid4(), uuid4()
        raw_token = f"tok-{jtype}"
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        pool, conn = _tx_pool()

        async def _fetchrow(
            query,
            *args,
            jid=job_id,
            mid=map_id,
            jt=jtype,
            th=token_hash,
            nid=node_id,
        ):
            if (
                "callback_token_hash" in query
                or "base_map_version" not in query
                and "FROM public.generation_jobs" in query
                and "FOR UPDATE" not in query
            ):
                return {
                    "id": jid,
                    "map_id": mid,
                    "job_type": jt,
                    "status": "running",
                    "callback_token_hash": th,
                }
            if "FROM public.mind_maps" in query:
                return {"version": 5}
            if "FROM public.generation_jobs" in query and "FOR UPDATE" in query:
                return {
                    "id": jid,
                    "map_id": mid,
                    "job_type": jt,
                    "target_node_id": nid if jt == "regenerate_node" else None,
                    "base_map_version": 2,
                    "status": "running",
                    "started_at": datetime.now(UTC),
                }
            if "FROM public.nodes" in query:
                return {"id": nid, "label": "Node"}
            return {"id": uuid4()}

        pool.fetchrow = AsyncMock(side_effect=_fetchrow)
        conn.fetchrow = AsyncMock(side_effect=_fetchrow)
        conn.fetchval = AsyncMock(return_value=uid)
        main.app.state.pool = pool

        result = GenerationResult(job_id=job_id, map_id=map_id, status="completed", expected_map_version=2)
        resp = TestClient(main.app).post(
            f"/internal/jobs/{job_id}/complete",
            json=result.model_dump(mode="json"),
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "conflict_skipped"
        sqls = [c[0][0] for c in conn.execute.call_args_list if "UPDATE public.generation_jobs" in c[0][0]]
        assert len(sqls) == 1
        assert "LEAST(COALESCE(progress_percent, 0), 99)" in sqls[0]
        assert "progress_percent = 100" not in sqls[0]


@pytest.mark.asyncio
async def test_4_displaced_jobs_use_lifecycle_valid_status_and_progress():
    """#4: replace_map_graph and replace_node_branch map pending->rejected(0) and running->failed(<=99)."""
    map_id, target_id, child_id, job_id = uuid4(), uuid4(), uuid4(), uuid4()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value={"version": 2})
    conn.fetchval = AsyncMock(return_value=2)
    conn.fetch = AsyncMock(return_value=[])
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock()

    await replace_map_graph(conn, map_id=map_id, source_job_id=job_id, nodes=[], edges=[])
    full_sql = next(c[0][0] for c in conn.execute.call_args_list if "UPDATE public.generation_jobs" in c[0][0])
    assert "WHEN started_at IS NULL THEN 'rejected' ELSE 'failed'" in full_sql
    assert "WHEN started_at IS NULL THEN 0" in full_sql

    conn.execute.reset_mock()
    conn.fetch = AsyncMock(return_value=[{"id": uuid4(), "source_node_id": target_id, "target_node_id": child_id}])
    await replace_node_branch(
        conn, map_id=map_id, target_node_id=target_id, source_job_id=job_id, new_nodes=[], new_edges=[]
    )
    branch_sql = next(c[0][0] for c in conn.execute.call_args_list if "UPDATE public.generation_jobs" in c[0][0])
    assert "WHEN started_at IS NULL THEN 'rejected' ELSE 'failed'" in branch_sql
    assert "WHEN started_at IS NULL THEN 0" in branch_sql


@pytest.mark.asyncio
async def test_3_replace_node_branch_skips_preserved_descendants_dedups_edges_and_rejects_boundary():
    """#3: Preserved DAG descendants are not re-inserted, duplicate edges are skipped, foreign existing IDs fail."""
    map_id = uuid4()
    root_id, ext_id, target_id = uuid4(), uuid4(), uuid4()
    shared_id, grand_id, isolated_id, new_child_id, source_job = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    existing_edges = [
        {"id": uuid4(), "source_node_id": root_id, "target_node_id": target_id},
        {"id": uuid4(), "source_node_id": root_id, "target_node_id": ext_id},
        {"id": uuid4(), "source_node_id": target_id, "target_node_id": isolated_id},
        {"id": uuid4(), "source_node_id": target_id, "target_node_id": shared_id},
        {"id": uuid4(), "source_node_id": ext_id, "target_node_id": shared_id},
        {"id": uuid4(), "source_node_id": shared_id, "target_node_id": grand_id},
    ]

    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value={"version": 1})
    conn.fetchval = AsyncMock(return_value=2)
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock()
    conn.fetch = AsyncMock(
        side_effect=[
            existing_edges,
            [],  # candidate_insert_ids collision check returns 0 rows
        ]
    )

    await replace_node_branch(
        conn,
        map_id=map_id,
        target_node_id=target_id,
        source_job_id=source_job,
        new_nodes=[
            {"id": target_id, "label": "Target Updated"},
            {"id": shared_id, "label": "Shared Overwrite Attempt"},
            {"id": new_child_id, "label": "Fresh Child", "node_type": "root"},  # root should normalize to default
        ],
        new_edges=[
            {"source_node_id": target_id, "target_node_id": new_child_id, "label": "has"},
            {"source_node_id": target_id, "target_node_id": shared_id, "label": "relinks"},
            {"source_node_id": shared_id, "target_node_id": grand_id, "label": "dup_retained"},
        ],
    )

    inserted_nodes = conn.executemany.call_args_list[0][0][1]
    inserted_ids = {row[0] for row in inserted_nodes}
    assert inserted_ids == {new_child_id}
    assert shared_id not in inserted_ids
    assert target_id not in inserted_ids
    assert inserted_nodes[0][8] == "default"

    inserted_edges = conn.executemany.call_args_list[1][0][1]
    inserted_pairs = {(row[2], row[3]) for row in inserted_edges}
    assert (shared_id, grand_id) not in inserted_pairs  # retained edge not duplicated
    assert (target_id, shared_id) in inserted_pairs
    assert (target_id, new_child_id) in inserted_pairs

    # Unexpected existing node outside branch (e.g. root_id) must raise explicit boundary violation
    conn.fetch = AsyncMock(side_effect=[existing_edges, [{"id": root_id}]])
    with pytest.raises(ValueError, match="boundary violation"):
        await replace_node_branch(
            conn,
            map_id=map_id,
            target_node_id=target_id,
            source_job_id=source_job,
            new_nodes=[{"id": root_id, "label": "Hijack Root"}],
            new_edges=[],
        )


@pytest.mark.asyncio
async def test_5_branch_prep_locks_before_reading_and_persists_base_map_version():
    """#5: prepare_locked_branch_regeneration acquires lock before listing nodes/edges and saves base_map_version."""
    map_id, node_id, uid, job_id = uuid4(), uuid4(), uuid4(), uuid4()
    events: list[str] = []
    pool, conn = _tx_pool()

    async def fake_lock(c, m):
        events.append("lock")
        return 7

    async def fake_nodes(c, m):
        events.append("nodes")
        return [{"id": node_id, "label": "Branch", "node_type": "branch", "version": 3}]

    async def fake_edges(c, m):
        events.append("edges")
        return []

    ops = MagicMock()
    ops.transaction = MagicMock(return_value=conn.transaction.return_value)
    ops.lock_map_for_mutation = AsyncMock(side_effect=fake_lock)
    ops.get_node_by_id = AsyncMock(return_value={"id": node_id, "label": "Branch", "version": 3})
    ops.has_active_node_job = AsyncMock(return_value=False)
    ops.has_active_job = AsyncMock(return_value=False)
    ops.list_map_edges = AsyncMock(side_effect=fake_edges)
    ops.list_map_nodes = AsyncMock(side_effect=fake_nodes)
    ops.list_node_comments = AsyncMock(return_value=[])
    ops.get_or_create_chat_thread = AsyncMock(return_value=uuid4())
    ops.insert_chat_message = AsyncMock(return_value=uuid4())
    ops.create_generation_job = AsyncMock()
    ops.create_map_snapshot = AsyncMock(return_value=uuid4())

    # Replace conn.transaction context manager to yield conn inside pool acquire
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_tx(_pool):
        yield conn

    ops.transaction = fake_tx

    res = await prepare_locked_branch_regeneration(
        pool,
        map_id=map_id,
        node_id=node_id,
        user_id=uid,
        job_id=job_id,
        callback_token_hash="hash",
        instruction_override="Refine",
        use_comment_fallback=False,
        ops=ops,
    )
    assert events[0] == "lock"
    assert res["expected_map_version"] == 7
    assert any("SET base_map_version = $2" in c[0][0] and c[0][2] == 7 for c in conn.execute.call_args_list)


def test_6_report_progress_returns_409_on_terminal_or_zero_rows():
    """#6: /internal/jobs/{id}/progress returns 409 for already terminal jobs or 0-row UPDATEs."""
    job_id, map_id = uuid4(), uuid4()
    raw_token = "prog-token"
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    pool = MagicMock()
    pool.fetchrow = AsyncMock(
        return_value={
            "id": job_id,
            "map_id": map_id,
            "job_type": "generate",
            "status": "running",
            "callback_token_hash": token_hash,
        }
    )
    pool.execute = AsyncMock(return_value="UPDATE 0")
    main.app.state.pool = pool

    resp = TestClient(main.app).post(
        f"/internal/jobs/{job_id}/progress",
        json={"progress_percent": 40},
        headers={"Authorization": f"Bearer {raw_token}"},
    )
    assert resp.status_code == 409


def test_10_edge_patch_and_delete_reject_orphans():
    """#10: Single edge PATCH/DELETE returns 422 if it detaches a child's last incoming edge."""
    uid, map_id, edge_id = uuid4(), uuid4(), uuid4()
    root_id, child_id = uuid4(), uuid4()
    pool, conn = _tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    pool.fetchrow = AsyncMock(return_value={"id": edge_id, "source_node_id": root_id, "target_node_id": child_id})
    conn.fetchrow = AsyncMock(
        return_value={"id": edge_id, "map_id": map_id, "source_node_id": root_id, "target_node_id": child_id}
    )
    conn.execute = AsyncMock(return_value="DELETE 1")
    # After edge deletion, nodes remain [root, child] with edges=[] -> orphan!
    conn.fetch = AsyncMock(
        side_effect=[
            [
                {"id": root_id, "map_id": map_id, "label": "Root", "node_type": "root"},
                {"id": child_id, "map_id": map_id, "label": "Child", "node_type": "default"},
            ],
            [],
        ]
    )
    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.state.pool = pool
    try:
        resp = TestClient(main.app).delete(f"/api/maps/{map_id}/edges/{edge_id}")
        assert resp.status_code == 422
        assert resp.json()["detail"]["error"] == "GraphValidationError"
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)


def test_11_12_24_graph_and_map_contract_validation():
    """#11, #12, #24: Half snapshots, missing expected_version, null edge endpoints, and unsupported metadata reject cleanly."""
    uid, map_id, edge_id, n1, n2 = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    pool, conn = _tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.state.pool = pool
    client = TestClient(main.app)
    try:
        # #11: wholesale without expected_version -> 422
        r1 = client.patch(
            f"/api/maps/{map_id}/graph",
            json={"nodes": [{"id": str(n1), "label": "Root"}], "edges": []},
        )
        assert r1.status_code == 422

        # #11: incomplete half snapshot -> 422
        r2 = client.patch(
            f"/api/maps/{map_id}/graph",
            json={"expected_version": 1, "nodes": [{"id": str(n1), "label": "Root"}]},
        )
        assert r2.status_code == 422

        # #11: public validate_graph=False cannot create disconnected nodes
        conn.fetchval = AsyncMock(return_value=2)
        conn.fetchrow = AsyncMock(
            return_value={
                "id": n2,
                "map_id": map_id,
                "label": "Orphan",
                "description": None,
                "pos_x": 0.0,
                "pos_y": 0.0,
                "background_color": "#ffffff",
                "text_color": "#000000",
                "width": 160.0,
                "height": 60.0,
                "node_type": "default",
                "source_job_id": None,
                "node_data": {},
                "version": 1,
                "created_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
            }
        )
        conn.fetch = AsyncMock(
            side_effect=[
                [{"id": n1, "map_id": map_id, "label": "R"}, {"id": n2, "map_id": map_id, "label": "Orphan"}],
                [],
            ]
        )
        r3 = client.put(
            f"/api/maps/{map_id}/graph",
            json={"expected_version": 1, "validate_graph": False, "create_nodes": [{"id": str(n2), "label": "Orphan"}]},
        )
        assert r3.status_code == 422

        # #12: explicit null endpoints on single & batch edge PATCH -> 422 (while label:null stays valid)
        r4 = client.patch(f"/api/maps/{map_id}/edges/{edge_id}", json={"source_node_id": None})
        assert r4.status_code == 422
        r5 = client.patch(
            f"/api/maps/{map_id}/graph",
            json={"expected_version": 1, "update_edges": [{"id": str(edge_id), "target_node_id": None}]},
        )
        assert r5.status_code == 422

        # #24: unsupported tags/theme rejected alone AND mixed with title
        r6 = client.patch(f"/api/maps/{map_id}", json={"tags": ["study"]})
        assert r6.status_code == 422
        r7 = client.patch(f"/api/maps/{map_id}", json={"title": "Valid", "theme": "dark"})
        assert r7.status_code == 422
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)


def test_13_generate_translates_active_job_race_to_409():
    """#13: Duplicate concurrent generate translates ActiveJobAlreadyExists to HTTP 409."""
    uid, map_id = uuid4(), uuid4()
    pool, conn = _tx_pool()
    pool.fetchval = AsyncMock(side_effect=[True, None, False])  # owner, no nodes, has_active_job=False
    conn.fetchrow = AsyncMock(return_value={"id": uuid4()})

    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.state.pool = pool
    try:
        with (
            patch("maps.routes.limiter.check", AsyncMock()),
            patch("maps.routes.create_generation_job", AsyncMock(side_effect=ActiveJobAlreadyExists("dup"))),
        ):
            resp = TestClient(main.app).post(f"/api/maps/{map_id}/generate", data={"topic": "Graphs"})
        assert resp.status_code == 409
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)


@pytest.mark.asyncio
async def test_18_19_queries_exclude_chat_turn_and_include_detail_job_metadata():
    """#18 & #19: list_maps, search_maps, and get_map exclude chat_turn and expose latest_job_* fields."""
    uid, map_id = uuid4(), uuid4()
    pool, _conn = _tx_pool()
    pool.fetch = AsyncMock(return_value=[])
    pool.fetchval = AsyncMock(return_value=True)
    pool.fetchrow = AsyncMock(
        return_value={
            "id": map_id,
            "title": "Demo",
            "is_public": False,
            "version": 1,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
            "view_x": 0.0,
            "view_y": 0.0,
            "view_zoom": 1.0,
            "latest_job_id": uuid4(),
            "latest_job_status": "running",
            "latest_job_progress": 50,
            "latest_job_type": "generate",
        }
    )

    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.state.pool = pool
    try:
        client = TestClient(main.app)
        list_resp = client.get("/api/maps")
        assert list_resp.status_code == 200
        list_sql = pool.fetch.call_args[0][0]
        assert "job_type IN ('generate', 'regenerate_full', 'regenerate_node')" in list_sql
        assert "(status IN ('pending', 'running')) DESC" in list_sql

        detail_resp = client.get(f"/api/maps/{map_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["latest_job_type"] == "generate"
        detail_sql = pool.fetchrow.call_args[0][0]
        assert "job_type IN ('generate', 'regenerate_full', 'regenerate_node')" in detail_sql
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)

    mock_conn = MagicMock()
    mock_conn.fetch = AsyncMock(return_value=[])
    await search_maps(mock_conn, user_id=uid, query="demo")
    search_sql = mock_conn.fetch.call_args[0][0]
    assert "job_type IN ('generate', 'regenerate_full', 'regenerate_node')" in search_sql


def test_25_root_reconciliation_and_structural_root_guards():
    """#25: Completion reconciles root node_type, validator blocks second roots, routes protect structural root."""
    r_id, c_id = uuid4(), uuid4()
    nodes = [
        {"id": str(r_id), "label": "Core", "node_type": "default"},
        {"id": str(c_id), "label": "Child", "node_type": "root"},  # mistakenly marked root
    ]
    edges = [{"source_node_id": str(r_id), "target_node_id": str(c_id)}]

    # Validator rejects 'root' tag on non-root child
    errs = validate_graph_structure(nodes, edges)
    assert any("cannot be designated as 'root'" in e for e in errs)

    # Reconciler fixes root to 'root' and non-root to 'default'
    reconcile_root_node_types(nodes, edges)
    assert nodes[0]["node_type"] == "root"
    assert nodes[1]["node_type"] == "default"
    assert validate_graph_structure(nodes, edges) == []

    # Delete node route blocks deleting structural root on an all-default multi-node map
    uid, map_id = uuid4(), uuid4()
    pool, conn = _tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    conn.fetchrow = AsyncMock(return_value={"id": r_id, "map_id": map_id, "node_type": "default"})
    conn.fetch = AsyncMock(
        side_effect=[
            [{"id": uuid4(), "source_node_id": r_id, "target_node_id": c_id}],
            [{"id": r_id, "node_type": "default"}, {"id": c_id, "node_type": "default"}],
        ]
    )
    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.state.pool = pool
    try:
        resp = TestClient(main.app).delete(f"/api/maps/{map_id}/nodes/{r_id}?cascade=true")
        assert resp.status_code == 400
        assert "central root" in resp.json()["detail"].lower()
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
