from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from asyncpg import UniqueViolationError
from fastapi import HTTPException, Response
from memories import routes, service
from memories.schemas import MemoryPatchRequest, MemoryProposeRequest, MemoryProposeResponse

pytestmark = pytest.mark.asyncio


@pytest.fixture
def store():
    uid, mid, memory = uuid4(), uuid4(), uuid4()
    pool = AsyncMock()
    row = {
        "id": memory,
        "map_id": mid,
        "user_id": uid,
        "content": "Remember this",
        "kind": "convention",
        "created_at": datetime.now(UTC),
    }
    pool.fetchrow.return_value = row
    pool.fetch.return_value = [row]
    pool.fetchval.return_value = 1
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(pool=pool)), state=SimpleNamespace(profile={"role": "user"})
    )
    return request, pool, row


@pytest.mark.parametrize("active", [True, False])
async def test_list_keeps_scoped_results_if_access_timestamp_update_fails(store, active):
    _, pool, row = store
    pool.execute.side_effect = RuntimeError("read-only database")
    items, total = await service.list_memories(
        pool, user_id=row["user_id"], map_id=row["map_id"], is_active=active, include_global=True
    )
    assert total == 1 and items[0]["scope"] == "map" and items[0]["kind"] == "fact"
    query, uid, mid = pool.fetchval.await_args.args
    assert (uid, mid) == (row["user_id"], row["map_id"])
    assert "map_id IS NULL" in query
    assert ("is_active = true" if active else "is_active = false") in query


@pytest.mark.parametrize(
    "changes,values",
    [
        ({"kind": "decision", "importance": 0.7, "is_active": True}, [True, "decision", "decision", 0.7]),
        ({"memory_type": "convention", "is_active": False}, [False, "convention", "fact"]),
        ({}, []),
    ],
)
async def test_patch_preserves_owner_scope_and_normalizes_update_arguments(store, changes, values):
    _, pool, row = store
    updated = await service.patch_memory(
        pool, user_id=row["user_id"], memory_id=row["id"], payload=MemoryPatchRequest(**changes)
    )
    assert updated["id"] == row["id"]
    query, *args = pool.fetchrow.await_args.args
    assert args == [*values, row["id"], row["user_id"]]
    if changes:
        assert "updated_at = now()" in query
        assert ("disabled_at = NULL" if changes["is_active"] else "disabled_at = now()") in query
    else:
        assert query.startswith("SELECT")
        pool.execute.assert_awaited_once()


@pytest.mark.parametrize(
    "status,found,expected",
    [("running", True, 200), ("failed", True, 403), ("rejected", True, 403), ("completed", False, 403)],
)
async def test_worker_scope_comes_from_job_and_active_map_owner(store, monkeypatch, status, found, expected):
    request, pool, row = store
    job = uuid4()
    monkeypatch.setattr(
        routes, "verify_callback_auth", AsyncMock(return_value={"map_id": row["map_id"], "status": status})
    )
    pool.fetchval.return_value = row["user_id"] if found else None
    if expected == 200:
        assert await routes.worker_memory_owner(request, job) == (row["user_id"], row["map_id"])
    else:
        with pytest.raises(HTTPException) as exc:
            await routes.worker_memory_owner(request, job)
        assert exc.value.status_code == expected
    assert pool.fetchval.await_args.args[1:] == (row["map_id"], job)


@pytest.mark.parametrize("case", ["accepted", "duplicate", "forbidden", "missing", "scope"])
async def test_worker_proposals_return_stored_or_failure_status(store, monkeypatch, case):
    request, _, row = store
    uid, mid = row["user_id"], row["map_id"]
    response = Response()
    save = AsyncMock(return_value=MemoryProposeResponse(stored=case == "accepted", reason=case))
    if case == "forbidden":
        save.side_effect = PermissionError("not owner")
    if case == "missing":
        save.side_effect = ValueError("map missing")
    monkeypatch.setattr(routes, "propose_memory", save)
    monkeypatch.setattr(routes.rate_limiter, "check", AsyncMock())
    payload = MemoryProposeRequest(user_id=uid, map_id=uuid4() if case == "scope" else mid, content="Use short labels")
    if case in ("accepted", "duplicate"):
        result = await routes.propose_memory_route(payload, request, response, (uid, mid))
        assert result.reason == case and response.status_code == (201 if result.stored else 200)
    else:
        with pytest.raises(HTTPException) as exc:
            await routes.propose_memory_route(payload, request, response, (uid, mid))
        assert exc.value.status_code == (404 if case == "missing" else 403)
        if case == "scope":
            save.assert_not_awaited()


@pytest.mark.parametrize("case", ["patch_missing", "conflict", "delete", "delete_missing", "pool_missing"])
async def test_public_memory_status(store, case):
    request, pool, row = store
    if case == "delete":
        pool.execute.return_value = "DELETE 1"
        assert await routes.delete_single_memory(row["id"], request, row["user_id"]) == {
            "deleted": True,
            "id": str(row["id"]),
        }
        return
    if case == "pool_missing":
        request.app.state.pool = None
    pool.execute.return_value = "DELETE 0"
    pool.fetchrow.return_value = None
    if case == "conflict":
        pool.fetchrow.side_effect = UniqueViolationError("duplicate")
    with pytest.raises(HTTPException) as exc:
        if case == "delete_missing":
            await routes.delete_single_memory(row["id"], request, row["user_id"])
        else:
            await routes.patch_single_memory(
                row["id"], MemoryPatchRequest(content="Remember this"), request, row["user_id"]
            )
    assert exc.value.status_code == {"pool_missing": 503, "conflict": 409}.get(case, 404)
