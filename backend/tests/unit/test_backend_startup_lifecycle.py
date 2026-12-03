"""Exercise backend startup, readiness, and shutdown without opening sockets."""

import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import main
import pytest
from fastapi import FastAPI, Response


@pytest.mark.asyncio
@pytest.mark.parametrize("degraded", [False, True])
async def test_lifespan_initializes_dependencies_and_closes_connected_pools(monkeypatch, degraded):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("PIPELINE_CONFIG_SERVICE_KEY", "k" * 32)
    monkeypatch.setattr(main, "app_settings", SimpleNamespace(INTERNAL_SERVICE_KEY="a" * 32))
    pool = SimpleNamespace(close=AsyncMock())
    redis = object()
    connect_db = AsyncMock(return_value=pool, side_effect=RuntimeError("database offline") if degraded else None)
    connect_redis = AsyncMock(return_value=None if degraded else redis)
    close_redis = AsyncMock()
    monkeypatch.setattr(main, "create_db_pool", connect_db)
    monkeypatch.setattr(main, "create_redis_pool", connect_redis)
    monkeypatch.setattr(main, "close_redis_pool", close_redis)
    settings = SimpleNamespace(
        llm=SimpleNamespace(max_output_tokens=400), generation=SimpleNamespace(max_generation_retries=2)
    )
    get_settings = Mock(return_value=settings, side_effect=ImportError("optional LLM component") if degraded else None)
    choose_provider = Mock(return_value=object())
    monkeypatch.setitem(sys.modules, "mindmap_llm.config", SimpleNamespace(get_settings=get_settings))
    monkeypatch.setitem(
        sys.modules, "mindmap_llm.providers.registry", SimpleNamespace(get_llm_provider=choose_provider)
    )

    app = FastAPI()
    async with main.lifespan(app):
        assert app.state.pool is (None if degraded else pool)
        assert app.state.redis_pool is (None if degraded else redis)
        assert app.state.generation is app.state.mindmap_service
        assert app.state.mindmap_service.generator is app.state.llm_generator
        if degraded:
            assert app.state.llm_generator is None
            choose_provider.assert_not_called()
        else:
            assert isinstance(app.state.llm_generator, main.MindMapGenerator)
            choose_provider.assert_called_once_with(settings)
        pool.close.assert_not_awaited()
        close_redis.assert_not_awaited()

    if degraded:
        pool.close.assert_not_awaited()
        close_redis.assert_not_awaited()
    else:
        close_redis.assert_awaited_once_with(redis)
        pool.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_production_refuses_placeholder_worker_credentials_before_connecting(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("PIPELINE_CONFIG_SERVICE_KEY", raising=False)
    monkeypatch.setattr(
        main, "app_settings", SimpleNamespace(INTERNAL_SERVICE_KEY="your-secure-internal-service-secret")
    )
    connect = AsyncMock()
    monkeypatch.setattr(main, "create_db_pool", connect)
    with pytest.raises(RuntimeError, match="Production worker credentials"):
        async with main.lifespan(FastAPI()):
            pytest.fail("credentials should have been rejected")
    connect.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("database_failure", [False, True])
async def test_readiness_requires_the_database_and_redis_to_respond(monkeypatch, database_failure):
    db = SimpleNamespace(fetchval=AsyncMock(side_effect=OSError("database disconnected") if database_failure else None))
    redis = SimpleNamespace(ping=AsyncMock(return_value=True))
    monkeypatch.setattr(main.app.state, "pool", db, raising=False)
    monkeypatch.setattr(main.app.state, "redis_pool", redis, raising=False)
    response = Response()
    data = await main.health_readiness(response)
    assert data["status"] == ("not_ready" if database_failure else "ready")
    assert data["database"] == ("disconnected" if database_failure else "connected")
    assert data["redis"] == "connected"
    assert response.status_code == (503 if database_failure else 200)
    db.fetchval.assert_awaited_once_with("SELECT 1")
    redis.ping.assert_awaited_once()


def test_openapi_skips_non_object_extensions(monkeypatch):
    monkeypatch.setattr(main.app, "openapi_schema", None)
    result = {"components": {"schemas": {"Extension": False, "Upload": {"properties": {"file": {}, "files": {}}}}}}
    monkeypatch.setattr(main, "get_openapi", Mock(return_value=result))
    schema = main.custom_openapi()
    assert schema["components"]["schemas"]["Extension"] is False
    assert schema["components"]["schemas"]["Upload"]["properties"]["files"]["items"]["format"] == "binary"
    assert main.custom_openapi() is schema


def test_script_entrypoint_launches_the_backend_app(monkeypatch):
    launch = Mock()
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=launch))
    runpy.run_path(main.__file__, run_name="__main__")
    launch.assert_called_once_with("main:app", host="0.0.0.0", port=8000, reload=True)


@pytest.mark.asyncio
async def test_optional_queue_dependency_can_be_absent_and_pool_is_resolved_from_app_state(monkeypatch):
    import builtins

    from services import queue

    standard_import = builtins.__import__

    def load(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "arq" and globals and globals.get("__name__") == "queue_optional_dependency_fixture":
            raise ImportError("arq not installed")
        return standard_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", load)
    optional = runpy.run_path(queue.__file__, run_name="queue_optional_dependency_fixture")
    assert await optional["create_redis_pool"]("redis://localhost") is None
    pool = object()
    assert queue.get_redis_pool(SimpleNamespace(state=SimpleNamespace(redis_pool=pool))) is pool
    assert queue.get_redis_pool(SimpleNamespace(redis_pool=pool)) is pool
    assert queue.get_redis_pool(object()) is None
