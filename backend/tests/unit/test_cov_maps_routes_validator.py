"""Unit tests targeting uncovered lines in app/maps/routes.py, graph_validator.py, schemas.py, and contracts/models.py."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from contracts.models import BranchContext, GenerationRequest, JobType
from core.supabase import current_user_id
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from maps.graph_validator import (
    GraphValidationError,
    _normalize_uuid,
    check_edge_creates_cycle,
    is_root_node,
    validate_graph_structure,
)
from maps.routes import _parse_version_token, job_dict, pool_of
from maps.routes import router as maps_router
from maps.schemas import BatchEdgeUpdateItem, CommentUpdate, EdgeUpdate
from pydantic import ValidationError


def _make_mock_pool():
    pool = MagicMock()
    pool.fetchval = AsyncMock()
    pool.fetchrow = AsyncMock()
    pool.fetch = AsyncMock()
    pool.execute = AsyncMock()
    tx_cm = MagicMock()
    tx_cm.__aenter__ = AsyncMock(return_value=None)
    tx_cm.__aexit__ = AsyncMock(return_value=None)
    pool.transaction = MagicMock(return_value=tx_cm)
    pool.acquire.return_value.__aenter__.return_value = pool
    return pool


# ---------------------------------------------------------------------------
# 1. contracts/models.py, maps/schemas.py, maps/graph_validator.py
# ---------------------------------------------------------------------------


def test_contracts_models_and_maps_schemas_edges():
    mid, jid = uuid4(), uuid4()
    # Force dict branch (line 132, 143) by making BranchContext validation fail while dict[str, Any] succeeds
    req_dict = GenerationRequest(
        job_id=jid,
        map_id=mid,
        job_type=JobType.GENERATE,
        branch_context={"target_node_id": "not-a-uuid", "nodes": [{"id": "n1"}], "ancestor_labels": ["Root"]},
        callback_base_url="http://localhost",
        callback_token="tok",
    )
    assert req_dict.effective_branch_nodes == [{"id": "n1"}]
    assert req_dict.effective_ancestor_labels == ["Root"]

    # Force ancestor_labels direct branch (line 139) & BranchContext branch (line 133, 144)
    req_obj = GenerationRequest(
        job_id=jid,
        map_id=mid,
        job_type=JobType.GENERATE,
        ancestor_labels=["Direct"],
        branch_context=BranchContext(nodes=[{"id": "n2"}], ancestor_labels=["A"]),
        callback_base_url="http://localhost",
        callback_token="tok",
    )
    assert req_obj.effective_branch_nodes == [{"id": "n2"}]
    assert req_obj.effective_ancestor_labels == ["Direct"]

    # Empty branch_context & empty ancestor_labels (lines 134, 145)
    req_empty = GenerationRequest(
        job_id=jid,
        map_id=mid,
        job_type=JobType.GENERATE,
        callback_base_url="http://localhost",
        callback_token="tok",
    )
    assert req_empty.effective_branch_nodes == []
    assert req_empty.effective_ancestor_labels == []

    # maps/schemas.py lines 76, 133, 248, 251, 258, 261
    with pytest.raises(ValidationError):
        EdgeUpdate(target_node_id=None)
    with pytest.raises(ValidationError):
        BatchEdgeUpdateItem(id=uuid4(), source_node_id=None)
    cu_none = CommentUpdate(content=None, status=None)
    assert cu_none.content is None and cu_none.status is None
    with pytest.raises(ValidationError):
        CommentUpdate(content="   ")
    with pytest.raises(ValidationError):
        CommentUpdate(status="invalid")


def test_graph_validator_uncovered_branches():
    err = GraphValidationError(["e1", "e2"])
    assert "e1; e2" in str(err)
    assert _normalize_uuid("not-a-uuid") is None

    map_id = uuid4()
    other_map = uuid4()
    n1, n2 = uuid4(), uuid4()

    # Invalid node id, duplicate node id, label > 255, invalid text_color, bad width/height, duplicate edge, bad edge src/tgt
    errs = validate_graph_structure(
        [
            {"id": "bad-uuid", "label": "X"},
            {"id": str(n1), "label": "a" * 256, "text_color": "nope", "width": -1, "height": "abc"},
            {"id": str(n1), "label": "dup", "width": "abc", "height": -5, "map_id": str(other_map)},
            {"id": str(n2), "label": "ok"},
        ],
        [
            {"source_node_id": "bad", "target_node_id": str(n2)},
            {"source_node_id": str(n1), "target_node_id": "bad"},
            {"source_node_id": str(n1), "target_node_id": str(n2), "label": "L"},
            {"source_node_id": str(n1), "target_node_id": str(n2), "label": "L"},
        ],
        map_id=map_id,
    )
    assert any("invalid UUID" in e for e in errs)
    assert any("Duplicate node id" in e for e in errs)
    assert any("exceeds maximum length" in e for e in errs)
    assert any("invalid text_color" in e for e in errs)
    assert any("width must be greater than 0" in e for e in errs)
    assert any("height must be a valid number" in e for e in errs)
    assert any("Duplicate edge detected" in e for e in errs)

    # check_edge_creates_cycle with visited node revisited (diamond DAG)
    a, b, c, d = uuid4(), uuid4(), uuid4(), uuid4()
    diamond = [
        {"source_node_id": b, "target_node_id": c},
        {"source_node_id": b, "target_node_id": d},
        {"source_node_id": c, "target_node_id": d},
    ]
    assert check_edge_creates_cycle(diamond, a, b) is False

    # is_root_node edge cases: None, explicit root, invalid uuid, structural check
    assert is_root_node(None, [], []) is False
    assert is_root_node({"id": str(a), "node_type": "root"}, [], []) is True
    assert is_root_node({"id": "bad", "node_type": "concept"}, [], []) is False
    assert (
        is_root_node(
            {"id": str(a), "node_type": "concept"},
            [{"id": str(a)}, {"id": str(b)}],
            [{"source_node_id": a, "target_node_id": b}],
        )
        is True
    )

    # validate_graph_structure empty nodes with non-empty edges (line 111)
    assert any("0 nodes" in e for e in validate_graph_structure([], [{"source_node_id": a, "target_node_id": b}]))

    # get_node_descendant_ids & get_removable_subtree_ids diamond + invalid edge endpoints (lines 359, 392, 403)
    from maps.graph_validator import get_node_descendant_ids, get_removable_subtree_ids

    ext = uuid4()
    f = uuid4()
    desc_edges = [
        {"source_node_id": a, "target_node_id": b},
        {"source_node_id": a, "target_node_id": c},
        {"source_node_id": a, "target_node_id": d},
        {"source_node_id": a, "target_node_id": f},
        {"source_node_id": b, "target_node_id": f},
        {"source_node_id": c, "target_node_id": f},
        {"source_node_id": d, "target_node_id": f},
        {"source_node_id": ext, "target_node_id": c},
        {"source_node_id": ext, "target_node_id": d},
        {"source_node_id": "bad", "target_node_id": d},
    ]
    assert get_node_descendant_ids(desc_edges, a) == {b, c, d, f}
    rem, pres = get_removable_subtree_ids(desc_edges, a)
    assert rem == {b} and pres == {c, d, f}


# ---------------------------------------------------------------------------
# 2. app/maps/routes.py helpers & CRUD / jobs / graph / comments / snapshots
# ---------------------------------------------------------------------------


def test_maps_routes_helpers_and_crud():
    assert _parse_version_token(None) is None
    dt = _parse_version_token('"2026-01-01T00:00:00"')
    assert dt is not None and dt.tzinfo == UTC

    with pytest.raises(HTTPException) as exc_503:
        pool_of(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))  # type: ignore[arg-type]
    assert exc_503.value.status_code == 503

    assert job_dict({"error_message": "x" * 600})["error_message"] == "x" * 500

    pool = _make_mock_pool()
    uid = uuid4()
    map_id = uuid4()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    app = FastAPI()
    app.state.pool = pool
    app.state.redis_pool = None
    app.dependency_overrides[current_user_id] = lambda: uid
    app.include_router(maps_router)
    raw_client = TestClient(app)

    class _ApiPrefixClient:
        def __getattr__(self, method):
            fn = getattr(raw_client, method)
            return lambda path, *a, **kw: fn(f"/api{path}" if not path.startswith("/api") else path, *a, **kw)

    client = _ApiPrefixClient()

    # POST /maps
    now = datetime.now(UTC)
    pool.fetchrow.return_value = {
        "id": map_id,
        "title": "My Map",
        "is_public": False,
        "created_at": now,
        "updated_at": now,
    }
    assert client.post("/maps", json={"title": " My Map "}).status_code == 201

    # GET /maps/{map_id}: not owner 404, row None 404, success 200
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.get(f"/maps/{map_id}").status_code == 404
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        pool.fetchrow.return_value = None
        assert client.get(f"/maps/{map_id}").status_code == 404
        pool.fetchrow.return_value = {
            "id": map_id,
            "title": "M",
            "is_public": False,
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }
        assert client.get(f"/maps/{map_id}").status_code == 200

    # PATCH /maps/{map_id}: not owner, no fields, OCC conflict, DB error, row None, success with ETag
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.patch(f"/maps/{map_id}", json={"title": "X"}).status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
    ):
        assert client.patch(f"/maps/{map_id}", json={}).status_code == 400

        # OCC conflict
        pool.fetchrow.side_effect = [{"updated_at": now.isoformat()}]
        r_occ = client.patch(
            f"/maps/{map_id}",
            json={"title": "New"},
            headers={"If-Match": (now - timedelta(hours=1)).isoformat()},
        )
        assert r_occ.status_code == 409

        # DB exception -> 500
        pool.fetchrow.side_effect = [{"updated_at": now}, RuntimeError("db err")]
        assert (
            client.patch(
                f"/maps/{map_id}",
                json={
                    "title": "New",
                    "description": "D",
                    "is_public": True,
                    "view_x": 1.0,
                    "view_y": 2.0,
                    "view_zoom": 1.5,
                },
                headers={"If-Match": now.isoformat()},
            ).status_code
            == 500
        )

        # Row None -> 404
        pool.fetchrow.side_effect = [None]
        assert client.patch(f"/maps/{map_id}", json={"title": "New"}).status_code == 404

        # Success with ETag
        pool.fetchrow.side_effect = [
            {"id": map_id, "title": "New", "is_public": True, "created_at": now, "updated_at": now}
        ]
        r_ok = client.patch(f"/maps/{map_id}", json={"title": "New", "description": "D"})
        assert r_ok.status_code == 200 and "ETag" in r_ok.headers
    pool.fetchrow.side_effect = None


def test_maps_routes_generate_regenerate_and_jobs():
    pool = _make_mock_pool()
    uid = uuid4()
    map_id = uuid4()
    job_id = uuid4()
    node_id = uuid4()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    app = FastAPI()
    app.state.pool = pool
    app.state.redis_pool = "fake-redis"
    app.dependency_overrides[current_user_id] = lambda: uid
    app.include_router(maps_router)
    raw_client = TestClient(app)

    class _ApiPrefixClient:
        def __getattr__(self, method):
            fn = getattr(raw_client, method)
            return lambda path, *a, **kw: fn(f"/api{path}" if not path.startswith("/api") else path, *a, **kw)

    client = _ApiPrefixClient()

    # POST /maps/{map_id}/generate: not owner, validation errors, existing nodes, active job, enqueue failures
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.post(f"/maps/{map_id}/generate", data={"topic": "AI"}).status_code == 404

    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        assert client.post(f"/maps/{map_id}/generate", data={"seed_url": "http://127.0.0.1/x"}).status_code == 422
        assert (
            client.post(f"/maps/{map_id}/generate", data={"topic": "AI", "purpose": "invalid_purpose"}).status_code
            == 422
        )
        assert client.post(f"/maps/{map_id}/generate", data={}).status_code == 422
        assert client.post(f"/maps/{map_id}/generate", data={"topic": "a" * 501}).status_code == 422
        assert client.post(f"/maps/{map_id}/generate", data={"ideas": "a" * 20001}).status_code == 422

        pool.fetchval.return_value = 1
        assert client.post(f"/maps/{map_id}/generate", data={"topic": "AI"}).status_code == 409

        pool.fetchval.return_value = None
        with patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=True):
            assert client.post(f"/maps/{map_id}/generate", data={"topic": "AI"}).status_code == 409

    # Generate: HTTPException during storage/dispatch (redis_pool None) + compensation error + storage cleanup error
    app.state.redis_pool = None
    fake_upload = SimpleNamespace(
        file_name="a.pdf", mime_type="application/pdf", signed_url="https://u", storage_key="k1"
    )
    fake_admin = MagicMock()
    fake_admin.storage.from_.return_value.remove.side_effect = RuntimeError("rm fail")
    pool.execute = AsyncMock(side_effect=RuntimeError("db fail"))
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.read_uploads", new_callable=AsyncMock, return_value=[("a.pdf", "application/pdf", b"1")]),
        patch("maps.routes.store_files", new_callable=AsyncMock, return_value=[fake_upload]),
        patch("maps.routes.admin", fake_admin),
    ):
        r_503 = client.post(
            f"/maps/{map_id}/generate",
            data={"topic": "AI"},
            files=[
                ("file", ("a.pdf", b"%PDF-1", "application/pdf")),
                ("files", ("b.pdf", b"%PDF-1", "application/pdf")),
            ],
        )
        assert r_503.status_code == 503

    # Generate: enqueue returns None -> 502
    app.state.redis_pool = "fake-redis"
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.read_uploads", new_callable=AsyncMock, return_value=[("a.pdf", "application/pdf", b"1")]),
        patch("maps.routes.store_files", new_callable=AsyncMock, return_value=[fake_upload]),
        patch("maps.routes.admin", fake_admin),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value=None),
    ):
        r_502 = client.post(
            f"/maps/{map_id}/generate",
            data={"topic": "AI"},
            files={"files": ("a.pdf", b"%PDF-1", "application/pdf")},
        )
        assert r_502.status_code == 502

    # Regenerate full branches
    pool.execute = AsyncMock()
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=True),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 409

    pool.fetchval.return_value = None
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 409

    app.state.redis_pool = None
    pool.fetchval.return_value = 1
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 503

    app.state.redis_pool = "fake-redis"
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, side_effect=[False, True]),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 409

    # Regenerate full enqueue returns None -> 502, enqueue raises HTTPException -> propagated, success -> 202
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.create_map_snapshot", new_callable=AsyncMock),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value=None),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 502

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.create_map_snapshot", new_callable=AsyncMock),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, side_effect=HTTPException(503, "down")),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 503

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.create_map_snapshot", new_callable=AsyncMock),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value="arq-1"),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 202

    # regenerate_node: no redis -> 503; enqueue fails -> 502; regenerate_node_direct 404 & 202
    app.state.redis_pool = None
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
    ):
        assert client.post(f"/maps/{map_id}/nodes/{node_id}/regenerate").status_code == 503

    app.state.redis_pool = "fake-redis"
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch(
            "services.branch_regen.prepare_locked_branch_regeneration",
            new_callable=AsyncMock,
            return_value={
                "instruction": "go",
                "ancestor_labels": [],
                "branch_context": {},
                "expected_map_version": 1,
                "expected_node_version": 1,
                "snapshot_id": uuid4(),
            },
        ),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value=None),
    ):
        assert client.post(f"/maps/{map_id}/nodes/{node_id}/regenerate").status_code == 502

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch(
            "services.branch_regen.prepare_locked_branch_regeneration",
            new_callable=AsyncMock,
            return_value={
                "instruction": "go",
                "ancestor_labels": [],
                "branch_context": {},
                "expected_map_version": 1,
                "expected_node_version": 1,
                "snapshot_id": uuid4(),
            },
        ),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, side_effect=HTTPException(503, "q")),
    ):
        assert client.post(f"/maps/{map_id}/nodes/{node_id}/regenerate").status_code == 503

    pool.fetchrow.return_value = None
    assert client.post(f"/nodes/{node_id}/regenerate").status_code == 404
    pool.fetchrow.return_value = {"map_id": map_id}
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch(
            "services.branch_regen.prepare_locked_branch_regeneration",
            new_callable=AsyncMock,
            return_value={
                "instruction": "go",
                "ancestor_labels": [],
                "branch_context": {},
                "expected_map_version": 1,
                "expected_node_version": 1,
                "snapshot_id": uuid4(),
            },
        ),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value="arq-2"),
    ):
        assert client.post(f"/nodes/{node_id}/regenerate").status_code == 202

    # Jobs endpoints: get_job 404, get_job_by_id 404/200, cancel_job not owner/already terminal/abort fail, get_chat
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.get(f"/maps/{map_id}/jobs/{job_id}").status_code == 404
        assert client.post(f"/maps/{map_id}/jobs/{job_id}/cancel").status_code == 404
        assert client.get(f"/maps/{map_id}/chat").status_code == 404

    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        pool.fetchrow.return_value = None
        assert client.get(f"/maps/{map_id}/jobs/{job_id}").status_code == 404
        pool.fetchrow.return_value = {"id": job_id, "map_id": map_id, "status": "completed"}
        assert client.get(f"/maps/{map_id}/jobs/{job_id}").status_code == 200

    pool.fetchrow.return_value = None
    assert client.get(f"/jobs/{job_id}").status_code == 404
    pool.fetchrow.return_value = {"id": job_id, "map_id": map_id, "status": "running"}
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.get(f"/jobs/{job_id}").status_code == 404
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        assert client.get(f"/jobs/{job_id}").status_code == 200

    # cancel_job: abort raises exception
    pool.execute = AsyncMock()
    pool.fetchrow.return_value = {"id": job_id, "map_id": map_id, "status": "pending", "started_at": None}
    fake_job_cls = MagicMock()
    fake_job_cls.return_value.abort = AsyncMock(side_effect=RuntimeError("abort fail"))
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.Job", fake_job_cls),
    ):
        r_can = client.post(f"/maps/{map_id}/jobs/{job_id}/cancel")
        assert r_can.status_code == 200 and r_can.json()["status"] == "rejected"


def test_maps_routes_nodes_edges_batch_comments_snapshots_delete():
    pool = _make_mock_pool()
    uid = uuid4()
    map_id = uuid4()
    n1, n2, n3 = uuid4(), uuid4(), uuid4()
    e1 = uuid4()
    now = datetime.now(UTC)

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    app = FastAPI()
    app.state.pool = pool
    app.state.redis_pool = "fake-redis"
    app.dependency_overrides[current_user_id] = lambda: uid
    app.include_router(maps_router)
    raw_client = TestClient(app)

    class _ApiPrefixClient:
        def __getattr__(self, method):
            fn = getattr(raw_client, method)
            return lambda path, *a, **kw: fn(f"/api{path}" if not path.startswith("/api") else path, *a, **kw)

    client = _ApiPrefixClient()

    # Nodes CRUD uncovered lines
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1, "node_type": "root"}]),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.find_root_node_id", return_value=None),
    ):
        # second root -> 400
        assert client.post(f"/maps/{map_id}/nodes", json={"label": "R2", "node_type": "root"}).status_code == 400
        # ambiguous root without parent_node_id -> 422
        assert client.post(f"/maps/{map_id}/nodes", json={"label": "C"}).status_code == 422

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1, "node_type": "root"}]),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.find_root_node_id", return_value=n1),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
    ):
        assert client.post(f"/maps/{map_id}/nodes", json={"label": "C"}).status_code == 404

    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.get(f"/maps/{map_id}/nodes/{n1}").status_code == 404
        assert client.patch(f"/maps/{map_id}/nodes/{n1}", json={"label": "X"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/nodes/{n1}").status_code == 404

    # update_node_route: empty updates, missing inside tx, node_type root conflicts, update returns None
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, side_effect=[None]),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}", json={"label": "X"}).status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n1, "label": "A"}),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}", json={}).status_code == 200

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, side_effect=[{"id": n1}, None]),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}", json={"node_type": "root"}).status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n2, "node_type": "concept"}),
        patch(
            "maps.routes.list_map_nodes",
            new_callable=AsyncMock,
            return_value=[{"id": n1, "node_type": "root"}, {"id": n2, "node_type": "concept"}],
        ),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.find_root_node_id", return_value=n1),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n2}", json={"node_type": "root"}).status_code == 400

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n1, "node_type": "root"}),
        patch(
            "maps.routes.list_map_nodes",
            new_callable=AsyncMock,
            return_value=[{"id": n1, "node_type": "root"}, {"id": n2, "node_type": "concept"}],
        ),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.find_root_node_id", return_value=n1),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}", json={"node_type": "concept"}).status_code == 400

    # delete_node_route: not found inside tx, delete_map_node returns empty -> 404
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
    ):
        assert client.delete(f"/maps/{map_id}/nodes/{n2}").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n2, "node_type": "concept"}),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch(
            "maps.routes.list_map_nodes",
            new_callable=AsyncMock,
            return_value=[{"id": n1, "node_type": "root"}, {"id": n2, "node_type": "concept"}],
        ),
        patch("maps.routes.delete_map_node", new_callable=AsyncMock, return_value=[]),
    ):
        assert client.delete(f"/maps/{map_id}/nodes/{n2}").status_code == 404

    # Edge CRUD uncovered lines
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert (
            client.post(
                f"/maps/{map_id}/edges", json={"source_node_id": str(n1), "target_node_id": str(n2)}
            ).status_code
            == 404
        )
        assert client.get(f"/maps/{map_id}/edges").status_code == 404
        assert client.get(f"/maps/{map_id}/edges/{e1}").status_code == 404
        assert client.patch(f"/maps/{map_id}/edges/{e1}", json={"label": "x"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/edges/{e1}").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, side_effect=[{"id": n1}, None]),
    ):
        assert (
            client.post(
                f"/maps/{map_id}/edges", json={"source_node_id": str(n1), "target_node_id": str(n2)}
            ).status_code
            == 404
        )

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n1}),
        patch(
            "maps.routes.list_map_edges",
            new_callable=AsyncMock,
            return_value=[{"source_node_id": n1, "target_node_id": n2, "label": None}],
        ),
    ):
        assert (
            client.post(
                f"/maps/{map_id}/edges", json={"source_node_id": str(n1), "target_node_id": str(n2)}
            ).status_code
            == 409
        )

    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        with patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]):
            assert client.get(f"/maps/{map_id}/edges").status_code == 200
        with patch("maps.routes.get_edge_by_id", new_callable=AsyncMock, return_value=None):
            assert client.get(f"/maps/{map_id}/edges/{e1}").status_code == 404
            assert client.patch(f"/maps/{map_id}/edges/{e1}", json={}).status_code == 404
        with patch("maps.routes.get_edge_by_id", new_callable=AsyncMock, return_value={"id": e1}):
            assert client.patch(f"/maps/{map_id}/edges/{e1}", json={}).status_code == 200

    # update_edge_route: self-loop 400, missing src/tgt 422, update returns None 404, val_errors 422
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch(
            "maps.routes.get_edge_by_id",
            new_callable=AsyncMock,
            return_value={"id": e1, "source_node_id": n1, "target_node_id": n2},
        ),
    ):
        assert client.patch(f"/maps/{map_id}/edges/{e1}", json={"source_node_id": str(n2)}).status_code == 400

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch(
            "maps.routes.get_edge_by_id",
            new_callable=AsyncMock,
            return_value={"id": e1, "source_node_id": n1, "target_node_id": n2},
        ),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
    ):
        assert client.patch(f"/maps/{map_id}/edges/{e1}", json={"source_node_id": str(n3)}).status_code == 422

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch(
            "maps.routes.get_edge_by_id",
            new_callable=AsyncMock,
            return_value={"id": e1, "source_node_id": n1, "target_node_id": n2},
        ),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n3}),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.update_map_edge", new_callable=AsyncMock, return_value=None),
    ):
        assert client.patch(f"/maps/{map_id}/edges/{e1}", json={"label": "lbl"}).status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch(
            "maps.routes.get_edge_by_id",
            new_callable=AsyncMock,
            return_value={"id": e1, "source_node_id": n1, "target_node_id": n2},
        ),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n3}),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.update_map_edge", new_callable=AsyncMock, return_value={"id": e1}),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.validate_graph_structure", return_value=["disconnected"]),
    ):
        assert client.patch(f"/maps/{map_id}/edges/{e1}", json={"target_node_id": str(n3)}).status_code == 422

    # batch_update_graph: not owner 404, wholesale existing node_data + edge update, delta delete_edge_ids + update_edges + validate_graph
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.put(f"/maps/{map_id}/graph", json={}).status_code == 404
        assert client.post(f"/maps/{map_id}/graph/validate", json={}).status_code == 404
        assert client.get(f"/maps/{map_id}/graph").status_code == 404

    pool.fetch.side_effect = [
        [{"id": n1}],  # existing_node_rows
        [{"id": e1, "source_node_id": n1, "target_node_id": n2}],  # existing_edge_rows
    ]
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.check_and_bump_map_version", new_callable=AsyncMock, return_value=2),
        patch("maps.routes.update_map_node", new_callable=AsyncMock),
        patch("maps.routes.create_map_node", new_callable=AsyncMock),
        patch("maps.routes.update_map_edge", new_callable=AsyncMock),
        patch("maps.routes.create_map_edge", new_callable=AsyncMock),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1}, {"id": n2}]),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[{"id": e1}]),
        patch("maps.routes.validate_graph_structure", return_value=[]),
    ):
        r_ws = client.put(
            f"/maps/{map_id}/graph",
            json={
                "expected_version": 1,
                "nodes": [
                    {"id": str(n1), "label": "Root", "node_type": "root", "node_data": {"k": 1}},
                    {"id": str(n2), "label": "C", "node_type": "concept"},
                ],
                "edges": [
                    {
                        "id": str(e1),
                        "source_node_id": str(n1),
                        "target_node_id": str(n2),
                        "label": "rel",
                        "edge_data": {"w": 1},
                    },
                ],
            },
        )
        assert r_ws.status_code == 200
    pool.fetch.side_effect = None

    # batch_update_graph delta: delete_edge_ids, update_nodes, create_edges, update_edges
    pool.fetch.return_value = [{"id": n1}, {"id": n2}]
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.check_and_bump_map_version", new_callable=AsyncMock, return_value=3),
        patch("maps.routes.update_map_node", new_callable=AsyncMock),
        patch("maps.routes.create_map_edge", new_callable=AsyncMock),
        patch("maps.routes.update_map_edge", new_callable=AsyncMock),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1}, {"id": n2}]),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.validate_graph_structure", return_value=[]),
    ):
        r_d = client.patch(
            f"/maps/{map_id}/graph",
            json={
                "delete_edge_ids": [str(e1)],
                "update_nodes": [{"id": str(n1), "label": "R2"}],
                "create_edges": [{"source_node_id": str(n1), "target_node_id": str(n2)}],
                "update_edges": [{"id": str(e1), "label": "updated"}],
            },
        )
        assert r_d.status_code == 200

    # validate_graph_route with body.nodes & body.edges
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.validate_graph_structure", return_value=[]),
        patch("maps.routes.find_root_node_id", return_value=n1),
    ):
        r_val = client.post(
            f"/maps/{map_id}/graph/validate",
            json={"nodes": [{"id": str(n1), "label": "R"}], "edges": []},
        )
        assert r_val.status_code == 200 and r_val.json()["is_valid"] is True

    # Comments & Branch 404s + Snapshots JSON string parsing + restore_snapshot_direct + delete_map enqueue error
    cid = uuid4()
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.post(f"/maps/{map_id}/nodes/{n1}/comments", json={"content": "c"}).status_code == 404
        assert client.get(f"/maps/{map_id}/nodes/{n1}/comments").status_code == 404
        assert client.patch(f"/maps/{map_id}/nodes/{n1}/comments/{cid}", json={"content": "c"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/nodes/{n1}/comments/{cid}").status_code == 404
        assert client.get(f"/maps/{map_id}/nodes/{n1}/branch").status_code == 404
        assert client.post(f"/maps/{map_id}/snapshots").status_code == 404
        assert client.get(f"/maps/{map_id}/snapshots").status_code == 404
        assert client.get(f"/maps/{map_id}/snapshots/{uuid4()}").status_code == 404
        assert client.delete(f"/maps/{map_id}/snapshots/{uuid4()}").status_code == 404
        assert client.delete(f"/maps/{map_id}").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
    ):
        assert client.get(f"/maps/{map_id}/nodes/{n1}/comments").status_code == 404
        assert client.patch(f"/maps/{map_id}/nodes/{n1}/comments/{cid}", json={"content": "c"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/nodes/{n1}/comments/{cid}").status_code == 404
        assert client.get(f"/maps/{map_id}/nodes/{n1}/branch").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n1}),
        patch(
            "maps.routes.get_node_comment",
            new_callable=AsyncMock,
            return_value={"id": cid, "node_id": n2, "user_id": uid},
        ),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}/comments/{cid}", json={"content": "c"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/nodes/{n1}/comments/{cid}").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n1}),
        patch(
            "maps.routes.get_node_comment",
            new_callable=AsyncMock,
            return_value={"id": cid, "node_id": n1, "user_id": uid},
        ),
        patch("maps.routes.update_node_comment", new_callable=AsyncMock, return_value=None),
        patch("maps.routes.delete_node_comment", new_callable=AsyncMock, return_value=False),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}/comments/{cid}", json={"content": "c"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/nodes/{n1}/comments/{cid}").status_code == 404

    # Snapshots list/get with string JSON & graph fallback
    snap_id = uuid4()
    bad_json_snap = {
        "id": snap_id,
        "map_id": map_id,
        "created_at": now,
        "nodes_snapshot": "bad-json",
        "edges_snapshot": "bad-json",
    }
    graph_snap = {
        "id": snap_id,
        "map_id": map_id,
        "created_at": now,
        "nodes_snapshot": None,
        "edges_snapshot": None,
        "graph": {"nodes": [{"id": str(n1)}], "edges": []},
    }
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.list_map_snapshots", new_callable=AsyncMock, return_value=[bad_json_snap, graph_snap]),
        patch("maps.routes.get_map_snapshot", new_callable=AsyncMock, side_effect=[bad_json_snap, graph_snap]),
        patch("maps.routes.delete_map_snapshot", new_callable=AsyncMock, return_value=False),
    ):
        assert client.get(f"/maps/{map_id}/snapshots").status_code == 200
        assert client.get(f"/maps/{map_id}/snapshots/{snap_id}").status_code == 200
        assert client.get(f"/maps/{map_id}/snapshots/{snap_id}").status_code == 200
        assert client.delete(f"/maps/{map_id}/snapshots/{snap_id}").status_code == 404

    # restore_snapshot_direct: 404 missing row & 404 restore None
    pool.fetchrow.return_value = None
    assert client.post(f"/snapshots/{snap_id}/restore").status_code == 404
    pool.fetchrow.return_value = {"map_id": map_id}
    with patch("snapshots.service.restore_snapshot_by_version_or_id", new_callable=AsyncMock, return_value=None):
        assert client.post(f"/snapshots/{snap_id}/restore").status_code == 404

    # delete_map storage failure -> 502; redis enqueue failure -> still 200
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.delete_map_storage_files", new_callable=AsyncMock, side_effect=RuntimeError("s3 fail")),
    ):
        assert client.delete(f"/maps/{map_id}").status_code == 502

    bad_redis = MagicMock()
    bad_redis.enqueue_job = AsyncMock(side_effect=RuntimeError("redis down"))
    app.state.redis_pool = bad_redis
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.delete_map_storage_files", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.transaction", fake_tx),
    ):
        assert client.delete(f"/maps/{map_id}").status_code == 200


@pytest.mark.asyncio
async def test_maps_routes_remaining_branches():
    from io import BytesIO

    from fastapi import UploadFile
    from maps.routes import generate

    from db.repository import ActiveJobAlreadyExists

    pool = _make_mock_pool()
    uid = uuid4()
    map_id = uuid4()
    job_id = uuid4()
    node_id = uuid4()
    n1, n2, n_del = uuid4(), uuid4(), uuid4()
    e1, e_del = uuid4(), uuid4()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    app = FastAPI()
    app.state.pool = pool
    app.state.redis_pool = "fake-redis"
    app.dependency_overrides[current_user_id] = lambda: uid
    app.include_router(maps_router)
    raw_client = TestClient(app)

    class _ApiPrefixClient:
        def __getattr__(self, method):
            fn = getattr(raw_client, method)
            return lambda path, *a, **kw: fn(f"/api{path}" if not path.startswith("/api") else path, *a, **kw)

    client = _ApiPrefixClient()

    # 1. update_map HTTPException inside conn.fetchrow (line 378)
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
    ):
        pool.fetchrow.side_effect = HTTPException(418, "teapot")
        assert client.patch(f"/maps/{map_id}", json={"title": "T"}).status_code == 418
    pool.fetchrow.side_effect = None

    # 2. generate direct call with single UploadFile in `files` (lines 511-512) & happy path (line 646)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool, redis_pool="fake-redis")))
    single_file = UploadFile(file=BytesIO(b"%PDF-1"), filename="doc.pdf")
    fake_upload = SimpleNamespace(
        file_name="doc.pdf", mime_type="application/pdf", signed_url="https://u", storage_key="k1"
    )
    pool.fetchval.return_value = None
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch(
            "maps.routes.read_uploads", new_callable=AsyncMock, return_value=[("doc.pdf", "application/pdf", b"%PDF-1")]
        ),
        patch("maps.routes.store_files", new_callable=AsyncMock, return_value=[fake_upload]),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value="arq-ok"),
    ):
        res_gen = await generate(
            map_id=map_id,
            request=req,  # type: ignore[arg-type]
            background=MagicMock(),
            topic="AI",
            ideas=None,
            detail_level=None,
            purpose="general",
            file=None,
            files=single_file,
            seed_url=None,
            uid=uid,
        )
        assert res_gen["status"] == "accepted"

    # 3. regenerate ActiveJobAlreadyExists (717), compensation db_exc in HTTPException & Exception (760-761, 778-779)
    pool.fetchval.return_value = 1
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, side_effect=ActiveJobAlreadyExists("dup")),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 409

    pool.execute = AsyncMock(side_effect=[None, RuntimeError("comp db fail")])
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.create_map_snapshot", new_callable=AsyncMock),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, side_effect=HTTPException(503, "down")),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 503

    pool.execute = AsyncMock(side_effect=[None, RuntimeError("comp db fail")])
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.has_active_job", new_callable=AsyncMock, return_value=False),
        patch("maps.routes.limiter.check", new_callable=AsyncMock),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("maps.routes.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("maps.routes.create_generation_job", new_callable=AsyncMock),
        patch("maps.routes.create_map_snapshot", new_callable=AsyncMock),
        patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, return_value=None),
    ):
        assert client.post(f"/maps/{map_id}/regenerate", json={"instruction": "redo"}).status_code == 502

    # 4. regenerate_node compensation db_exc in HTTPException & Exception (881-882, 899-900)
    pool.execute = AsyncMock(side_effect=RuntimeError("comp db fail"))
    for exc_obj, expected_code in [(HTTPException(503, "q"), 503), (RuntimeError("declined"), 502)]:
        with (
            patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
            patch("maps.routes.limiter.check", new_callable=AsyncMock),
            patch(
                "services.branch_regen.prepare_locked_branch_regeneration",
                new_callable=AsyncMock,
                return_value={
                    "instruction": "go",
                    "ancestor_labels": [],
                    "branch_context": {},
                    "expected_map_version": 1,
                    "expected_node_version": 1,
                    "snapshot_id": uuid4(),
                },
            ),
            patch("maps.routes.enqueue_generation_job", new_callable=AsyncMock, side_effect=exc_obj),
        ):
            assert client.post(f"/maps/{map_id}/nodes/{node_id}/regenerate").status_code == expected_code
    pool.execute = AsyncMock()

    # 5. cancel_job job not found (1001), get_chat happy (1073), create_node not owner (1087), get_node not found (1181),
    # create_edge src not found (1321), get_edge happy (1387)
    pool.fetchrow.return_value = None
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
    ):
        assert client.post(f"/maps/{map_id}/jobs/{job_id}/cancel").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_chat_messages", new_callable=AsyncMock, return_value=[]),
    ):
        assert client.get(f"/maps/{map_id}/chat").status_code == 200

    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.post(f"/maps/{map_id}/nodes", json={"label": "N"}).status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
    ):
        assert client.get(f"/maps/{map_id}/nodes/{node_id}").status_code == 404

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.lock_map_for_mutation", new_callable=AsyncMock),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value=None),
    ):
        assert (
            client.post(
                f"/maps/{map_id}/edges", json={"source_node_id": str(n1), "target_node_id": str(n2)}
            ).status_code
            == 404
        )

    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch(
            "maps.routes.get_edge_by_id",
            new_callable=AsyncMock,
            return_value={"id": e1, "map_id": map_id, "source_node_id": n1, "target_node_id": n2},
        ),
    ):
        assert client.get(f"/maps/{map_id}/edges/{e1}").status_code == 200

    # 6. batch_update_graph: wholesale self-loop (1535), wholesale nodes_to_delete/edges_to_delete/new edge (1569, 1632, 1655-1656),
    # delta delete_node_ids (1698), empty nodes_rows -> 422 (1746), validate_graph_route without body (1794-1797)
    with patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        assert (
            client.put(
                f"/maps/{map_id}/graph",
                json={
                    "expected_version": 1,
                    "nodes": [{"id": str(n1), "label": "R"}],
                    "edges": [{"source_node_id": str(n1), "target_node_id": str(n1)}],
                },
            ).status_code
            == 422
        )

    pool.fetch.side_effect = [
        [{"id": n1}, {"id": n_del}],  # existing_node_rows -> n_del deleted (1569)
        [{"id": e_del, "source_node_id": n1, "target_node_id": n_del}],  # existing_edge_rows -> e_del deleted (1632)
    ]
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.check_and_bump_map_version", new_callable=AsyncMock, return_value=2),
        patch("maps.routes.update_map_node", new_callable=AsyncMock),
        patch("maps.routes.create_map_node", new_callable=AsyncMock),
        patch("maps.routes.create_map_edge", new_callable=AsyncMock),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1}, {"id": n2}]),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.validate_graph_structure", return_value=[]),
    ):
        assert (
            client.put(
                f"/maps/{map_id}/graph",
                json={
                    "expected_version": 1,
                    "nodes": [{"id": str(n1), "label": "R"}, {"id": str(n2), "label": "C"}],
                    "edges": [{"source_node_id": str(n1), "target_node_id": str(n2)}],
                },
            ).status_code
            == 200
        )
    pool.fetch.side_effect = None

    # delta delete_node_ids + empty remaining nodes -> 422
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.transaction", fake_tx),
        patch("maps.routes.check_and_bump_map_version", new_callable=AsyncMock, return_value=3),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[]),
    ):
        assert client.patch(f"/maps/{map_id}/graph", json={"delete_node_ids": [str(n1)]}).status_code == 422

    # validate_graph_route without body (reads DB)
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1, "label": "R"}]),
        patch("maps.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.routes.validate_graph_structure", return_value=[]),
        patch("maps.routes.find_root_node_id", return_value=n1),
    ):
        assert client.post(f"/maps/{map_id}/graph/validate").status_code == 200

    # update_comment_endpoint & delete_comment_endpoint missing comment -> 404 (lines 1910, 1953)
    cid = uuid4()
    with (
        patch("maps.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("maps.routes.get_node_by_id", new_callable=AsyncMock, return_value={"id": n1}),
        patch("maps.routes.get_node_comment", new_callable=AsyncMock, return_value=None),
    ):
        assert client.patch(f"/maps/{map_id}/nodes/{n1}/comments/{cid}", json={"content": "c"}).status_code == 404
        assert client.delete(f"/maps/{map_id}/nodes/{n1}/comments/{cid}").status_code == 404
