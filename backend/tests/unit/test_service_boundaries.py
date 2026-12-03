from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from chat import dependencies as chat_dependencies
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from routes import users
from services import pipeline_config, queue

from db import connection


@pytest.fixture
def user_api(monkeypatch):
    app = FastAPI()
    app.include_router(users.router)
    identity = SimpleNamespace(id=str(uuid4()), email="member@example.org")
    app.dependency_overrides[users.get_current_user] = lambda: identity
    admin = MagicMock()
    monkeypatch.setattr(users, "admin", admin)
    return app, identity, admin


def test_me_reads_the_profile_from_postgres(user_api):
    app, identity, admin = user_api
    row = {"name": "Ada", "role": "user"}
    app.state.pool = SimpleNamespace(fetchrow=AsyncMock(return_value=row))

    response = TestClient(app).get("/me")

    assert response.status_code == 200
    assert response.json() == {"id": identity.id, "email": identity.email, "profile": row}
    assert str(app.state.pool.fetchrow.await_args.args[1]) == identity.id
    admin.table.assert_not_called()


@pytest.mark.parametrize("pool_fails", [False, True])
def test_me_falls_back_to_supabase_when_postgres_has_no_profile(user_api, pool_fails):
    app, identity, admin = user_api
    fetchrow = AsyncMock(side_effect=OSError("pool closed")) if pool_fails else AsyncMock(return_value=None)
    app.state.pool = SimpleNamespace(fetchrow=fetchrow)
    select = admin.table.return_value.select.return_value
    select.eq.return_value.execute.return_value = SimpleNamespace(data=[{"name": "Ada"}])

    response = TestClient(app).get("/me")

    assert response.status_code == 200
    assert response.json()["profile"] == {"name": "Ada"}
    select.eq.assert_called_once_with("id", identity.id)


def test_me_returns_identity_when_profile_providers_are_unavailable(user_api):
    app, identity, admin = user_api
    admin.table.side_effect = OSError("profile service unavailable")

    response = TestClient(app).get("/me")

    assert response.status_code == 200
    assert response.json() == {"id": identity.id, "email": identity.email, "profile": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("extension_schema", ["public", "extensions", None])
async def test_postgres_pool_registers_vector_and_json_codecs(monkeypatch, extension_schema):
    conn = SimpleNamespace(set_type_codec=AsyncMock())

    async def register_codec(data_type, *, schema, **kwargs):
        if data_type == "vector" and schema != extension_schema:
            raise LookupError(f"vector is not in {schema}")

    conn.set_type_codec.side_effect = register_codec
    pool = object()

    async def create_pool(**kwargs):
        await kwargs["init"](conn)
        return pool

    create = AsyncMock(side_effect=create_pool)
    monkeypatch.setattr(connection.asyncpg, "create_pool", create)
    assert await connection.create_db_pool("postgresql://db.example.org/app", min_size=2, max_size=5) is pool
    options = create.await_args.kwargs
    assert options["dsn"] == "postgresql://db.example.org/app"
    assert (options["min_size"], options["max_size"], options["statement_cache_size"]) == (2, 5, 0)

    registrations = conn.set_type_codec.await_args_list
    assert registrations[-1].args == ("jsonb",)
    json_codec = registrations[-1].kwargs
    assert json_codec["schema"] == "pg_catalog"
    assert json_codec["decoder"](json_codec["encoder"]({"list": [1, 2]})) == {"list": [1, 2]}
    assert json_codec["encoder"]('{"already":"json"}') == '{"already":"json"}'
    assert json_codec["decoder"]("") is None
    if extension_schema is not None:
        vector_codec = registrations[-2].kwargs
        assert vector_codec["schema"] == extension_schema
        assert vector_codec["decoder"](vector_codec["encoder"]([1, 2.75])) == [1.0, 2.75]
        assert vector_codec["decoder"]("") == []


@pytest.mark.asyncio
async def test_chat_dependency_rates_the_authenticated_user(monkeypatch):
    redis = object()
    check = AsyncMock()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis_pool=redis)))
    monkeypatch.setattr(chat_dependencies.rate_limiter, "check", check)

    await chat_dependencies.check_rate_limit(request, SimpleNamespace(id="user-1"))

    check.assert_awaited_once_with("user:user-1", api="chat", redis=redis)


def test_chat_service_dependency_reports_startup_unavailability():
    state = SimpleNamespace()
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    with pytest.raises(HTTPException) as unavailable:
        chat_dependencies.get_mindmap_service(request)
    assert unavailable.value.status_code == 503
    state.mindmap_service = object()
    assert chat_dependencies.get_mindmap_service(request) is state.mindmap_service


@pytest.mark.asyncio
async def test_pipeline_configuration_requires_pool_and_database_row():
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    with pytest.raises(HTTPException) as missing_pool:
        pipeline_config.pipeline_pool(request)
    assert missing_pool.value.status_code == 503
    pool = SimpleNamespace(fetchval=AsyncMock(side_effect=[None, {"enable_two_pass": True}]))
    request.app.state.pool = pool
    assert pipeline_config.pipeline_pool(request) is pool
    with pytest.raises(HTTPException) as missing_row:
        await pipeline_config.read_config_overrides(pool)
    assert missing_row.value.status_code == 503
    assert await pipeline_config.read_config_overrides(pool) == {"enable_two_pass": True}


@pytest.mark.asyncio
async def test_redis_setup_redacts_credentials_and_keeps_tls_settings(monkeypatch, caplog):
    pool = SimpleNamespace(close=AsyncMock())
    create = AsyncMock(return_value=pool)
    monkeypatch.setattr(queue, "create_pool", create)
    caplog.set_level("INFO", logger=queue.__name__)
    url = "rediss://service-user:test-credential@redis.example.org:6380/1"
    assert await queue.create_redis_pool(url) is pool
    config = create.await_args.args[0]
    assert (config.host, config.port, config.database, config.ssl) == ("redis.example.org", 6380, 1, True)
    assert (config.conn_timeout, config.conn_retries, config.retry_on_timeout) == (15, 10, True)
    assert "rediss://redis.example.org:6380 (tls)" in caplog.text
    assert "test-credential" not in caplog.text
    await queue.close_redis_pool(pool)
    pool.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_redis_setup_and_shutdown_tolerate_unavailability(monkeypatch, caplog):
    url = "redis://redis.example.org:bad-port"
    assert queue._redact_redis_url(url) == "<redacted-redis-url>"
    monkeypatch.setattr(queue, "create_pool", None)
    assert await queue.create_redis_pool() is None
    assert "Redis queue disabled" in caplog.text

    create = AsyncMock(side_effect=OSError("Redis is offline"))
    monkeypatch.setattr(queue, "create_pool", create)
    assert await queue.create_redis_pool("redis://redis.example.org") is None
    create.assert_awaited_once()
    pool = SimpleNamespace(close=AsyncMock(side_effect=OSError("already closed")))
    await queue.close_redis_pool(pool)
    pool.close.assert_awaited_once()
    await queue.close_redis_pool(None)
    assert "Error closing Redis connection pool" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enqueue", "task", "job_type"),
    [
        (queue.enqueue_generation_job, "generate_mindmap", "generate"),
        (queue.enqueue_node_regeneration_job, "regenerate_node_task", "regenerate_node"),
        (queue.enqueue_chat_turn_job, "chat_turn_task", "chat_turn"),
    ],
)
async def test_queue_producers_report_duplicate_job_ids(enqueue, task, job_type):
    pool = SimpleNamespace(enqueue_job=AsyncMock(return_value=None))
    payload = {"job_id": "existing-job", "job_type": "generate"}
    assert await enqueue(pool, payload) is None
    pool.enqueue_job.assert_awaited_once_with(
        task, {"job_id": "existing-job", "job_type": job_type}, _job_id="existing-job"
    )
