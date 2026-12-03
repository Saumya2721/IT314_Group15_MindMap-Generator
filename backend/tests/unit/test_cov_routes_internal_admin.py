"""Unit tests targeting uncovered lines in app/routes/internal.py and app/routes/admin.py."""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from auth.dependencies import require_admin_role
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from routes.admin import router as admin_router
from routes.internal import (
    ProgressPayload,
    chat_callback_router,
    verify_callback_auth,
)
from routes.internal import (
    router as internal_router,
)


def _make_mock_pool():
    pool = MagicMock()
    pool.fetchval = AsyncMock()
    pool.fetchrow = AsyncMock()
    pool.fetch = AsyncMock()
    pool.execute = AsyncMock()
    pool.acquire.return_value.__aenter__.return_value = pool
    return pool


# ---------------------------------------------------------------------------
# 1. app/routes/internal.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_verify_callback_auth_edge_branches():
    job_id = uuid4()
    map_id = uuid4()
    token = "cb-secret"
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    pool = _make_mock_pool()

    def _req(headers=None, cookies=None, p=pool):
        return SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(pool=p)),
            headers=headers or {},
            cookies=cookies or {},
        )

    # 1. No pool -> 503
    with pytest.raises(HTTPException) as exc:
        await verify_callback_auth(job_id, _req(p=None), authorization=f"Bearer {token}")
    assert exc.value.status_code == 503

    # 2. Job row not found -> 404
    pool.fetchrow.return_value = None
    with pytest.raises(HTTPException) as exc:
        await verify_callback_auth(job_id, _req(headers={"authorization": f"Bearer {token}"}))
    assert exc.value.status_code == 404

    # 3. Cookie fallback + callback hash match
    pool.fetchrow.return_value = {
        "id": job_id,
        "map_id": map_id,
        "job_type": "generate",
        "status": "running",
        "callback_token_hash": token_hash,
        "owner_id": uuid4(),
    }
    res_cookie = await verify_callback_auth(job_id, _req(cookies={"access_token": token}))
    assert res_cookie["id"] == job_id

    # 4. allow_owner_user_token=True: owner match -> 200; non-owner -> 403; HTTPException(503) -> 503; generic Exception -> 401
    pool.fetchrow.return_value["callback_token_hash"] = "different-hash"
    owner_uid = uuid4()
    with (
        patch("routes.internal.verify_access_token", return_value=SimpleNamespace(id=str(owner_uid))),
        patch("routes.internal.require_active_profile"),
    ):
        pool.fetchval.return_value = 1
        ok = await verify_callback_auth(job_id, _req(), authorization="user-tok", allow_owner_user_token=True)
        assert ok["id"] == job_id

        pool.fetchval.return_value = None
        with pytest.raises(HTTPException) as exc_403:
            await verify_callback_auth(job_id, _req(), authorization="user-tok", allow_owner_user_token=True)
        assert exc_403.value.status_code == 403

    with patch("routes.internal.verify_access_token", side_effect=HTTPException(503, "down")):
        with pytest.raises(HTTPException) as exc_503:
            await verify_callback_auth(job_id, _req(), authorization="user-tok", allow_owner_user_token=True)
        assert exc_503.value.status_code == 503

    with patch("routes.internal.verify_access_token", side_effect=RuntimeError("bad token")):
        with pytest.raises(HTTPException) as exc_401:
            await verify_callback_auth(job_id, _req(), authorization="user-tok", allow_owner_user_token=True)
        assert exc_401.value.status_code == 401

    # ProgressPayload non-dict input
    assert ProgressPayload.unify_fields("not-a-dict") == "not-a-dict"


def test_internal_progress_complete_fail_and_chat_routes():
    pool = _make_mock_pool()
    app = FastAPI()
    app.state.pool = pool
    app.include_router(internal_router)
    app.include_router(chat_callback_router)
    client = TestClient(app)

    job_id = uuid4()
    map_id = uuid4()
    n1 = uuid4()
    n2 = uuid4()
    token = "worker-tok"
    headers = {"Authorization": f"Bearer {token}"}

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    # 1. report_progress: already terminal in job_ctx -> 409; non-int UPDATE string -> 204
    with patch("routes.internal.verify_callback_auth", new_callable=AsyncMock, return_value={"status": "completed"}):
        assert (
            client.post(f"/internal/jobs/{job_id}/progress", json={"percent": 50}, headers=headers).status_code == 409
        )

    pool.execute = AsyncMock(return_value="UPDATE nonint")
    with patch("routes.internal.verify_callback_auth", new_callable=AsyncMock, return_value={"status": "running"}):
        assert (
            client.post(f"/internal/jobs/{job_id}/progress", json={"percent": 50}, headers=headers).status_code == 204
        )

    # 2. report_complete branches
    valid_payload = {
        "job_id": str(job_id),
        "map_id": str(map_id),
        "status": "completed",
        "nodes": [
            {"id": str(n1), "label": "Root", "description": None, "node_type": "root"},
            {"id": str(n2), "label": "Child", "description": None, "node_type": "concept"},
        ],
        "edges": [{"id": str(uuid4()), "source_node_id": str(n1), "target_node_id": str(n2), "label": None}],
        "seed_assets": [
            {
                "asset_type": "text",
                "file_name": None,
                "storage_key": None,
                "mime_type": None,
                "content_text": "notes",
                "file_size_bytes": 5,
                "checksum_sha256": None,
            },
        ],
        "quality_warnings": ["q1"],
        "research_warnings": [],
    }

    with (
        patch(
            "routes.internal.verify_callback_auth",
            new_callable=AsyncMock,
            return_value={"map_id": map_id, "job_type": "generate"},
        ),
        patch("routes.internal.transaction", fake_tx),
        patch("routes.internal.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
    ):
        # job_row not found -> 404
        pool.fetchrow.return_value = None
        assert client.post(f"/internal/jobs/{job_id}/complete", json=valid_payload, headers=headers).status_code == 404

        # job_row already completed -> 200 idempotent
        pool.fetchrow.return_value = {
            "id": job_id,
            "status": "completed",
            "target_node_id": None,
            "base_map_version": 1,
        }
        r_idem = client.post(f"/internal/jobs/{job_id}/complete", json=valid_payload, headers=headers)
        assert r_idem.status_code == 200 and r_idem.json()["already_processed"] is True

    # regenerate_node: missing target_node_id -> 500
    with (
        patch(
            "routes.internal.verify_callback_auth",
            new_callable=AsyncMock,
            return_value={"map_id": map_id, "job_type": "regenerate_node"},
        ),
        patch("routes.internal.transaction", fake_tx),
        patch("routes.internal.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("routes.internal.insert_seed_asset", new_callable=AsyncMock),
    ):
        pool.fetchrow.return_value = {"id": job_id, "status": "running", "target_node_id": None, "base_map_version": 1}
        assert client.post(f"/internal/jobs/{job_id}/complete", json=valid_payload, headers=headers).status_code == 500

    # regenerate_node: target_pos_row None -> compute_layout, dag_errors -> 422
    with (
        patch(
            "routes.internal.verify_callback_auth",
            new_callable=AsyncMock,
            return_value={"map_id": map_id, "job_type": "regenerate_node"},
        ),
        patch("routes.internal.transaction", fake_tx),
        patch("routes.internal.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("routes.internal.insert_seed_asset", new_callable=AsyncMock),
        patch("routes.internal.replace_node_branch", new_callable=AsyncMock),
        patch("routes.internal.list_map_nodes", new_callable=AsyncMock, return_value=[]),
        patch("routes.internal.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("routes.internal.validate_graph_structure", return_value=["cycle detected"]),
    ):
        pool.fetchrow.return_value = {"id": job_id, "status": "running", "target_node_id": n1, "base_map_version": 1}
        pool.fetchval.return_value = None
        r_426 = client.post(f"/internal/jobs/{job_id}/complete", json=valid_payload, headers=headers)
        assert r_426.status_code == 200  # merged_nodes empty -> skips dag check, hits line 426 compute_layout

    # Now test dag_errors -> 422 when merged_nodes is non-empty
    with (
        patch(
            "routes.internal.verify_callback_auth",
            new_callable=AsyncMock,
            return_value={"map_id": map_id, "job_type": "regenerate_node"},
        ),
        patch("routes.internal.transaction", fake_tx),
        patch("routes.internal.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("routes.internal.insert_seed_asset", new_callable=AsyncMock),
        patch("routes.internal.replace_node_branch", new_callable=AsyncMock),
        patch("routes.internal.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n1}]),
        patch("routes.internal.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("routes.internal.validate_graph_structure", return_value=["cycle detected"]),
    ):
        pool.fetchrow.return_value = {"id": job_id, "status": "running", "target_node_id": n1, "base_map_version": 1}
        assert client.post(f"/internal/jobs/{job_id}/complete", json=valid_payload, headers=headers).status_code == 422

    # regenerate_full matching version -> replace_map_graph & persist_generated_graph (generate) + other_warnings
    pool.fetchval = AsyncMock(return_value=uuid4())
    for jt in ("regenerate_full", "generate"):
        with (
            patch(
                "routes.internal.verify_callback_auth",
                new_callable=AsyncMock,
                return_value={"map_id": map_id, "job_type": jt},
            ),
            patch("routes.internal.transaction", fake_tx),
            patch("routes.internal.lock_map_for_mutation", new_callable=AsyncMock, return_value=2),
            patch("routes.internal.insert_seed_asset", new_callable=AsyncMock),
            patch("routes.internal.replace_map_graph", new_callable=AsyncMock),
            patch("routes.internal.persist_generated_graph", new_callable=AsyncMock),
            patch("routes.internal.check_and_bump_map_version", new_callable=AsyncMock, return_value=3),
            patch("routes.internal.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
            patch("routes.internal.insert_chat_message", new_callable=AsyncMock),
        ):
            pool.fetchrow.return_value = {
                "id": job_id,
                "status": "running",
                "target_node_id": None,
                "base_map_version": 2,
            }
            r_ok = client.post(f"/internal/jobs/{job_id}/complete", json=valid_payload, headers=headers)
            assert r_ok.status_code == 200 and r_ok.json()["status"] == "completed"

    # 3. report_fail branches
    fail_payload = {
        "job_id": str(job_id),
        "map_id": str(map_id),
        "status": "failed",
        "error": {"stage": "generate", "error_type": "RuntimeError", "message": "oops"},
    }
    with patch("routes.internal.verify_callback_auth", new_callable=AsyncMock, return_value={"map_id": map_id}):
        assert (
            client.post(
                f"/internal/jobs/{job_id}/fail", json={**fail_payload, "job_id": str(uuid4())}, headers=headers
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/internal/jobs/{job_id}/fail", json={**fail_payload, "map_id": str(uuid4())}, headers=headers
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/internal/jobs/{job_id}/fail", json={**fail_payload, "status": "completed"}, headers=headers
            ).status_code
            == 400
        )

    with (
        patch("routes.internal.verify_callback_auth", new_callable=AsyncMock, return_value={"map_id": map_id}),
        patch("routes.internal.transaction", fake_tx),
    ):
        pool.fetchrow.return_value = None
        assert client.post(f"/internal/jobs/{job_id}/fail", json=fail_payload, headers=headers).status_code == 404

        pool.fetchrow.return_value = {"id": job_id, "status": "failed", "started_at": "2026-01-01"}
        r_f_idem = client.post(f"/internal/jobs/{job_id}/fail", json=fail_payload, headers=headers)
        assert r_f_idem.status_code == 200 and r_f_idem.json()["already_processed"] is True

        pool.fetchrow.return_value = {"id": job_id, "status": "running", "started_at": "2026-01-01"}
        pool.execute = AsyncMock(side_effect=RuntimeError("db err"))
        assert client.post(f"/internal/jobs/{job_id}/fail", json=fail_payload, headers=headers).status_code == 500

        pool.execute = AsyncMock(return_value="UPDATE 1")
        r_f_ok = client.post(f"/internal/jobs/{job_id}/fail", json=fail_payload, headers=headers)
        assert r_f_ok.status_code == 200 and r_f_ok.json()["status"] == "failed"

    # 4. report_chat_complete branches
    chat_payload = {
        "map_id": str(map_id),
        "job_id": str(job_id),
        "assistant_message": "Here is the answer",
        "cited_node_ids": [str(n1)],
        "source_refs": ["doc.pdf"],
        "status": "completed",
    }
    with patch("routes.internal.verify_callback_auth", new_callable=AsyncMock, return_value={"map_id": map_id}):
        assert (
            client.post(
                f"/internal/chat/{job_id}/complete", json={**chat_payload, "job_id": str(uuid4())}, headers=headers
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/internal/chat/{job_id}/complete", json={**chat_payload, "map_id": str(uuid4())}, headers=headers
            ).status_code
            == 400
        )

    with (
        patch("routes.internal.verify_callback_auth", new_callable=AsyncMock, return_value={"map_id": map_id}),
        patch("routes.internal.transaction", fake_tx),
    ):
        pool.fetchrow.return_value = None
        assert client.post(f"/internal/chat/{job_id}/complete", json=chat_payload, headers=headers).status_code == 404

        # started_at is not None & status == failed -> failed
        pool.fetchrow.return_value = {
            "id": job_id,
            "status": "running",
            "started_at": "2026-01-01",
            "progress_percent": 50,
        }
        r_cf = client.post(
            f"/internal/chat/{job_id}/complete",
            json={**chat_payload, "status": "failed", "error": "bad"},
            headers=headers,
        )
        assert r_cf.status_code == 200 and r_cf.json()["status"] == "failed"

        # completed with cited_node_ids, source_refs, and >= 10 messages rolling summarizer
        pool.fetchrow.return_value = {
            "id": job_id,
            "status": "running",
            "started_at": "2026-01-01",
            "progress_percent": 50,
        }
        pool.fetchval.return_value = uuid4()
        ten_msgs = [{"role": "user", "content": f"m{i}"} for i in range(10)]
        with (
            patch("routes.internal.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
            patch("routes.internal.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
            patch("routes.internal.get_chat_thread_summary", new_callable=AsyncMock, return_value=None),
            patch("routes.internal.get_chat_messages", new_callable=AsyncMock, return_value=ten_msgs),
            patch("routes.internal.update_chat_thread_summary", new_callable=AsyncMock) as mock_upd_sum,
        ):
            r_cc = client.post(f"/internal/chat/{job_id}/complete", json=chat_payload, headers=headers)
            assert r_cc.status_code == 200 and r_cc.json()["status"] == "completed"
            mock_upd_sum.assert_awaited_once()


# ---------------------------------------------------------------------------
# 2. app/routes/admin.py
# ---------------------------------------------------------------------------


def test_admin_routes_uncovered_branches():
    pool = _make_mock_pool()
    admin_uid = uuid4()
    target_uid = uuid4()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    app = FastAPI()
    app.state.pool = pool
    app.state.redis_pool = None
    app.dependency_overrides[require_admin_role] = lambda: SimpleNamespace(id=admin_uid, role="admin")
    app.include_router(admin_router)
    client = TestClient(app)

    # 1. patch_pipeline_config overrides None -> 503
    pool.fetchval.return_value = None
    with patch("routes.admin.transaction", fake_tx):
        assert client.patch("/admin/config", json={"llm_provider": "openai"}).status_code == 503

    # 2. admin_dashboard DB error -> 500
    pool.execute = AsyncMock(side_effect=RuntimeError("view failed"))
    with patch("routes.admin.transaction", fake_tx):
        assert client.get("/admin/dashboard").status_code == 500
    pool.execute = AsyncMock()

    # 3. list_users with non-isoformat created_at
    pool.fetch.return_value = [
        {"id": target_uid, "email": "u@test.com", "created_at": "2026-01-01", "status": "active", "map_count": 2}
    ]
    r_users = client.get("/admin/users")
    assert r_users.status_code == 200 and r_users.json()[0]["created_at"] == "2026-01-01"

    # 4. get_user 404 & 200
    pool.fetchrow.return_value = None
    assert client.get(f"/admin/users/{target_uid}").status_code == 404
    pool.fetchrow.return_value = {
        "id": target_uid,
        "name": "Bob",
        "role": "user",
        "suspended_at": None,
        "created_at": "2026-01-01",
    }
    r_u = client.get(f"/admin/users/{target_uid}")
    assert r_u.status_code == 200 and r_u.json()["status"] == "active"

    # 5. suspend_user & unsuspend_user deletion in progress -> 409
    pool.fetchval.return_value = 1
    with patch("routes.admin.transaction", fake_tx):
        assert client.post(f"/admin/users/{target_uid}/suspend").status_code == 409
        assert client.post(f"/admin/users/{target_uid}/unsuspend").status_code == 409

    # 6. delete_user: active jobs pending; redis None; vector cleanup failed; vector cleanup still pending
    map_id = uuid4()
    # Case A: active jobs exist -> waiting message
    pool.fetchrow.return_value = {
        "user_id": target_uid,
        "actor_id": admin_uid,
        "map_ids": [map_id],
        "storage_cleaned_at": None,
        "vectors_cleaned_at": None,
        "vector_attempt": 0,
        "completed_at": None,
    }
    pool.fetchval.side_effect = [1]  # active jobs EXISTS = 1
    with (
        patch("routes.admin.transaction", fake_tx),
        patch("routes.admin.asyncio.to_thread", new_callable=AsyncMock),
    ):
        r_wait = client.delete(f"/admin/users/{target_uid}")
        assert r_wait.status_code == 200 and "waiting for active jobs" in r_wait.json()["message"]
    pool.fetchval.side_effect = None

    # Case B: storage already cleaned, vector cleanup needed, redis is None -> RuntimeError caught -> paused
    pool.fetchrow.return_value = {
        "user_id": target_uid,
        "actor_id": admin_uid,
        "map_ids": [map_id],
        "storage_cleaned_at": "2026-01-01",
        "vectors_cleaned_at": None,
        "vector_attempt": 0,
        "completed_at": None,
    }
    with (
        patch("routes.admin.transaction", fake_tx),
        patch("routes.admin.get_redis_pool", return_value=None),
    ):
        r_no_redis = client.delete(f"/admin/users/{target_uid}")
        assert r_no_redis.status_code == 200 and "vector cleanup" in r_no_redis.json()["message"]

    # Case C: vector cleanup job failed & vector cleanup still pending
    fake_redis = MagicMock()
    fake_redis.enqueue_job = AsyncMock()
    fake_job = MagicMock()
    fake_job.result_info = AsyncMock(return_value=SimpleNamespace(success=False))
    with (
        patch("routes.admin.transaction", fake_tx),
        patch("routes.admin.get_redis_pool", return_value=fake_redis),
        patch("routes.admin.Job", return_value=fake_job),
    ):
        r_vfail = client.delete(f"/admin/users/{target_uid}")
        assert r_vfail.status_code == 200 and "Vector cleanup failed" in r_vfail.json()["message"]

    fake_job.result_info = AsyncMock(return_value=None)
    with (
        patch("routes.admin.transaction", fake_tx),
        patch("routes.admin.get_redis_pool", return_value=fake_redis),
        patch("routes.admin.Job", return_value=fake_job),
        patch("routes.admin._VECTOR_CLEANUP_POLL_ATTEMPTS", 1),
        patch("routes.admin._VECTOR_CLEANUP_POLL_INTERVAL_S", 0.0),
    ):
        r_vpend = client.delete(f"/admin/users/{target_uid}")
        assert r_vpend.status_code == 200 and r_vpend.json()["pending"] is True
