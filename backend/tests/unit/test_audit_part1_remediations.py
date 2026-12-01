"""Unit tests for Part 1 Audit Remediations (R01, R02, R03, R06, R07, R09, R10)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import main
import pytest
from core.supabase import current_user_id
from fastapi.testclient import TestClient
from maps.graph_validator import get_removable_subtree_ids
from services.mindmap_service import MindMapBackendService
from services.queue import create_redis_pool
from uploads.service import delete_map_storage_files

from db.repository import create_map_snapshot, replace_node_branch


def _fake_tx_pool():
    pool = MagicMock()
    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value={"version": 1})
    conn.fetchval = AsyncMock(return_value=1)
    conn.fetch = AsyncMock(return_value=[])
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock()

    tx = MagicMock()
    tx.__aenter__ = AsyncMock(return_value=conn)
    tx.__aexit__ = AsyncMock(return_value=None)
    conn.transaction.return_value = tx

    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=conn)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool.acquire.return_value = acquire
    return pool, conn


# ---------------------------------------------------------------------------
# R01: Shared descendants and their subtrees survive branch replacement & cascade delete
# ---------------------------------------------------------------------------


def test_r01_get_removable_subtree_preserves_diamond_with_two_level_tail():
    root, a, b, s, t, x = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    edges = [
        {"source_node_id": root, "target_node_id": a},
        {"source_node_id": root, "target_node_id": b},
        {"source_node_id": a, "target_node_id": s},
        {"source_node_id": a, "target_node_id": x},
        {"source_node_id": b, "target_node_id": s},
        {"source_node_id": s, "target_node_id": t},
    ]

    removable_regen, preserved_regen = get_removable_subtree_ids(edges, a, include_target=False)
    assert removable_regen == {x}
    assert preserved_regen == {s, t}

    removable_cascade, preserved_cascade = get_removable_subtree_ids(edges, a, include_target=True)
    assert removable_cascade == {a, x}
    assert preserved_cascade == {s, t}


@pytest.mark.asyncio
async def test_r01_replace_node_branch_preserves_shared_descendant_tail():
    map_id = uuid4()
    root, a, b, s, t, x = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    edges = [
        {"source_node_id": root, "target_node_id": a},
        {"source_node_id": root, "target_node_id": b},
        {"source_node_id": a, "target_node_id": s},
        {"source_node_id": a, "target_node_id": x},
        {"source_node_id": b, "target_node_id": s},
        {"source_node_id": s, "target_node_id": t},
    ]

    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value={"version": 3})
    conn.fetch = AsyncMock(return_value=edges)
    conn.fetchval = AsyncMock(return_value=4)
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock()

    await replace_node_branch(
        conn,
        map_id=map_id,
        target_node_id=a,
        source_job_id=uuid4(),
        new_nodes=[{"id": uuid4(), "label": "Replacement"}],
        new_edges=[],
    )

    node_deletes = [c for c in conn.execute.call_args_list if "DELETE FROM public.nodes" in c[0][0]]
    assert len(node_deletes) == 1
    deleted_ids = set(node_deletes[0][0][2])
    assert deleted_ids == {x}
    assert s not in deleted_ids
    assert t not in deleted_ids

    edge_deletes = [c for c in conn.execute.call_args_list if "DELETE FROM public.edges" in c[0][0]]
    assert len(edge_deletes) == 1
    # S -> T must not be targeted as an internal cross-edge deletion
    edge_args = edge_deletes[0][0]
    assert s not in set(edge_args[3])
    assert t not in set(edge_args[3])


def test_r01_cascade_delete_preserves_shared_tail_and_blocks_root():
    map_id = uuid4()
    uid = uuid4()
    root, a, b, s, t, x = uuid4(), uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    edges = [
        {"id": uuid4(), "source_node_id": root, "target_node_id": a},
        {"id": uuid4(), "source_node_id": root, "target_node_id": b},
        {"id": uuid4(), "source_node_id": a, "target_node_id": s},
        {"id": uuid4(), "source_node_id": a, "target_node_id": x},
        {"id": uuid4(), "source_node_id": b, "target_node_id": s},
        {"id": uuid4(), "source_node_id": s, "target_node_id": t},
    ]

    pool, conn = _fake_tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    active_node_type = {"node_type": "branch", "id": a}

    async def _node_fetchrow(sql, *args):
        if "FROM public.nodes" in sql:
            return {"id": active_node_type["id"], "map_id": map_id, "node_type": active_node_type["node_type"]}
        return {"version": 2}

    conn.fetchrow = AsyncMock(side_effect=_node_fetchrow)
    conn.fetch = AsyncMock(return_value=edges)
    conn.fetchval = AsyncMock(return_value=3)

    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    main.app.dependency_overrides[current_user_id] = lambda: uid
    client = TestClient(main.app)
    try:
        res = client.delete(f"/api/maps/{map_id}/nodes/{a}?cascade=true")
        assert res.status_code == 200
        deleted_ids = set(res.json()["deleted_node_ids"])
        assert deleted_ids == {str(a), str(x)}
        assert str(s) not in deleted_ids
        assert str(t) not in deleted_ids

        # Root deletion is rejected
        active_node_type["id"] = root
        active_node_type["node_type"] = "root"
        root_res = client.delete(f"/api/maps/{map_id}/nodes/{root}?cascade=true")
        assert root_res.status_code == 400
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R02: Snapshot persistence propagates failures instead of returning fake UUID
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r02_create_map_snapshot_propagates_insert_failure():
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    conn.fetchval = AsyncMock(side_effect=RuntimeError("constraint violation"))

    with pytest.raises(RuntimeError, match="constraint violation"):
        await create_map_snapshot(conn, map_id=uuid4(), reason="Manual snapshot")


def test_r02_manual_snapshot_endpoint_fails_when_insert_fails():
    map_id = uuid4()
    uid = uuid4()
    pool, conn = _fake_tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    conn.fetchval = AsyncMock(side_effect=RuntimeError("db write failed"))

    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    main.app.dependency_overrides[current_user_id] = lambda: uid
    client = TestClient(main.app, raise_server_exceptions=False)
    try:
        res = client.post(f"/api/maps/{map_id}/snapshots", json={"reason": "manual"})
        assert res.status_code == 500
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


def test_r02_chat_action_confirm_aborts_on_snapshot_failure():
    from types import SimpleNamespace

    from chat.dependencies import get_mindmap_service
    from core.supabase import get_current_user

    map_id = uuid4()
    msg_id = uuid4()
    uid = uuid4()

    pool = MagicMock()
    pool.fetchrow = AsyncMock(
        return_value={
            "id": msg_id,
            "role": "assistant",
            "content": "Proposal",
            "user_id": uid,
            "map_id": map_id,
            "is_confirmed": False,
            "metadata": None,
            "created_at": None,
            "proposed_action": {
                "action_type": "edit_proposal",
                "parameters": {"create_nodes": [{"label": "New Node"}]},
            },
        }
    )
    pool.fetch = AsyncMock(return_value=[])
    pool.fetchval = AsyncMock(side_effect=[msg_id, RuntimeError("snapshot constraint error")])
    pool.execute = AsyncMock()

    mock_service = MagicMock()
    mock_service.batch_update_graph = AsyncMock()

    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    main.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=str(uid))
    main.app.dependency_overrides[get_mindmap_service] = lambda: mock_service
    client = TestClient(main.app, raise_server_exceptions=False)
    try:
        res = client.post(f"/api/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
        assert res.status_code == 500
        mock_service.batch_update_graph.assert_not_awaited()
        assert any("execution_status" in c[0][0] and "failed" in c[0][0] for c in pool.execute.call_args_list)
    finally:
        main.app.dependency_overrides.pop(get_current_user, None)
        main.app.dependency_overrides.pop(get_mindmap_service, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R03: Chat whole-map regeneration locks map and sets base_map_version
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r03_regenerate_full_locks_map_and_persists_base_map_version():
    map_id = uuid4()
    uid = uuid4()
    job_id = uuid4()

    pool = MagicMock()
    pool.fetchval = AsyncMock(return_value=1)
    redis = MagicMock()

    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value={"version": 7})
    conn.execute = AsyncMock()
    fake_job = MagicMock(id=job_id)

    @asynccontextmanager
    async def _fake_tx(_p):
        yield conn

    service = MindMapBackendService(pool=pool, generator=MagicMock(), redis_pool=redis)
    with (
        patch("services.mindmap_service.transaction", side_effect=_fake_tx),
        patch("services.mindmap_service.get_or_create_chat_thread", AsyncMock(return_value=uuid4())),
        patch("services.mindmap_service.insert_chat_message", AsyncMock(return_value=uuid4())),
        patch("services.mindmap_service.create_generation_job", AsyncMock(return_value=fake_job)),
        patch("services.mindmap_service.create_map_snapshot", AsyncMock(return_value=uuid4())),
        patch("services.mindmap_service.enqueue_generation_job", AsyncMock(return_value="job-q")),
    ):
        res = await service.regenerate_full(map_id=map_id, user_id=uid, instruction="Reorganize map")
        assert res["status"] == "enqueued"

    version_updates = [c for c in conn.execute.call_args_list if "SET base_map_version = $2" in c[0][0]]
    assert len(version_updates) == 1
    assert version_updates[0][0][1] == job_id
    assert version_updates[0][0][2] == 7

    seed_sql = pool.fetchval.call_args[0][0]
    assert "'docx'" in seed_sql and "'pptx'" in seed_sql


# ---------------------------------------------------------------------------
# R06 & R07: Map deletion durability, storage error propagation & pagination
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r07_delete_map_storage_propagates_discovery_errors_and_paginates():
    uid = uuid4()
    map_id = uuid4()

    # 1. DB discovery failure propagates
    bad_pool = MagicMock()
    bad_pool.fetch = AsyncMock(side_effect=RuntimeError("db down"))
    with pytest.raises(RuntimeError, match="Storage discovery DB query failed"):
        await delete_map_storage_files(user_id=uid, map_id=map_id, pool=bad_pool)

    # 2. Storage listing failure propagates
    good_pool = MagicMock()
    good_pool.fetch = AsyncMock(return_value=[])
    mock_storage = MagicMock()
    mock_bucket = MagicMock()
    mock_bucket.list.side_effect = RuntimeError("storage 503")
    mock_storage.from_.return_value = mock_bucket
    with (
        patch("uploads.service.admin.storage", mock_storage),
        pytest.raises(RuntimeError, match="Storage discovery failed"),
    ):
        await delete_map_storage_files(user_id=uid, map_id=map_id, pool=good_pool)

    # 3. Multi-page prefix pagination deletes all >100 items
    page1 = [{"name": f"file_{i}.pdf", "id": f"id-{i}"} for i in range(100)]
    page2 = [{"name": "file_100.pdf", "id": "id-100"}]
    paged_bucket = MagicMock()
    paged_bucket.list.side_effect = [page1, page2]
    paged_bucket.remove.return_value = []
    paged_storage = MagicMock()
    paged_storage.from_.return_value = paged_bucket

    with patch("uploads.service.admin.storage", paged_storage):
        deleted = await delete_map_storage_files(user_id=uid, map_id=map_id, pool=good_pool)
        assert len(deleted) == 101
        assert paged_bucket.remove.call_count == 2


def test_r06_delete_map_persists_pending_vector_cleanup_and_enqueues_job():
    map_id = uuid4()
    uid = uuid4()
    pool, conn = _fake_tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    mock_redis = MagicMock()
    mock_redis.enqueue_job = AsyncMock(return_value=MagicMock())

    orig_pool = getattr(main.app.state, "pool", None)
    orig_redis = getattr(main.app.state, "redis_pool", None)
    main.app.state.pool = pool
    main.app.state.redis_pool = mock_redis
    main.app.dependency_overrides[current_user_id] = lambda: uid
    client = TestClient(main.app)
    try:
        with patch("maps.routes.delete_map_storage_files", AsyncMock(return_value=[])):
            res = client.delete(f"/api/maps/{map_id}")
        assert res.status_code == 200
        sqls = [c[0][0] for c in conn.execute.call_args_list]
        assert any("INSERT INTO public.pending_vector_cleanups" in s for s in sqls)
        assert any("DELETE FROM public.mind_maps WHERE id = $1" in s for s in sqls)
        mock_redis.enqueue_job.assert_awaited_once_with(
            "delete_account_map_vectors",
            [str(map_id)],
            _job_id=f"map-vectors:{map_id}",
        )
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool
        main.app.state.redis_pool = orig_redis


# ---------------------------------------------------------------------------
# R09: POST /edges checks topology inside the map lock transaction
# ---------------------------------------------------------------------------


def test_r09_create_edge_checks_cycle_under_lock():
    map_id = uuid4()
    uid = uuid4()
    src_id = uuid4()
    tgt_id = uuid4()

    pool, conn = _fake_tx_pool()
    pool.fetchval = AsyncMock(return_value=1)
    pool.fetchrow = AsyncMock(side_effect=AssertionError("pool.fetchrow must not be called outside lock"))
    pool.fetch = AsyncMock(side_effect=AssertionError("pool.fetch must not be called outside lock"))

    async def _edge_fetchrow(sql, *args):
        if "FROM public.nodes" in sql:
            return {"id": args[0]}
        if "INSERT INTO public.edges" in sql:
            return {
                "id": args[0],
                "map_id": args[1],
                "source_node_id": args[2],
                "target_node_id": args[3],
                "label": args[4],
            }
        return {"version": 1}

    conn.fetchrow = AsyncMock(side_effect=_edge_fetchrow)
    conn.fetch = AsyncMock(return_value=[])
    conn.fetchval = AsyncMock(return_value=2)

    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    main.app.dependency_overrides[current_user_id] = lambda: uid
    client = TestClient(main.app)
    try:
        res = client.post(
            f"/api/maps/{map_id}/edges",
            json={"source_node_id": str(src_id), "target_node_id": str(tgt_id), "label": "k"},
        )
        assert res.status_code == 201
        assert UUID(res.json()["map_id"]) == map_id
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R10: Redis URL credentials scrubbed from application logs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r10_create_redis_pool_redacts_credentials_from_logs(caplog):
    secret_dsn = "rediss://default:super-secret-upstash-password@us1-example.upstash.io:6379/0"
    caplog.set_level(logging.INFO)

    with patch("services.queue.create_pool", AsyncMock(return_value=MagicMock())):
        await create_redis_pool(secret_dsn)

    with patch("services.queue.create_pool", AsyncMock(side_effect=ConnectionError("refused"))):
        await create_redis_pool(secret_dsn)

    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "super-secret-upstash-password" not in joined
    assert "rediss://" in joined
    assert "(tls)" in joined
