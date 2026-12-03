import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from maps import routes

from db.repository import ActiveJobAlreadyExists


@pytest.fixture
def regeneration_api(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    user_id, map_id, thread_id, message_id = (uuid4() for _ in range(4))
    app.dependency_overrides[routes.current_user_id] = lambda: user_id
    pool = SimpleNamespace(fetchval=AsyncMock(side_effect=[True, True]), execute=AsyncMock())
    conn = SimpleNamespace(execute=AsyncMock())
    redis = object()
    app.state.pool = pool
    app.state.redis_pool = redis

    @asynccontextmanager
    async def transaction(database):
        assert database is pool
        yield conn

    def stub(name, **kwargs):
        mock = AsyncMock(**kwargs)
        monkeypatch.setattr(routes, name, mock)
        return mock

    mocks = SimpleNamespace(
        owner=stub("assert_map_owner", return_value=True),
        active=stub("has_active_job", return_value=False),
        lock=stub("lock_map_for_mutation", return_value=6),
        thread=stub("get_or_create_chat_thread", return_value=thread_id),
        message=stub("insert_chat_message", return_value=message_id),
        create=stub("create_generation_job"),
        snapshot=stub("create_map_snapshot"),
        enqueue=stub("enqueue_generation_job", return_value="queued"),
    )
    monkeypatch.setattr(routes, "transaction", transaction)
    monkeypatch.setattr(routes.limiter, "check", AsyncMock())
    return SimpleNamespace(
        app=app,
        client=TestClient(app),
        pool=pool,
        conn=conn,
        redis=redis,
        user_id=user_id,
        map_id=map_id,
        thread_id=thread_id,
        message_id=message_id,
        mocks=mocks,
        path=f"/api/maps/{map_id}/regenerate",
    )


def test_full_regeneration_persists_the_version_and_snapshot_before_enqueuing(regeneration_api):
    api = regeneration_api
    calls = []

    async def snapshot(*args, **kwargs):
        calls.append("snapshot")

    async def enqueue(*args, **kwargs):
        calls.append("queue")
        return "queued"

    api.mocks.snapshot.side_effect = snapshot
    api.mocks.enqueue.side_effect = enqueue
    response = api.client.post(api.path, json={"instruction": "  Add examples  ", "detail_level": "detailed"})

    assert response.status_code == 202
    result = response.json()
    assert result["map_id"] == str(api.map_id)
    assert result["poll"] == f"/api/maps/{api.map_id}/jobs/{result['job_id']}"
    assert calls == ["snapshot", "queue"]
    api.mocks.lock.assert_awaited_once_with(api.conn, api.map_id)
    assert [call.args[0] for call in api.mocks.active.await_args_list] == [api.pool, api.conn]
    api.mocks.message.assert_awaited_once_with(
        api.conn,
        api.thread_id,
        "user",
        "Regenerate mind map with instruction: 'Add examples'",
    )
    create = api.mocks.create.await_args
    assert create.kwargs["triggered_by_message_id"] == api.message_id
    job_id = create.kwargs["job_id"]
    assert str(job_id) == result["job_id"]
    assert api.conn.execute.await_args.args[1:] == (job_id, 6)
    assert api.mocks.snapshot.await_args.kwargs["trigger_job_id"] == job_id
    redis, payload = api.mocks.enqueue.await_args.args
    assert redis is api.redis
    assert payload["job_type"] == "regenerate_full"
    assert payload["expected_map_version"] == 6
    assert payload["seed_has_files"] is True
    assert payload["regeneration_instruction"] == "Add examples"
    assert payload["detail_level"] == "detailed"
    assert hashlib.sha256(payload["callback_token"].encode()).hexdigest() == create.kwargs["callback_token_hash"]


@pytest.mark.parametrize(
    ("condition", "status", "detail"),
    [
        ("ownership", 404, "Map not found"),
        ("active", 409, "already in progress"),
        ("no_seed", 409, "no original seed"),
        ("no_redis", 503, "queue service is unavailable"),
        ("race", 409, "already in progress"),
        ("unique", 409, "already in progress"),
    ],
)
def test_full_regeneration_rejects_invalid_requests_and_competing_jobs(regeneration_api, condition, status, detail):
    api = regeneration_api
    if condition == "ownership":
        api.mocks.owner.return_value = False
    elif condition == "active":
        api.mocks.active.return_value = True
    elif condition == "no_seed":
        api.pool.fetchval.side_effect = [None]
    elif condition == "no_redis":
        api.app.state.redis_pool = None
    elif condition == "race":
        api.mocks.active.side_effect = [False, True]
    else:
        api.mocks.create.side_effect = ActiveJobAlreadyExists()

    response = api.client.post(api.path, json={"instruction": "Regenerate"})

    assert response.status_code == status
    assert detail in response.json()["detail"]
    api.mocks.enqueue.assert_not_awaited()
    api.mocks.snapshot.assert_not_awaited()


@pytest.mark.parametrize("dispatch_error", [False, True])
@pytest.mark.parametrize("db_error", [False, True])
def test_full_regeneration_compensates_for_queue_failure(regeneration_api, dispatch_error, db_error):
    api = regeneration_api
    if dispatch_error:
        api.mocks.enqueue.side_effect = HTTPException(429, "Queue quota exceeded")
    else:
        api.mocks.enqueue.return_value = None
    if db_error:
        api.pool.execute.side_effect = OSError("Database unavailable")

    response = api.client.post(api.path, json={"instruction": "Regenerate"})

    assert response.status_code == (429 if dispatch_error else 502)
    sql, job_id, detail = api.pool.execute.await_args.args
    assert "status = 'rejected'" in sql
    assert "started_at IS NULL" in sql
    assert job_id == api.mocks.create.await_args.kwargs["job_id"]
    assert detail.startswith("Failed to queue regeneration job")


@pytest.fixture
def initial_generation_api(regeneration_api, monkeypatch):
    api = regeneration_api
    api.path = f"/api/maps/{api.map_id}/generate"
    api.pool.fetchval.side_effect = None
    api.pool.fetchval.return_value = None
    api.read = AsyncMock(return_value=["decoded upload"])
    api.store = AsyncMock(
        return_value=[
            SimpleNamespace(
                file_name="notes.pdf",
                mime_type="application/pdf",
                signed_url="https://files.example.test/notes",
                storage_key="stored-key",
            )
        ]
    )
    api.remove = Mock()
    monkeypatch.setattr(routes, "read_uploads", api.read)
    monkeypatch.setattr(routes, "store_files", api.store)
    storage = SimpleNamespace(from_=Mock(return_value=SimpleNamespace(remove=api.remove)))
    monkeypatch.setattr(routes, "admin", SimpleNamespace(storage=storage))
    return api


def test_multipart_generation_queues_uploaded_files_and_normalized_seed(initial_generation_api):
    api = initial_generation_api
    response = api.client.post(
        api.path,
        data={
            "topic": "  Forest ecology  ",
            "ideas": "  Nutrient cycling  ",
            "detail_level": "detailed",
            "seed_url": " https://example.test/seed ",
        },
        files=[
            ("file", ("notes.pdf", b"PDF", "application/pdf")),
            ("files", ("diagram.png", b"image bytes", "image/png")),
            ("files", (None, "skip this placeholder")),
        ],
    )
    assert response.status_code == 202, response.text
    assert [item.filename for item in api.read.await_args.args[0]] == ["notes.pdf", "diagram.png"]
    job_id = api.mocks.create.await_args.kwargs["job_id"]
    api.store.assert_awaited_once_with(api.user_id, api.map_id, job_id, ["decoded upload"])
    redis, payload = api.mocks.enqueue.await_args.args
    assert redis is api.redis
    assert response.json()["job_id"] == payload["job_id"] == str(job_id)
    assert payload["topic"] == "Forest ecology"
    assert payload["ideas"] == "Nutrient cycling"
    assert payload["seed_url"] == "https://example.test/seed"
    assert payload["detail_level"] == "detailed"
    assert payload["seed_has_files"] is True
    assert payload["files"][0]["storage_key"] == "stored-key"
    assert (
        hashlib.sha256(payload["callback_token"].encode()).hexdigest()
        == (api.mocks.create.await_args.kwargs["callback_token_hash"])
    )
    api.remove.assert_not_called()


@pytest.mark.parametrize(
    ("data", "status", "message"),
    [
        ({}, 422, "Provide a topic"),
        ({"topic": "x" * 501}, 422, "Topic is too long"),
        ({"ideas": "x" * 20001}, 422, "Ideas text is too long"),
        ({"topic": "Trees", "seed_url": "not a URL"}, 422, "url"),
        ({"topic": "Trees", "purpose": "wrong-value"}, 422, "purpose"),
    ],
)
def test_initial_generation_rejects_unusable_seed_before_writes(initial_generation_api, data, status, message):
    api = initial_generation_api
    response = api.client.post(api.path, data=data)
    assert response.status_code == status, response.text
    assert message.casefold() in response.json()["detail"].casefold()
    api.mocks.create.assert_not_awaited()
    api.mocks.enqueue.assert_not_awaited()


@pytest.mark.parametrize("reason", ["owner", "nodes", "active", "race"])
def test_initial_generation_rejects_another_users_map_and_existing_work(initial_generation_api, reason):
    api = initial_generation_api
    if reason == "owner":
        api.mocks.owner.return_value = False
    elif reason == "nodes":
        api.pool.fetchval.return_value = 1
    elif reason == "active":
        api.mocks.active.return_value = True
    else:
        api.mocks.create.side_effect = ActiveJobAlreadyExists()

    response = api.client.post(api.path, data={"topic": "Forests"})
    assert response.status_code == (404 if reason == "owner" else 409), response.text
    api.mocks.enqueue.assert_not_awaited()
    api.pool.execute.assert_not_awaited()


@pytest.mark.parametrize("cause", ["redis", "declined"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_queue_failure_compensates_uploads_and_rejects_pending_job(initial_generation_api, cause, cleanup_fails):
    api = initial_generation_api
    if cause == "redis":
        api.app.state.redis_pool = None
    else:
        api.mocks.enqueue.return_value = None
    if cleanup_fails:
        api.remove.side_effect = OSError("Storage offline")
        api.pool.execute.side_effect = OSError("Database offline")
    response = api.client.post(api.path, files={"files": ("notes.pdf", b"PDF", "application/pdf")})
    assert response.status_code == (503 if cause == "redis" else 502), response.text
    api.remove.assert_called_once_with(["stored-key"])
    sql, job_id, reason = api.pool.execute.await_args.args
    assert "status = 'rejected'" in sql
    assert "started_at IS NULL" in sql
    assert job_id == api.mocks.create.await_args.kwargs["job_id"]
    assert "Failed to queue generation job" in reason
