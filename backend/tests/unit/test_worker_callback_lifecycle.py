"""Verify worker callback ownership, failure transitions, and retry behavior."""

import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from routes import internal


@pytest.fixture
def callback_api(monkeypatch):
    job, map_id, owner_id = (uuid4() for _ in range(3))
    token = "sample-worker-callback-token"
    row = {
        "id": job,
        "map_id": map_id,
        "owner_id": owner_id,
        "callback_token_hash": hashlib.sha256(token.encode()).hexdigest(),
        "status": "running",
        "job_type": "generate",
    }
    conn = SimpleNamespace(
        fetchrow=AsyncMock(return_value={"status": "running", "started_at": object()}), execute=AsyncMock()
    )
    pool = SimpleNamespace(fetchrow=AsyncMock(return_value=row), fetchval=AsyncMock(return_value=True))

    @asynccontextmanager
    async def transaction(database):
        assert database is pool
        yield conn

    app = FastAPI()
    app.include_router(internal.router)
    app.state.pool = pool
    verify = Mock(return_value=SimpleNamespace(id=str(owner_id)))
    profile = Mock()
    monkeypatch.setattr(internal, "transaction", transaction)
    monkeypatch.setattr(internal, "verify_access_token", verify)
    monkeypatch.setattr(internal, "require_active_profile", profile)
    return SimpleNamespace(
        app=app,
        client=TestClient(app),
        job=job,
        map_id=map_id,
        owner_id=owner_id,
        base=f"/internal/jobs/{job}",
        pool=pool,
        conn=conn,
        verify=verify,
        profile=profile,
        headers={"Authorization": f"Bearer {token}"},
        payload={"job_id": str(job), "map_id": str(map_id), "status": "failed"},
    )


@pytest.mark.parametrize(
    "case", ["owner", "different owner", "inactive", "verify error", "invalid", "missing job", "no db"]
)
def test_status_callback_accepts_only_worker_or_active_owner(callback_api, case):
    api = callback_api
    expected = 200
    if case == "different owner":
        api.pool.fetchval.return_value = None
        expected = 403
    elif case == "inactive":
        api.profile.side_effect = HTTPException(403, "Profile is not active")
        expected = 403
    elif case == "verify error":
        api.verify.side_effect = RuntimeError("Auth service unavailable")
        expected = 401
    elif case == "invalid":
        api.verify.return_value = None
        expected = 401
    elif case == "missing job":
        api.pool.fetchrow.return_value = None
        expected = 404
    elif case == "no db":
        api.app.state.pool = None
        expected = 503
    response = api.client.get(api.base, headers={"Authorization": "Bearer owner-token"})
    assert response.status_code == expected, response.text
    if expected == 200:
        api.verify.assert_called_once_with("owner-token")
        api.profile.assert_called_once_with(str(api.owner_id))
        assert api.pool.fetchval.await_args.args[1:] == (api.map_id, api.owner_id)
        assert response.json()["status"] == "running"
    api.conn.execute.assert_not_awaited()


@pytest.mark.parametrize(
    ("case", "status", "detail"),
    [
        ("job", 400, "job_id mismatch"),
        ("map", 400, "map_id mismatch"),
        ("completed payload", 400, "Invalid status"),
        ("vanished", 404, "Job not found"),
        ("terminal conflict", 409, "already reached terminal status"),
        ("owner only", 401, "token"),
    ],
)
def test_fail_callback_rejects_inconsistent_or_untrusted_updates(callback_api, case, status, detail):
    api = callback_api
    if case == "job":
        api.payload["job_id"] = str(uuid4())
    elif case == "map":
        api.payload["map_id"] = str(uuid4())
    elif case == "completed payload":
        api.payload["status"] = "completed"
    elif case == "vanished":
        api.conn.fetchrow.return_value = None
    elif case == "terminal conflict":
        api.conn.fetchrow.return_value = {"status": "completed"}
    else:
        api.headers["Authorization"] = "Bearer owner-token"
    response = api.client.post(f"{api.base}/fail", headers=api.headers, json=api.payload)
    assert response.status_code == status, response.text
    assert detail.casefold() in response.json()["detail"].casefold()
    api.conn.execute.assert_not_awaited()
    api.verify.assert_not_called()


@pytest.mark.parametrize(
    ("job_status", "started", "db_failure", "expected"),
    [
        ("pending", False, False, "rejected"),
        ("running", True, False, "failed"),
        ("failed", True, False, "failed"),
        ("rejected", False, False, "rejected"),
        ("running", True, True, "failed"),
    ],
)
def test_fail_callback_applies_lifecycle_transition_once(callback_api, job_status, started, db_failure, expected):
    api = callback_api
    api.conn.fetchrow.return_value = {"status": job_status, "started_at": object() if started else None}
    api.payload["status"] = "rejected"
    api.payload["error"] = {"stage": "generate", "error_type": "Timeout", "message": "x" * 260 + "\ntraceback"}
    if db_failure:
        api.conn.execute.side_effect = RuntimeError("write failed")
    response = api.client.post(f"{api.base}/fail", headers=api.headers, json=api.payload)
    if db_failure:
        assert response.status_code == 500
        assert "Database update failed" in response.json()["detail"]
        return
    assert response.status_code == 200, response.text
    assert response.json()["status"] == expected
    assert response.json()["receipt_id"] == str(api.job)
    repeated = job_status in ("failed", "rejected")
    assert response.json()["already_processed"] is repeated
    if repeated:
        api.conn.execute.assert_not_awaited()
    else:
        api.conn.execute.assert_awaited_once()
        assert api.conn.execute.await_args.args[1:] == (api.job, expected, "x" * 250)
