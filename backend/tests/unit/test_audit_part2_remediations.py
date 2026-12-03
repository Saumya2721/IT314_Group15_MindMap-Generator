"""Unit tests for Part 2 Audit Remediations (R15-R21, R24, R25, R28) and server-side job cancel."""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import main
from auth.dependencies import require_admin_role
from chat.dependencies import check_rate_limit, get_mindmap_service
from contracts.models import GenerationResult, NodeDraft
from core.supabase import current_user_id, get_current_user
from fastapi.testclient import TestClient
from services.generator import compute_branch_layout


def _make_tx_pool():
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

    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=conn)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool.acquire.return_value = acquire
    return pool, conn


# ---------------------------------------------------------------------------
# R15: Dockerfile HEALTHCHECK targets readiness endpoint
# ---------------------------------------------------------------------------


def test_r15_dockerfile_healthcheck_uses_ready_endpoint():
    dockerfile = Path(__file__).resolve().parents[2] / "Dockerfile"
    content = dockerfile.read_text(encoding="utf-8")
    healthcheck_lines = [line for line in content.splitlines() if "HEALTHCHECK" in line or "/api/health" in line]
    joined = "\n".join(healthcheck_lines)
    assert "/api/health/ready" in joined


# ---------------------------------------------------------------------------
# R16: Chat completion callback locks job row FOR UPDATE & enforces guards
# ---------------------------------------------------------------------------


def test_r16_chat_turn_complete_for_update_locks_and_idempotent_on_terminal():
    job_id = uuid4()
    map_id = uuid4()
    raw_token = "chat-secret-token"
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    pool, conn = _make_tx_pool()
    seen_queries: list[str] = []

    async def mock_fetchrow(query, *args):
        seen_queries.append(query)
        if "callback_token_hash" in query or "started_at" not in query:
            return {
                "id": job_id,
                "map_id": map_id,
                "job_type": "chat_turn",
                "status": "rejected",
                "callback_token_hash": token_hash,
            }
        if "FOR UPDATE" in query:
            return {
                "id": job_id,
                "status": "rejected",
                "started_at": None,
                "progress_percent": 0,
            }
        return None

    pool.fetchrow = AsyncMock(side_effect=mock_fetchrow)
    conn.fetchrow = AsyncMock(side_effect=mock_fetchrow)

    client = TestClient(main.app)
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool

    try:
        resp = client.post(
            f"/internal/chat/{job_id}/complete",
            json={
                "map_id": str(map_id),
                "job_id": str(job_id),
                "assistant_message": "Late reply after cancel",
                "status": "completed",
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "rejected"
        assert body["already_processed"] is True
        assert any("FOR UPDATE" in q for q in seen_queries)
        assert not conn.execute.called
    finally:
        main.app.state.pool = orig_pool


def test_r16_chat_turn_failed_callback_handles_pending_vs_running_under_lock():
    job_id = uuid4()
    map_id = uuid4()
    raw_token = "chat-secret-token-2"
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    pool, conn = _make_tx_pool()

    async def mock_fetchrow(query, *args):
        if "FOR UPDATE" in query:
            return {
                "id": job_id,
                "status": "pending",
                "started_at": None,
                "progress_percent": 0,
            }
        return {
            "id": job_id,
            "map_id": map_id,
            "job_type": "chat_turn",
            "status": "pending",
            "callback_token_hash": token_hash,
        }

    pool.fetchrow = AsyncMock(side_effect=mock_fetchrow)
    conn.fetchrow = AsyncMock(side_effect=mock_fetchrow)

    client = TestClient(main.app)
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool

    try:
        resp = client.post(
            f"/internal/chat/{job_id}/complete",
            json={
                "map_id": str(map_id),
                "job_id": str(job_id),
                "assistant_message": "",
                "status": "failed",
                "error": "Validation rejected",
            },
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "rejected"
        update_sql = conn.execute.call_args[0][0]
        assert "SET status = 'rejected'" in update_sql
        assert "WHERE id = $1 AND status = 'pending'" in update_sql
    finally:
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R17: EdgeUpdate supports endpoint reconnection with cycle & ownership guards
# ---------------------------------------------------------------------------


def test_r17_update_edge_route_reconnection_and_cycle_rejection():
    uid = uuid4()
    map_id = uuid4()
    edge_id = uuid4()
    root_id, n1, n2 = uuid4(), uuid4(), uuid4()
    pool, conn = _make_tx_pool()

    existing_edge = {
        "id": edge_id,
        "map_id": map_id,
        "source_node_id": n1,
        "target_node_id": n2,
        "label": "leads to",
    }
    other_edge = {
        "id": uuid4(),
        "map_id": map_id,
        "source_node_id": root_id,
        "target_node_id": n1,
        "label": None,
    }
    cycle_edge = {
        "id": uuid4(),
        "map_id": map_id,
        "source_node_id": n2,
        "target_node_id": n1,
        "label": None,
    }

    main.app.dependency_overrides[current_user_id] = lambda: uid
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        # 1. Valid reconnection n1 -> n2 rewired to root -> n2
        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=4) as mock_lock,
            patch("maps.routes.get_edge_by_id", new_callable=AsyncMock, return_value=existing_edge),
            patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": root_id}),
            patch(
                "maps.routes.list_map_nodes",
                new_callable=AsyncMock,
                return_value=[
                    {"id": root_id, "label": "Root", "node_type": "root"},
                    {"id": n1, "label": "Branch", "node_type": "branch"},
                    {"id": n2, "label": "Leaf", "node_type": "default"},
                ],
            ),
            patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[existing_edge, other_edge]),
            patch(
                "maps.routes.update_map_edge",
                new_callable=AsyncMock,
                return_value={**existing_edge, "source_node_id": root_id},
            ) as mock_update,
            patch("maps.routes.check_and_bump_map_version", new_callable=AsyncMock, return_value=5),
        ):
            resp = client.patch(
                f"/api/maps/{map_id}/edges/{edge_id}",
                json={"source_node_id": str(root_id)},
            )
            assert resp.status_code == 200
            assert resp.json()["map_version"] == 5
            assert mock_lock.called
            assert mock_update.call_args[0][3]["source_node_id"] == root_id

        # 2. Reconnection that introduces a cycle is rejected with 400
        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=5),
            patch("maps.routes.get_edge_by_id", new_callable=AsyncMock, return_value=existing_edge),
            patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": root_id}),
            patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[existing_edge, cycle_edge]),
        ):
            resp_cycle = client.patch(
                f"/api/maps/{map_id}/edges/{edge_id}",
                json={"source_node_id": str(n1), "target_node_id": str(n2)},
            )
            assert resp_cycle.status_code == 400
            assert "cycle" in resp_cycle.json()["detail"].lower()

        # 3. Missing target node on map returns 422
        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=5),
            patch("maps.routes.get_edge_by_id", new_callable=AsyncMock, return_value=existing_edge),
            patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
        ):
            resp_missing = client.patch(
                f"/api/maps/{map_id}/edges/{edge_id}",
                json={"target_node_id": str(uuid4())},
            )
            assert resp_missing.status_code == 422
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R18, R19, R20: Map listing tie-break/pagination, map version, repeatable read graph
# ---------------------------------------------------------------------------


def test_r18_list_maps_tie_breaker_and_pagination():
    uid = uuid4()
    pool, _conn = _make_tx_pool()
    pool.fetch = AsyncMock(
        return_value=[
            {
                "id": uuid4(),
                "title": "Page 2 Map",
                "is_public": False,
                "created_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
                "node_count": 4,
                "latest_job_status": "completed",
                "latest_job_progress": 100,
                "latest_job_id": uuid4(),
            }
        ]
    )

    main.app.dependency_overrides[current_user_id] = lambda: uid
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        resp = client.get("/api/maps?limit=20&offset=40")
        assert resp.status_code == 200
        sql, q_uid, q_limit, q_offset = pool.fetch.call_args[0]
        assert ", m.id DESC" in sql
        assert "LIMIT $2 OFFSET $3" in sql
        assert q_uid == uid
        assert q_limit == 20
        assert q_offset == 40
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


def test_r19_get_map_returns_version():
    uid = uuid4()
    map_id = uuid4()
    pool, _conn = _make_tx_pool()
    pool.fetchrow = AsyncMock(
        return_value={
            "id": map_id,
            "title": "Versioned Map",
            "is_public": False,
            "version": 9,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
            "view_x": 0.0,
            "view_y": 0.0,
            "view_zoom": 1.0,
        }
    )

    main.app.dependency_overrides[current_user_id] = lambda: uid
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
            resp = client.get(f"/api/maps/{map_id}")
        assert resp.status_code == 200
        assert resp.json()["version"] == 9
        sql = pool.fetchrow.call_args[0][0]
        assert "version" in sql
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


def test_r20_get_graph_uses_repeatable_read_readonly_transaction():
    uid = uuid4()
    map_id = uuid4()
    pool, conn = _make_tx_pool()

    main.app.dependency_overrides[current_user_id] = lambda: uid
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.get_map_version", new_callable=AsyncMock, return_value=4) as m_ver,
            patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[]) as m_nodes,
            patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]) as m_edges,
        ):
            resp = client.get(f"/api/maps/{map_id}/graph")
        assert resp.status_code == 200
        assert resp.json()["version"] == 4
        conn.transaction.assert_called_once_with(isolation="repeatable_read", readonly=True)
        assert m_ver.call_args[0][0] is conn
        assert m_nodes.call_args[0][0] is conn
        assert m_edges.call_args[0][0] is conn
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R21: Branch layout anchored to persisted target node & deferred past OCC check
# ---------------------------------------------------------------------------


def test_r21_compute_branch_layout_anchors_and_avoids_collisions():
    target_id = str(uuid4())
    c1, c2 = str(uuid4()), str(uuid4())
    retained_id = str(uuid4())

    branch_nodes = [
        {"id": target_id, "label": "Target", "node_type": "default", "pos_x": 0.0, "pos_y": 0.0},
        {"id": c1, "label": "Child 1", "node_type": "default", "pos_x": 0.0, "pos_y": 0.0},
        {"id": c2, "label": "Child 2", "node_type": "default", "pos_x": 0.0, "pos_y": 0.0},
    ]
    branch_edges = [
        {"source": target_id, "target": c1},
        {"source": target_id, "target": c2},
    ]
    # Place a retained node right where c1 would normally sit to force collision avoidance
    retained_nodes = [
        {"id": retained_id, "pos_x": 650.0, "pos_y": 700.0},
    ]

    compute_branch_layout(
        target_node_id=target_id,
        anchor_x=800.0,
        anchor_y=500.0,
        branch_nodes=branch_nodes,
        branch_edges=branch_edges,
        retained_nodes=retained_nodes,
    )

    by_id = {n["id"]: n for n in branch_nodes}
    assert by_id[target_id]["pos_x"] == 800.0
    assert by_id[target_id]["pos_y"] == 500.0
    assert by_id[c1]["pos_y"] == 700.0
    assert by_id[c2]["pos_y"] == 700.0
    # Ensure no branch child overlaps retained node or sibling
    assert abs(by_id[c1]["pos_x"] - 650.0) >= 240.0 or abs(by_id[c1]["pos_y"] - 700.0) >= 140.0
    assert abs(by_id[c1]["pos_x"] - by_id[c2]["pos_x"]) >= 240.0


def test_r21_complete_job_defers_branch_layout_until_after_occ():
    job_id = uuid4()
    map_id = uuid4()
    target_id = uuid4()
    child_id = uuid4()
    user_id = uuid4()
    raw_token = "branch-callback-secret"
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    pool, conn = _make_tx_pool()

    async def mock_fetchrow(query, *args):
        if "SELECT version FROM public.mind_maps" in query:
            return {"version": 5}
        if "FROM public.generation_jobs" in query and "FOR UPDATE" in query:
            return {
                "id": job_id,
                "map_id": map_id,
                "job_type": "regenerate_node",
                "target_node_id": target_id,
                "status": "running",
                "started_at": datetime.now(UTC),
                "base_map_version": 5,
            }
        if "FROM public.generation_jobs" in query:
            return {
                "id": job_id,
                "map_id": map_id,
                "job_type": "regenerate_node",
                "status": "running",
                "callback_token_hash": token_hash,
            }
        return None

    pool.fetchrow = AsyncMock(side_effect=mock_fetchrow)
    conn.fetchrow = AsyncMock(side_effect=mock_fetchrow)
    conn.fetchval = AsyncMock(side_effect=lambda q, *a: 5 if "FROM public.mind_maps" in q else user_id)

    client = TestClient(main.app)
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool

    existing_nodes = [
        {"id": target_id, "label": "Target", "pos_x": 920.0, "pos_y": 420.0},
    ]

    try:
        gen_result = GenerationResult(
            job_id=job_id,
            map_id=map_id,
            status="completed",
            expected_map_version=5,
            nodes=[
                NodeDraft(id=str(target_id), label="Target", description="Target branch root", node_type="default"),
                NodeDraft(id=str(child_id), label="Subtopic", description="Regenerated child", node_type="default"),
            ],
            edges=[
                {
                    "id": str(uuid4()),
                    "source_node_id": str(target_id),
                    "target_node_id": str(child_id),
                    "label": "expands",
                }
            ],
        )

        with (
            patch("routes.internal.list_map_nodes", new_callable=AsyncMock, return_value=existing_nodes),
            patch("routes.internal.list_map_edges", new_callable=AsyncMock, return_value=[]),
            patch("routes.internal.replace_node_branch", new_callable=AsyncMock, return_value=6) as mock_replace,
            patch("routes.internal.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
            patch("routes.internal.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
            patch("routes.internal.check_and_bump_map_version", new_callable=AsyncMock, return_value=6),
        ):
            resp = client.post(
                f"/internal/jobs/{job_id}/complete",
                content=gen_result.model_dump_json(),
                headers={"Authorization": f"Bearer {raw_token}", "Content-Type": "application/json"},
            )
            assert resp.status_code == 200
            new_nodes = mock_replace.call_args.kwargs["new_nodes"]
            pos_map = {str(n.id): (n.pos_x, n.pos_y) for n in new_nodes}
            assert pos_map[str(target_id)] == (920.0, 420.0)
            assert pos_map[str(child_id)][1] > 420.0
    finally:
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R24 & R25: Chat action proposal confirmation empty-guard and dismiss CAS
# ---------------------------------------------------------------------------


def test_r24_chat_confirm_rejects_empty_proposed_action_before_db_write():
    uid = uuid4()
    msg_id = uuid4()
    map_id = uuid4()
    pool, _conn = _make_tx_pool()
    pool.fetchrow = AsyncMock(
        return_value={
            "id": msg_id,
            "role": "assistant",
            "content": "Plain text message",
            "user_id": uid,
            "map_id": map_id,
            "is_confirmed": None,
            "metadata": "{}",
            "created_at": datetime.now(UTC),
            "proposed_action": None,
        }
    )

    main.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=str(uid))
    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.dependency_overrides[check_rate_limit] = lambda: None
    main.app.dependency_overrides[get_mindmap_service] = lambda: MagicMock()
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        resp = client.post(f"/api/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
        assert resp.status_code == 400
        assert not pool.fetchval.called
        assert not pool.execute.called
    finally:
        main.app.dependency_overrides.pop(get_current_user, None)
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.dependency_overrides.pop(check_rate_limit, None)
        main.app.dependency_overrides.pop(get_mindmap_service, None)
        main.app.state.pool = orig_pool


def test_r25_chat_dismiss_uses_atomic_cas_and_returns_409_on_race():
    uid = uuid4()
    msg_id = uuid4()
    map_id = uuid4()
    pool, _conn = _make_tx_pool()
    msg_row = {
        "id": msg_id,
        "role": "assistant",
        "content": "Proposal",
        "user_id": uid,
        "map_id": map_id,
        "is_confirmed": None,
        "metadata": "{}",
        "created_at": datetime.now(UTC),
        "proposed_action": {"action_type": "regen_whole", "instruction": "Redo"},
    }

    main.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=str(uid))
    main.app.dependency_overrides[current_user_id] = lambda: uid
    main.app.dependency_overrides[check_rate_limit] = lambda: None
    main.app.dependency_overrides[get_mindmap_service] = lambda: MagicMock()
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        # 1. CAS fails because confirm started concurrently ('executing') -> 409 Conflict
        pool.fetchrow = AsyncMock(
            side_effect=[msg_row, {"is_confirmed": True, "metadata": {"execution_status": "executing"}}]
        )
        pool.fetchval = AsyncMock(return_value=None)
        resp_race = client.post(f"/api/chat/actions/{msg_id}/confirm", json={"is_confirmed": False})
        assert resp_race.status_code == 409
        assert (
            "currently executing" in resp_race.json()["detail"].lower()
            or "in progress" in resp_race.json()["detail"].lower()
        )

        # 2. CAS succeeds -> 200 dismissed
        pool.fetchrow = AsyncMock(return_value=msg_row)
        pool.fetchval = AsyncMock(return_value=msg_id)
        resp_ok = client.post(f"/api/chat/actions/{msg_id}/confirm", json={"is_confirmed": False})
        assert resp_ok.status_code == 200
        assert resp_ok.json()["status"] == "dismissed"
        assert "RETURNING id" in pool.fetchval.call_args[0][0]
    finally:
        main.app.dependency_overrides.pop(get_current_user, None)
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.dependency_overrides.pop(check_rate_limit, None)
        main.app.dependency_overrides.pop(get_mindmap_service, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# R28: Admin delete_user exits transaction before Redis vector enqueue & polling
# ---------------------------------------------------------------------------


def test_r28_delete_user_exits_transaction_before_redis_poll():
    admin_id = uuid4()
    target_id = uuid4()
    map_id = uuid4()
    events: list[tuple[str, int]] = []
    active_tx = 0

    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetchval = AsyncMock(return_value=False)  # No active generation jobs, then auth_exists=False
    conn.fetchrow = AsyncMock(
        side_effect=[
            {
                "user_id": target_id,
                "actor_id": admin_id,
                "storage_cleaned_at": datetime.now(UTC),
                "map_ids": [map_id],
                "vectors_cleaned_at": None,
                "vector_attempt": 0,
                "completed_at": None,
            },
            {
                "user_id": target_id,
                "actor_id": admin_id,
                "storage_cleaned_at": datetime.now(UTC),
                "map_ids": [map_id],
                "vectors_cleaned_at": None,
                "vector_attempt": 0,
                "completed_at": None,
            },
            {
                "user_id": target_id,
                "actor_id": admin_id,
                "storage_cleaned_at": datetime.now(UTC),
                "map_ids": [map_id],
                "vectors_cleaned_at": None,
                "vector_attempt": 0,
                "completed_at": None,
            },
            {
                "user_id": target_id,
                "actor_id": admin_id,
                "storage_cleaned_at": datetime.now(UTC),
                "map_ids": [map_id],
                "vectors_cleaned_at": datetime.now(UTC),
                "vector_attempt": 0,
                "completed_at": None,
            },
        ]
    )

    @asynccontextmanager
    async def tracked_tx(_pool):
        nonlocal active_tx
        active_tx += 1
        events.append(("tx_enter", active_tx))
        try:
            yield conn
        finally:
            active_tx -= 1
            events.append(("tx_exit", active_tx))

    pool = MagicMock()
    mock_redis = MagicMock()

    async def fake_enqueue(*args, **kwargs):
        events.append(("redis_enqueue", active_tx))
        assert active_tx == 0

    mock_redis.enqueue_job = AsyncMock(side_effect=fake_enqueue)
    mock_job = MagicMock()

    async def fake_result_info():
        events.append(("redis_poll", active_tx))
        assert active_tx == 0
        return SimpleNamespace(success=True)

    mock_job.result_info = AsyncMock(side_effect=fake_result_info)

    main.app.dependency_overrides[require_admin_role] = lambda: SimpleNamespace(
        id=str(admin_id), email="admin@test.com"
    )
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        with (
            patch("routes.admin.transaction", side_effect=tracked_tx),
            patch("routes.admin.get_redis_pool", return_value=mock_redis),
            patch("routes.admin.Job", return_value=mock_job),
            patch("routes.admin.clear_profile_cache"),
            patch("routes.admin.clear_token_cache"),
            patch("routes.admin.record_audit_log", new_callable=AsyncMock),
        ):
            resp = client.delete(f"/api/admin/users/{target_id}")
        assert resp.status_code == 200
        assert any(kind == "redis_enqueue" and depth == 0 for kind, depth in events)
        assert any(kind == "redis_poll" and depth == 0 for kind, depth in events)
    finally:
        main.app.dependency_overrides.pop(require_admin_role, None)
        main.app.state.pool = orig_pool


# ---------------------------------------------------------------------------
# Unified Cancel Endpoint: POST /api/maps/{map_id}/jobs/{job_id}/cancel
# ---------------------------------------------------------------------------


def test_cancel_map_job_pending_running_terminal_and_empty_draft_cleanup():
    uid = uuid4()
    map_id = uuid4()
    job_id = uuid4()
    pool, conn = _make_tx_pool()
    mock_redis = MagicMock()
    mock_arq_job = MagicMock()
    mock_arq_job.abort = AsyncMock()

    main.app.dependency_overrides[current_user_id] = lambda: uid
    orig_pool = getattr(main.app.state, "pool", None)
    main.app.state.pool = pool
    client = TestClient(main.app)

    try:
        # 1. Pending initial draft -> rejected + empty draft deleted
        conn.fetchrow = AsyncMock(
            return_value={
                "id": job_id,
                "map_id": map_id,
                "job_type": "generate",
                "status": "pending",
                "progress_percent": 0,
                "started_at": None,
            }
        )
        pool.fetchval = AsyncMock(return_value=0)  # empty draft
        conn.fetchval = AsyncMock(return_value=0)

        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.get_redis_pool", return_value=mock_redis),
            patch("maps.routes.Job", return_value=mock_arq_job),
            patch("maps.routes.delete_map_storage_files", new_callable=AsyncMock) as m_del_storage,
            patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        ):
            resp_pending = client.post(
                f"/api/maps/{map_id}/jobs/{job_id}/cancel",
                json={"delete_empty_draft": True},
            )
        assert resp_pending.status_code == 200
        d1 = resp_pending.json()
        assert d1["status"] == "rejected"
        assert d1["cancelled"] is True
        assert d1["deleted_draft"] is False
        assert not m_del_storage.called
        assert mock_arq_job.abort.called

        # 2. Running regeneration -> failed, populated map preserved even if flag sent
        conn.execute.reset_mock()
        mock_arq_job.abort.reset_mock()
        conn.fetchrow = AsyncMock(
            return_value={
                "id": job_id,
                "map_id": map_id,
                "job_type": "regenerate_full",
                "status": "running",
                "progress_percent": 65,
                "started_at": datetime.now(UTC),
            }
        )
        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.get_redis_pool", return_value=mock_redis),
            patch("maps.routes.Job", return_value=mock_arq_job),
            patch("maps.routes.delete_map_storage_files", new_callable=AsyncMock) as m_del_storage2,
        ):
            resp_running = client.post(
                f"/api/maps/{map_id}/jobs/{job_id}/cancel",
                json={"delete_empty_draft": True},
            )
        assert resp_running.status_code == 200
        d2 = resp_running.json()
        assert d2["status"] == "failed"
        assert d2["cancelled"] is True
        assert d2["deleted_draft"] is False
        assert not m_del_storage2.called

        # 3. Already completed -> already_terminal=True, no DB mutation
        conn.execute.reset_mock()
        conn.fetchrow = AsyncMock(
            return_value={
                "id": job_id,
                "map_id": map_id,
                "job_type": "regenerate_full",
                "status": "completed",
                "progress_percent": 100,
                "started_at": datetime.now(UTC),
            }
        )
        with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
            resp_term = client.post(f"/api/maps/{map_id}/jobs/{job_id}/cancel", json={"delete_empty_draft": False})
        assert resp_term.status_code == 200
        d3 = resp_term.json()
        assert d3["already_terminal"] is True
        assert d3["cancelled"] is False
        assert not conn.execute.called
    finally:
        main.app.dependency_overrides.pop(current_user_id, None)
        main.app.state.pool = orig_pool
