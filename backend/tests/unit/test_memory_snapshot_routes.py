from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from core import supabase
from fastapi import FastAPI
from fastapi.testclient import TestClient
from maps import routes as maps_routes
from memory import routes
from memory.callback_handler import MemoryCallbackHandler


@pytest.fixture
def memory_api(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    pool = SimpleNamespace(fetchval=AsyncMock(return_value="Existing summary"))
    app.state.pool = pool
    connection = object()

    @asynccontextmanager
    async def transaction(request_pool):
        assert request_pool is pool
        yield connection

    monkeypatch.setattr(routes, "transaction", transaction)
    user_id, map_id, job_id = uuid4(), uuid4(), uuid4()
    app.dependency_overrides[routes.get_current_user] = lambda: SimpleNamespace(id=user_id)
    owner = AsyncMock(return_value=True)
    verify = AsyncMock(return_value={"map_id": map_id})
    update = AsyncMock()
    monkeypatch.setattr(routes, "assert_map_owner", owner)
    monkeypatch.setattr(routes, "verify_callback_auth", verify)
    monkeypatch.setattr(routes, "update_chat_thread_summary", update)
    monkeypatch.setattr(MemoryCallbackHandler, "_summary_cache", {})
    return SimpleNamespace(
        client=TestClient(app),
        app=app,
        pool=pool,
        connection=connection,
        map_id=map_id,
        job_id=job_id,
        user_id=user_id,
        owner=owner,
        verify=verify,
        update=update,
    )


@pytest.mark.parametrize("with_history", [True, False])
def test_owner_can_build_context_from_real_memory_service(memory_api, monkeypatch, with_history):
    api = memory_api
    chat = Mock()
    chat.select.return_value.eq.return_value.execute.return_value.data = (
        [{"id": "thread-1", "summary": "Previous conversation"}] if with_history else []
    )
    messages = Mock()
    messages.select.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"role": "user", "content": "Explain loops"},
        {"role": "assistant", "content": "Loops repeat an action."},
    ]
    admin = Mock()
    admin.table.side_effect = {"chat_threads": chat, "chat_messages": messages}.__getitem__
    monkeypatch.setattr(supabase, "admin", admin)

    response = api.client.post("/api/memory/context", params={"map_id": str(api.map_id)})

    assert response.status_code == 200
    assert response.json()["map_id"] == str(api.map_id)
    api.owner.assert_awaited_once_with(api.pool, api.map_id, api.user_id)
    if with_history:
        body = response.json()
        assert body["message_count"] == 2
        assert body["summary"] == "Previous conversation"
        assert body["has_summary"] is True
        assert "Explain loops" in body["formatted_context"]
        assert "Loops repeat an action." in body["formatted_context"]
    else:
        assert response.json()["context"] is None
        assert response.json()["message"] == "No chat history found"
        messages.select.assert_not_called()


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/memory/context"),
        ("GET", "/api/memory/summary/{map_id}"),
    ],
)
@pytest.mark.parametrize("status", [404, 503])
def test_private_memory_endpoints_require_pool_and_map_ownership(memory_api, method, path, status):
    api = memory_api
    if status == 404:
        api.owner.return_value = False
    else:
        api.app.state.pool = None

    response = api.client.request(
        method,
        path.format(map_id=api.map_id),
        params={"map_id": str(api.map_id)},
    )

    assert response.status_code == status
    api.pool.fetchval.assert_not_called()


@pytest.mark.parametrize("summary", ["Stored summary", None])
def test_summary_endpoint_reports_presence_and_value(memory_api, summary):
    api = memory_api
    api.pool.fetchval.return_value = summary
    response = api.client.get(f"/api/memory/summary/{api.map_id}")
    assert response.status_code == 200
    assert response.json() == {"map_id": str(api.map_id), "summary": summary, "has_summary": summary is not None}


@pytest.mark.parametrize(
    "summary,matching,status", [(None, True, 200), ("Durable summary", True, 200), ("Another map", False, 403)]
)
def test_callback_only_stores_a_summary_for_the_verified_map(memory_api, summary, matching, status):
    api = memory_api
    if not matching:
        api.verify.return_value = {"map_id": uuid4()}
    response = api.client.post(
        "/api/memory/callback",
        json={
            "map_id": str(api.map_id),
            "job_id": str(api.job_id),
            "status": "completed",
            "summary": summary,
        },
    )
    assert response.status_code == status
    assert api.verify.await_args.args[0] == api.job_id
    if matching and summary:
        api.update.assert_awaited_once_with(api.connection, map_id=api.map_id, summary=summary)
        assert response.json()["action"] == "summary_stored"
        assert MemoryCallbackHandler().get_cached_summary(str(api.map_id)) == summary
    else:
        api.update.assert_not_awaited()
        if matching:
            assert response.json()["action"] == "no_summary"


def test_legacy_memory_proposal_endpoint_is_retired(memory_api):
    response = memory_api.client.post("/api/memory/propose")
    assert response.status_code == 410


@pytest.mark.parametrize("location", ["snapshot_data", "graph", "serialized_columns", "broken_columns"])
def test_both_snapshot_endpoints_normalize_older_graph_formats(monkeypatch, location):
    app = FastAPI()
    app.include_router(maps_routes.router)
    map_id, user_id, snapshot_id = uuid4(), uuid4(), uuid4()
    app.state.pool = object()
    app.dependency_overrides[maps_routes.current_user_id] = lambda: user_id
    monkeypatch.setattr(maps_routes, "assert_map_owner", AsyncMock(return_value=True))
    detail = {
        "id": snapshot_id,
        "map_id": map_id,
        "version_no": 4,
        "created_at": datetime(2026, 3, 1, tzinfo=UTC),
    }
    nodes = [{"id": "n", "label": "Root"}]
    edges = [{"source": "n", "target": "other"}]
    if location in {"snapshot_data", "graph"}:
        detail[location] = {"nodes": nodes, "edges": edges}
    elif location == "serialized_columns":
        detail.update(nodes_snapshot='[{"id":"n","label":"Root"}]', edges_snapshot='[{"source":"n","target":"other"}]')
    else:
        detail.update(nodes_snapshot="{invalid", edges_snapshot="{invalid")
        nodes = []
        edges = []

    monkeypatch.setattr(maps_routes, "list_map_snapshots", AsyncMock(return_value=[detail]))
    monkeypatch.setattr(maps_routes, "get_map_snapshot", AsyncMock(return_value=detail))
    client = TestClient(app)

    collection = client.get(f"/api/maps/{map_id}/snapshots")
    single = client.get(f"/api/maps/{map_id}/snapshots/{snapshot_id}")

    assert collection.status_code == single.status_code == 200
    for snapshot in (collection.json()[0], single.json()):
        assert snapshot["id"] == str(snapshot_id)
        assert snapshot["version_number"] == 4
        assert snapshot["nodes_count"] == len(nodes)
        assert snapshot["edges_count"] == len(edges)
        assert snapshot["snapshot_data"] == {"nodes": nodes, "edges": edges}
