from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from maps import routes


@pytest.fixture
def updating_map(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    map_id, owner_id = uuid4(), uuid4()
    app.dependency_overrides[routes.current_user_id] = lambda: owner_id
    pool = object()
    app.state.pool = pool
    conn = SimpleNamespace(fetchrow=AsyncMock())
    owner = AsyncMock(return_value=True)
    monkeypatch.setattr(routes, "assert_map_owner", owner)

    @asynccontextmanager
    async def transaction(database):
        assert database is pool
        yield conn

    monkeypatch.setattr(routes, "transaction", transaction)
    return SimpleNamespace(
        client=TestClient(app),
        conn=conn,
        map_id=map_id,
        owner=owner,
        path=f"/api/maps/{map_id}",
    )


def test_map_update_preserves_false_and_zero_values_and_exposes_the_new_etag(updating_map):
    api = updating_map
    last_update = datetime(2026, 10, 12, 10, tzinfo=UTC)
    new_update = datetime(2026, 10, 12, 11, tzinfo=UTC)
    api.conn.fetchrow.side_effect = [
        {"updated_at": last_update.isoformat()},
        {"id": api.map_id, "title": "Refined", "is_public": False, "updated_at": new_update},
    ]

    response = api.client.patch(
        api.path,
        headers={"If-Match": f'"{last_update.isoformat()}"'},
        json={"title": " Refined  ", "description": "", "is_public": False, "view_x": 0, "view_y": -40, "view_zoom": 1},
    )

    assert response.status_code == 200
    assert response.json()["description"] == ""
    assert response.json()["is_public"] is False
    assert response.headers["ETag"] == f'"{new_update.isoformat()}"'
    locked, update = api.conn.fetchrow.await_args_list
    assert "FOR UPDATE" in locked.args[0]
    assert locked.args[1:] == (api.map_id,)
    assert update.args[1:] == (api.map_id, "Refined", "", False, 0, -40, 1)
    assert "view_x = $5" in update.args[0]


def test_stale_map_update_returns_conflict_without_writing(updating_map):
    api = updating_map
    api.conn.fetchrow.return_value = {"updated_at": datetime(2026, 10, 12, 11, tzinfo=UTC)}

    response = api.client.patch(
        api.path,
        headers={"If-Match": '"2026-10-12T10:00:00+00:00"'},
        json={"title": "Refined"},
    )

    assert response.status_code == 409
    assert "modified by another operation" in response.json()["detail"]
    assert api.conn.fetchrow.await_count == 1


@pytest.mark.parametrize(
    ("condition", "expected_status"),
    [("unauthorized", 404), ("empty_title", 400), ("map_vanished", 404), ("query_error", 500)],
)
def test_map_update_reports_failure_without_a_success_etag(updating_map, condition, expected_status):
    api = updating_map
    payload = {"title": "Refined"}
    if condition == "unauthorized":
        api.owner.return_value = False
    elif condition == "empty_title":
        payload["title"] = "   "
    elif condition == "map_vanished":
        api.conn.fetchrow.return_value = None
    else:
        api.conn.fetchrow.side_effect = OSError("database disconnected")

    response = api.client.patch(api.path, json=payload)

    assert response.status_code == expected_status
    assert "ETag" not in response.headers
    if condition in {"unauthorized", "empty_title"}:
        api.conn.fetchrow.assert_not_awaited()
