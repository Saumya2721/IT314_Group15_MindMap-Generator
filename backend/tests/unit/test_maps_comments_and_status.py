"""Exercise map job status and comment ownership through the actual API router."""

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
def maps_api(monkeypatch):
    user, map_id, node, comment, job = (uuid4() for _ in range(5))
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.current_user_id] = lambda: user
    app.state.pool = pool = SimpleNamespace(fetchrow=AsyncMock())
    timestamp = datetime(2026, 12, 3, tzinfo=UTC)
    record = {
        "id": comment,
        "map_id": map_id,
        "node_id": node,
        "user_id": user,
        "content": "Older comment",
        "status": "open",
        "created_at": timestamp,
        "updated_at": timestamp,
    }
    dependencies = {
        "assert_map_owner": True,
        "get_node_by_id": {"id": node},
        "get_node_comment": record,
        "list_node_comments": [record],
        "create_node_comment": record,
        "update_node_comment": record,
        "delete_node_comment": True,
        "get_chat_messages": [{"role": "user", "content": "Previous turn"}],
    }
    fake = {}
    for name, value in dependencies.items():
        fake[name] = AsyncMock(return_value=value)
        monkeypatch.setattr(routes, name, fake[name])
    return SimpleNamespace(
        client=TestClient(app),
        app=app,
        user=user,
        pool=pool,
        map_id=map_id,
        node=node,
        comment=comment,
        job=job,
        record=record,
        db=SimpleNamespace(**fake),
        base=f"/api/maps/{map_id}/nodes/{node}/comments",
    )


@pytest.mark.parametrize(
    ("method", "suffix", "body", "status"),
    [
        ("POST", False, {"content": "New comment"}, 201),
        ("GET", False, None, 200),
        ("PATCH", True, {"status": "resolved"}, 200),
        ("DELETE", True, None, 204),
    ],
)
@pytest.mark.parametrize("missing", [None, "map", "node"])
def test_comment_route_scope(maps_api, method, suffix, body, status, missing):
    api = maps_api
    if missing == "map":
        api.db.assert_map_owner.return_value = False
    elif missing == "node":
        api.db.get_node_by_id.return_value = None
    path = f"{api.base}/{api.comment}" if suffix else api.base
    response = api.client.request(method, path, json=body) if body is not None else api.client.request(method, path)
    if missing:
        assert response.status_code == 404
        assert response.json()["detail"].lower().startswith(missing)
        api.db.create_node_comment.assert_not_awaited()
        api.db.update_node_comment.assert_not_awaited()
        api.db.delete_node_comment.assert_not_awaited()
    else:
        assert response.status_code == status, response.text
        if method == "POST":
            api.db.create_node_comment.assert_awaited_once_with(
                api.pool, map_id=api.map_id, node_id=api.node, user_id=api.user, content="New comment"
            )
        elif method == "GET":
            assert response.json()[0]["content"] == api.record["content"]
        elif method == "PATCH":
            api.db.update_node_comment.assert_awaited_once_with(
                api.pool, api.map_id, api.comment, content=None, status="resolved"
            )
        else:
            assert response.content == b""
            api.db.delete_node_comment.assert_awaited_once_with(api.pool, api.map_id, api.comment)


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
@pytest.mark.parametrize("case", ["missing", "wrong node", "deleted meanwhile"])
def test_comment_mutation_rejects_stale_or_mismatched_records(maps_api, method, case):
    api = maps_api
    if case == "missing":
        api.db.get_node_comment.return_value = None
    elif case == "wrong node":
        api.db.get_node_comment.return_value = {**api.record, "node_id": uuid4()}
    else:
        api.db.update_node_comment.return_value = None
        api.db.delete_node_comment.return_value = False
    path = f"{api.base}/{api.comment}"
    response = api.client.patch(path, json={"content": "Replacement"}) if method == "PATCH" else api.client.delete(path)
    assert response.status_code == 404
    assert response.json()["detail"] == (
        "Comment does not belong to this node" if case == "wrong node" else "Comment not found"
    )


def test_map_owner_can_resolve_other_authors_comments_but_cannot_edit_their_text(maps_api):
    api = maps_api
    api.db.get_node_comment.return_value = {**api.record, "user_id": uuid4()}
    path = f"{api.base}/{api.comment}"
    rejected = api.client.patch(path, json={"content": "Rewritten"})
    assert rejected.status_code == 403
    api.db.update_node_comment.assert_not_awaited()
    resolved = api.client.patch(path, json={"status": "resolved"})
    assert resolved.status_code == 200


@pytest.mark.parametrize("scoped", [True, False])
def test_job_status_checks_ownership_and_bounds_error_text(maps_api, scoped):
    api = maps_api
    path = f"/api/maps/{api.map_id}/jobs/{api.job}" if scoped else f"/api/jobs/{api.job}"
    api.pool.fetchrow.return_value = {"id": api.job, "map_id": api.map_id, "error_message": "e" * 800}
    response = api.client.get(path)
    assert response.status_code == 200
    assert response.json()["error_message"] == "e" * 500
    api.db.assert_map_owner.assert_awaited_with(api.pool, api.map_id, api.user)
    api.db.assert_map_owner.return_value = False
    assert api.client.get(path).status_code == 404
    api.db.assert_map_owner.return_value = True
    api.pool.fetchrow.return_value = None
    assert api.client.get(path).json()["detail"] == "Job not found"


def test_chat_history_owner_and_pool_checks(maps_api):
    api = maps_api
    path = f"/api/maps/{api.map_id}/chat"
    response = api.client.get(path)
    assert response.status_code == 200
    assert response.json() == [{"role": "user", "content": "Previous turn"}]
    api.db.assert_map_owner.return_value = False
    assert api.client.get(path).status_code == 404
    api.app.state.pool = None
    assert api.client.get(path).status_code == 503


@pytest.fixture
def editable_graph_api(maps_api, monkeypatch):
    api = maps_api
    api.root = uuid4()
    api.leaf = uuid4()
    api.edge = uuid4()
    api.nodes = [
        {"id": api.root, "label": "Root", "node_type": "root"},
        {"id": api.node, "label": "Branch", "node_type": "branch"},
        {"id": api.leaf, "label": "Leaf", "node_type": "default"},
    ]
    api.edges = [
        {"id": api.edge, "source_node_id": api.root, "target_node_id": api.node},
        {"id": uuid4(), "source_node_id": api.node, "target_node_id": api.leaf},
    ]
    api.conn = object()

    @asynccontextmanager
    async def transaction(pool):
        assert pool is api.pool
        yield api.conn

    async def find_node(_pool, _map_id, node_id):
        return next((node for node in api.nodes if node["id"] == node_id), None)

    api.db.get_node_by_id.side_effect = find_node
    dependencies = {
        "get_edge_by_id": api.edges[0],
        "list_map_nodes": api.nodes,
        "list_map_edges": api.edges,
        "lock_map_for_mutation": 7,
        "check_and_bump_map_version": 8,
        "update_map_node": api.nodes[1],
        "update_map_edge": api.edges[0],
    }
    for name, value in dependencies.items():
        stub = AsyncMock(return_value=value)
        monkeypatch.setattr(routes, name, stub)
        setattr(api.db, name, stub)
    monkeypatch.setattr(routes, "transaction", transaction)
    api.nodes_path = f"/api/maps/{api.map_id}/nodes"
    api.edges_path = f"/api/maps/{api.map_id}/edges"
    return api


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("missing map", 404),
        ("missing node", 404),
        ("unchanged", 200),
        ("promote", 400),
        ("demote", 400),
        ("vanished before lock", 404),
        ("vanished before update", 404),
        ("updated", 200),
    ],
)
def test_node_editing_revalidates_root_designation_under_the_mutation_lock(editable_graph_api, condition, expected):
    api = editable_graph_api
    target, payload = api.node, {"node_type": "branch"}
    if condition == "missing map":
        api.db.assert_map_owner.return_value = False
    elif condition == "missing node":
        target = uuid4()
    elif condition == "unchanged":
        payload = {}
    elif condition == "promote":
        payload = {"node_type": "root"}
    elif condition == "demote":
        target = api.root
    elif condition == "vanished before lock":
        api.db.get_node_by_id.side_effect = [api.nodes[1], None]
    elif condition == "vanished before update":
        api.db.update_map_node.return_value = None

    response = api.client.patch(f"{api.nodes_path}/{target}", json=payload)
    assert response.status_code == expected, response.text
    if condition == "updated":
        assert response.json()["map_version"] == 8
        api.db.update_map_node.assert_awaited_once_with(api.conn, api.map_id, target, payload)
        api.db.check_and_bump_map_version.assert_awaited_once()
    else:
        api.db.check_and_bump_map_version.assert_not_awaited()


@pytest.mark.parametrize(
    ("case", "expected", "detail"),
    [
        ("duplicate orientation", 200, ""),
        ("self loop", 400, "Self-loops"),
        ("unknown source", 422, "Source node does not belong"),
        ("unknown target", 422, "Target node does not belong"),
        ("loop", 400, "create a cycle"),
        ("invalid topology", 422, "GraphValidationError"),
        ("disappeared", 404, "Edge not found"),
    ],
)
def test_reconnection_checks_scope_cycles_and_post_update_topology(editable_graph_api, case, expected, detail):
    api = editable_graph_api
    payload = {"source_node_id": str(api.root)}
    if case == "self loop":
        payload["target_node_id"] = str(api.root)
    elif case == "unknown source":
        payload["source_node_id"] = str(uuid4())
    elif case == "unknown target":
        payload["target_node_id"] = str(uuid4())
    elif case == "loop":
        payload["source_node_id"] = str(api.leaf)
    elif case == "invalid topology":
        api.db.list_map_edges.side_effect = [api.edges, [api.edges[0]]]
    elif case == "disappeared":
        api.db.update_map_edge.return_value = None
    response = api.client.patch(f"{api.edges_path}/{api.edge}", json=payload)
    assert response.status_code == expected, response.text
    if expected == 200:
        assert response.json()["map_version"] == 8
        api.db.check_and_bump_map_version.assert_awaited_once()
    else:
        assert detail in str(response.json()["detail"])
        api.db.check_and_bump_map_version.assert_not_awaited()


@pytest.mark.parametrize("route", ["list", "get", "empty patch"])
def test_edge_reads_accept_map_owner_and_report_absent_edges(editable_graph_api, route):
    api = editable_graph_api

    def request():
        if route == "list":
            return api.client.get(api.edges_path)
        if route == "get":
            return api.client.get(f"{api.edges_path}/{api.edge}")
        return api.client.patch(f"{api.edges_path}/{api.edge}", json={})

    response = request()
    assert response.status_code == 200, response.text
    payload = response.json()
    assert (payload[0] if route == "list" else payload)["id"] == str(api.edge)
    if route != "list":
        api.db.get_edge_by_id.return_value = None
        assert request().status_code == 404
    api.db.assert_map_owner.return_value = False
    assert request().status_code == 404
    api.db.check_and_bump_map_version.assert_not_awaited()
