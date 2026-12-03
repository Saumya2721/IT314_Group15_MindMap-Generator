"""Unit tests targeting uncovered lines in chat, memory, memories, users, and auth modules."""

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from auth.dependencies import require_internal_service
from chat.dependencies import check_rate_limit, get_mindmap_service
from chat.routes import (
    _format_msg_dict,
    _safe_parse_json_dict,
    _safe_parse_proposed_action,
)
from chat.routes import router as chat_router
from chat.schemas import ActionConfirm, MessageCreate
from chat.service import (
    _as_dict_list,
    confirm_proposed_action,
    get_or_create_thread,
    get_paginated_history,
    save_message,
)
from core.supabase import get_current_user
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from main import app as main_app
from memories.routes import (
    internal_router as memories_internal_router,
)
from memories.routes import (
    memory_owner,
    worker_memory_owner,
)
from memories.routes import router as memories_router
from memories.schemas import MemoryProposeRequest
from memories.service import _jaccard, _propose_memory_locked, get_memory
from memory.callback_handler import MemoryCallbackHandler
from memory.callback_handler import router as legacy_memory_router
from memory.context_assembler import MemoryContextAssembler
from memory.routes import router as memory_router
from memory.schemas import CallbackPayload, TokenBudget
from memory.service import MemoryService
from memory.summarizer import RollingSummarizer
from memory.token_budget import TokenBudgetManager
from routes.users import router as users_router

# ---------------------------------------------------------------------------
# Helpers / Fake Supabase Query Builder
# ---------------------------------------------------------------------------


class _FakeTableQuery:
    def __init__(self, result_data=None):
        self._data = result_data

    def select(self, *args, **kwargs):
        return self

    def insert(self, *args, **kwargs):
        return self

    def update(self, *args, **kwargs):
        return self

    def eq(self, *args, **kwargs):
        return self

    def order(self, *args, **kwargs):
        return self

    def range(self, *args, **kwargs):
        return self

    def execute(self):
        return SimpleNamespace(data=self._data)


class _FakeSupabaseAdmin:
    def __init__(self, responses_by_table: dict[str, list]):
        self._responses = {k: list(v) for k, v in responses_by_table.items()}

    def table(self, name: str):
        queue = self._responses.get(name, [])
        data = queue.pop(0) if queue else []
        return _FakeTableQuery(data)


def _make_mock_pool():
    pool = MagicMock()
    pool.fetchval = AsyncMock()
    pool.fetchrow = AsyncMock()
    pool.fetch = AsyncMock()
    pool.execute = AsyncMock()
    pool.acquire.return_value.__aenter__.return_value = pool
    return pool


# ---------------------------------------------------------------------------
# 1. app/chat/dependencies.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_dependencies_rate_limit_and_service():
    req = MagicMock()
    req.app.state.redis_pool = "fake_redis"
    req.app.state.mindmap_service = "svc_instance"
    user = SimpleNamespace(id="user-123")

    with patch("chat.dependencies.rate_limiter.check", new_callable=AsyncMock) as mock_check:
        await check_rate_limit(req, user=user)
        mock_check.assert_awaited_once_with("user:user-123", api="chat", redis="fake_redis")

    assert get_mindmap_service(req) == "svc_instance"

    req_no_svc = MagicMock()
    req_no_svc.app.state = SimpleNamespace()
    with pytest.raises(HTTPException) as exc_info:
        get_mindmap_service(req_no_svc)
    assert exc_info.value.status_code == 503


# ---------------------------------------------------------------------------
# 2. app/chat/service.py
# ---------------------------------------------------------------------------


def test_chat_service_helpers_and_crud(monkeypatch):
    assert _as_dict_list("not-a-list") == []
    assert _as_dict_list([{"a": 1}, "skip", 2]) == [{"a": 1}]

    # get_or_create_thread: existing, created, empty fallback
    fake_db = _FakeSupabaseAdmin(
        {
            "chat_threads": [
                [{"id": "t-existing"}],
                [],
                [{"id": "t-created"}],
                [],
                [],
            ]
        }
    )
    monkeypatch.setattr("chat.service.db", fake_db)
    assert get_or_create_thread("m1", "u1") == "t-existing"
    assert get_or_create_thread("m1", "u1") == "t-created"
    assert get_or_create_thread("m1", "u1") == ""

    # save_message
    fake_db_save = _FakeSupabaseAdmin(
        {
            "chat_threads": [[{"id": "t-1"}], [{"id": "t-1"}]],
            "chat_messages": [[{"id": "msg-1", "content": "hi"}], []],
        }
    )
    monkeypatch.setattr("chat.service.db", fake_db_save)
    msg_in = MessageCreate(map_id="m1", content="hi", proposed_action=None)
    saved1 = save_message("u1", msg_in)
    assert saved1["id"] == "msg-1"
    assert saved1["map_id"] == "m1"
    saved2 = save_message("u1", msg_in)
    assert saved2["thread_id"] == "t-1"

    # get_paginated_history: no thread vs rows with varied proposed_action/metadata/is_confirmed
    fake_db_hist = _FakeSupabaseAdmin(
        {
            "chat_threads": [[], [{"id": "t-1"}]],
            "chat_messages": [
                [
                    {
                        "id": "m-latest",
                        "content": "plain",
                        "proposed_action": "not-json",
                        "metadata": "not-json",
                        "is_confirmed": True,
                    },
                    {
                        "id": "m-dismissed",
                        "content": "pa-dismissed",
                        "proposed_action": json.dumps({"action": "edit"}),
                        "metadata": json.dumps({"execution_status": "dismissed"}),
                        "is_confirmed": False,
                    },
                    {
                        "id": "m-confirmed",
                        "content": "pa-confirmed",
                        "proposed_action": {"action": "regen"},
                        "metadata": None,
                        "is_confirmed": True,
                    },
                    {
                        "id": "m-pending",
                        "content": "pa-pending",
                        "proposed_action": {"action": "regen"},
                        "metadata": {},
                        "is_confirmed": None,
                    },
                ]
            ],
        }
    )
    monkeypatch.setattr("chat.service.db", fake_db_hist)
    assert get_paginated_history("m1", "u1") == []
    hist = get_paginated_history("m1", "u1")
    assert len(hist) == 4
    assert hist[0]["is_confirmed"] is None  # pending
    assert hist[1]["is_confirmed"] is True  # confirmed
    assert hist[2]["is_confirmed"] is False  # dismissed
    assert hist[3]["proposed_action"] is None
    assert hist[3]["metadata"] == {}
    assert hist[3]["is_confirmed"] is True

    # confirm_proposed_action: missing message, wrong owner, valid update (with & without returned rows)
    fake_db_conf = _FakeSupabaseAdmin(
        {
            "chat_messages": [
                [],
                [{"id": "msg-2", "thread_id": "t-1"}],
                [{"id": "msg-3", "thread_id": "t-1"}],
                [{"id": "msg-3-updated", "is_confirmed": True}],
                [{"id": "msg-4", "thread_id": "t-1"}],
                [],
            ],
            "chat_threads": [
                [{"id": "t-1", "map_id": "m1", "user_id": "other-user"}],
                [{"id": "t-1", "map_id": "m1", "user_id": "u1"}],
                [{"id": "t-1", "map_id": "m1", "user_id": "u1"}],
            ],
        }
    )
    monkeypatch.setattr("chat.service.db", fake_db_conf)
    conf = ActionConfirm(is_confirmed=True)
    assert confirm_proposed_action("msg-1", "u1", conf) is None
    assert confirm_proposed_action("msg-2", "u1", conf) is None
    res3 = confirm_proposed_action("msg-3", "u1", conf)
    assert res3 is not None and res3["map_id"] == "m1"
    res4 = confirm_proposed_action("msg-4", "u1", conf)
    assert res4 is not None and res4["is_confirmed"] is True


# ---------------------------------------------------------------------------
# 3. app/chat/routes.py
# ---------------------------------------------------------------------------


def test_chat_routes_parse_helpers():
    assert _safe_parse_json_dict(None) == {}
    assert _safe_parse_json_dict("bad-json") == {}
    assert _safe_parse_json_dict(123) == {}
    assert _safe_parse_json_dict({"k": "v"}) == {"k": "v"}

    assert _safe_parse_proposed_action(None) is None
    assert _safe_parse_proposed_action("bad-json") is None
    assert _safe_parse_proposed_action(123) is None
    assert _safe_parse_proposed_action({"action": "x"}) == {"action": "x"}

    dismissed = _format_msg_dict(
        {
            "id": str(uuid4()),
            "proposed_action": {"action": "edit"},
            "metadata": {"execution_status": "dismissed"},
            "is_confirmed": False,
        },
        "map-1",
    )
    assert dismissed["is_confirmed"] is False

    plain = _format_msg_dict(
        {"id": str(uuid4()), "proposed_action": None, "metadata": {}, "is_confirmed": True},
        "map-1",
    )
    assert plain["is_confirmed"] is True


def _make_chat_client(pool, mindmap_service=None, redis_pool="fake-redis"):
    app = FastAPI()
    app.state.pool = pool
    app.state.redis_pool = redis_pool
    app.state.mindmap_service = mindmap_service or MagicMock()
    user_id = uuid4()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=str(user_id), email="u@test.com")
    app.dependency_overrides[get_mindmap_service] = lambda: app.state.mindmap_service
    app.dependency_overrides[check_rate_limit] = lambda: None
    app.include_router(chat_router)
    return TestClient(app), user_id


def test_chat_routes_send_message_and_history_branches():
    pool = _make_mock_pool()
    client, _ = _make_chat_client(pool)
    map_id = uuid4()
    target_nid = uuid4()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    # 1. target_node_id not found -> 404
    with (
        patch("chat.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("chat.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": uuid4()}]),
    ):
        res = client.post(
            "/chat/messages",
            json={"map_id": str(map_id), "content": "hello", "target_node_id": str(target_nid)},
        )
        assert res.status_code == 404

    # 2. target_node_id found + enqueue returns False -> 503 and pool.execute reject fails -> 503
    pool.fetchval = AsyncMock(return_value=uuid4())
    pool.fetchrow = AsyncMock(return_value={"summary": "s", "summary_through_message_id": uuid4()})
    pool.fetch = AsyncMock(return_value=[{"role": "user", "content": "prev"}])
    pool.execute = AsyncMock(side_effect=RuntimeError("db down"))

    with (
        patch("chat.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("chat.routes.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": target_nid, "label": "Node"}]),
        patch("chat.routes.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("chat.routes.save_message", return_value={"id": str(uuid4()), "content": "hello"}),
        patch("chat.routes.transaction", fake_tx),
        patch("chat.routes.create_generation_job", new_callable=AsyncMock),
        patch("chat.routes.enqueue_chat_turn_job", new_callable=AsyncMock, return_value=False),
    ):
        res = client.post(
            "/chat/messages",
            json={"map_id": str(map_id), "content": "hello", "target_node_id": str(target_nid)},
        )
        assert res.status_code == 503

    # 3. HTTPException inside try re-raised directly
    with (
        patch("chat.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("chat.routes.list_map_nodes", new_callable=AsyncMock, return_value=[]),
        patch("chat.routes.save_message", return_value={"id": str(uuid4()), "content": "hello"}),
        patch("chat.routes.transaction", fake_tx),
        patch("chat.routes.create_generation_job", new_callable=AsyncMock, side_effect=HTTPException(409, "conflict")),
    ):
        res = client.post("/chat/messages", json={"map_id": str(map_id), "content": "hello"})
        assert res.status_code == 409

    # 4. GET /chat/history/{map_id}
    with (
        patch("chat.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("chat.routes.get_paginated_history", return_value=[]),
    ):
        res = client.get(f"/chat/history/{map_id}")
        assert res.status_code == 200
        assert res.json() == []


def test_chat_routes_confirm_action_edge_cases():
    pool = _make_mock_pool()
    svc = MagicMock()
    svc.batch_update_graph = AsyncMock(return_value={"updated": True})
    svc.regenerate_node = AsyncMock(return_value={"job_id": str(uuid4())})
    svc.regenerate_full = AsyncMock(return_value={"job_id": str(uuid4())})
    client, user_id = _make_chat_client(pool, mindmap_service=svc)
    msg_id = uuid4()
    map_id = uuid4()
    now = datetime.now(UTC)

    # 1. Message not found -> 404
    pool.fetchrow.return_value = None
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
    assert res.status_code == 404

    # 2. Dismiss fails because already applied (latest_status != 'executing') -> 409
    pool.fetchrow.side_effect = [
        {
            "user_id": user_id,
            "map_id": map_id,
            "id": msg_id,
            "role": "assistant",
            "content": "act",
            "proposed_action": {"action": "regen_whole"},
            "is_confirmed": True,
            "metadata": {"execution_status": "applied"},
            "created_at": now,
        },
        {"is_confirmed": True, "metadata": {"execution_status": "applied"}},
    ]
    pool.fetchval.return_value = None
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": False})
    assert res.status_code == 409
    pool.fetchrow.side_effect = None

    # 3. Already confirmed & current_status == 'accepted'
    pool.fetchrow.return_value = {
        "user_id": user_id,
        "map_id": map_id,
        "id": msg_id,
        "role": "assistant",
        "content": "act",
        "proposed_action": {"action": "regen_whole"},
        "is_confirmed": True,
        "metadata": {"execution_status": "accepted", "job_id": "j-1"},
        "created_at": now,
    }
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
    assert res.status_code == 200
    assert res.json()["status"] == "accepted"

    # 4. CAS not claimed -> reloaded accepted & reloaded applied
    for reloaded_status in ("accepted", "applied"):
        pool.fetchrow.side_effect = [
            {
                "user_id": user_id,
                "map_id": map_id,
                "id": msg_id,
                "role": "assistant",
                "content": "act",
                "proposed_action": {"action": "regen_whole"},
                "is_confirmed": False,
                "metadata": {},
                "created_at": now,
            },
            {
                "id": msg_id,
                "role": "assistant",
                "content": "act",
                "proposed_action": {"action": "regen_whole"},
                "is_confirmed": True,
                "metadata": {"execution_status": reloaded_status, "job_id": "j-2"},
                "created_at": now,
            },
        ]
        pool.fetchval.return_value = None
        res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
        assert res.status_code == 200
        assert res.json()["status"] == reloaded_status
    pool.fetchrow.side_effect = None

    # 5. regen_node missing target_node_id -> 400
    pool.fetchrow.return_value = {
        "user_id": user_id,
        "map_id": map_id,
        "id": msg_id,
        "role": "assistant",
        "content": "act",
        "proposed_action": {"action_type": "regen_node"},
        "is_confirmed": False,
        "metadata": {},
        "created_at": now,
    }
    pool.fetchval.return_value = msg_id
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
    assert res.status_code == 400

    # 6. edit_proposal empty params -> 400
    pool.fetchrow.return_value["proposed_action"] = {"action_type": "edit_proposal", "parameters": {}}
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
    assert res.status_code == 400

    # 7. edit_proposal deleting root node -> 400
    root_id = uuid4()
    pool.fetchrow.return_value["proposed_action"] = {
        "action_type": "edit_proposal",
        "parameters": {"delete_nodes": [str(root_id)]},
    }
    pool.fetch.side_effect = [
        [],  # existing nodes
        [],  # existing edges
        [{"id": root_id, "node_type": "root"}],  # all_nodes_rows
        [],  # all_edges_rows
    ]
    with patch("snapshots.service.create_map_snapshot", new_callable=AsyncMock):
        res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
        assert res.status_code == 400
    pool.fetch.side_effect = None

    # 8. edit_proposal with nodes (update+create), edges (update+create), delete_nodes (non-root), update/create/delete_edges + metadata update failure
    existing_nid = uuid4()
    existing_eid = uuid4()
    del_nid = uuid4()
    pool.fetchrow.return_value["proposed_action"] = {
        "action_type": "graph_edit",
        "parameters": {
            "nodes": [{"id": str(existing_nid), "label": "U"}, {"id": str(uuid4()), "label": "C"}],
            "edges": [{"id": str(existing_eid)}, {"id": str(uuid4())}],
            "delete_nodes": [str(del_nid)],
            "update_edges": [{"id": str(existing_eid)}],
            "create_edges": [{"source": "a", "target": "b"}],
            "delete_edges": [str(uuid4())],
        },
    }
    pool.fetch.side_effect = [
        [{"id": existing_nid}],
        [{"id": existing_eid}],
        [{"id": root_id, "node_type": "root"}, {"id": del_nid, "node_type": "concept"}],
        [{"source_node_id": root_id, "target_node_id": del_nid}],
    ]
    pool.execute = AsyncMock(side_effect=RuntimeError("meta write failed"))
    with patch("snapshots.service.create_map_snapshot", new_callable=AsyncMock):
        res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
        assert res.status_code == 200
        assert res.json()["status"] == "applied"
    pool.fetch.side_effect = None
    pool.execute = AsyncMock()

    # 9. unsupported action_type -> 400 & general exception -> 500
    pool.fetchrow.return_value["proposed_action"] = {"action_type": "unknown_xyz"}
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
    assert res.status_code == 400

    pool.fetchrow.return_value["proposed_action"] = {"action_type": "regen_whole"}
    svc.regenerate_full = AsyncMock(side_effect=RuntimeError("boom"))
    res = client.post(f"/chat/actions/{msg_id}/confirm", json={"is_confirmed": True})
    assert res.status_code == 500


# ---------------------------------------------------------------------------
# 4. app/memory/*
# ---------------------------------------------------------------------------


def test_memory_routes_and_components(monkeypatch):
    pool = _make_mock_pool()
    app = FastAPI()
    app.state.pool = pool
    uid = uuid4()
    map_id = uuid4()
    job_id = uuid4()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uid, email="m@test.com")
    app.include_router(memory_router)
    client = TestClient(app)

    # /memory/context with no pool -> 503
    app.state.pool = None
    assert client.post(f"/memory/context?map_id={map_id}").status_code == 503
    app.state.pool = pool

    # /memory/context not owner -> 404
    with patch("memory.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.post(f"/memory/context?map_id={map_id}").status_code == 404

    # /memory/context no chat thread vs with chat thread & messages
    fake_admin = _FakeSupabaseAdmin(
        {
            "chat_threads": [[], [{"id": "t-1", "summary": "sum"}]],
            "chat_messages": [[{"role": "user", "content": "hi"}]],
        }
    )
    with (
        patch("memory.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("core.supabase.admin", fake_admin),
    ):
        r1 = client.post(f"/memory/context?map_id={map_id}")
        assert r1.status_code == 200 and r1.json()["context"] is None
        r2 = client.post(f"/memory/context?map_id={map_id}")
        assert r2.status_code == 200 and r2.json()["message_count"] == 1

    # /memory/context ImportError branch
    with (
        patch("memory.routes.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch.dict(sys.modules, {"core.supabase": None}),
    ):
        r_imp = client.post(f"/memory/context?map_id={map_id}")
        assert r_imp.status_code == 200 and r_imp.json()["message"] == "Supabase not configured"

    # /memory/callback branches
    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    app.state.pool = None
    assert (
        client.post(
            "/memory/callback",
            json={"job_id": str(job_id), "map_id": str(map_id), "status": "completed"},
        ).status_code
        == 503
    )
    app.state.pool = pool

    with patch("memory.routes.verify_callback_auth", new_callable=AsyncMock, return_value={"map_id": uuid4()}):
        assert (
            client.post(
                "/memory/callback",
                json={"job_id": str(job_id), "map_id": str(map_id), "status": "completed"},
            ).status_code
            == 403
        )

    with (
        patch("memory.routes.verify_callback_auth", new_callable=AsyncMock, return_value={"map_id": map_id}),
        patch("memory.routes.transaction", fake_tx),
        patch("memory.routes.update_chat_thread_summary", new_callable=AsyncMock) as mock_upd,
    ):
        res_cb = client.post(
            "/memory/callback",
            json={"job_id": str(job_id), "map_id": str(map_id), "status": "completed", "summary": "New summary"},
        )
        assert res_cb.status_code == 200
        mock_upd.assert_awaited_once()

    # /memory/summary/{map_id}
    app.state.pool = None
    assert client.get(f"/memory/summary/{map_id}").status_code == 503
    app.state.pool = pool
    with patch("memory.routes.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert client.get(f"/memory/summary/{map_id}").status_code == 404
    pool.fetchval = AsyncMock(return_value="Summary text")
    with patch("memory.routes.assert_map_owner", new_callable=AsyncMock, return_value=True):
        res_sum = client.get(f"/memory/summary/{map_id}")
        assert res_sum.status_code == 200 and res_sum.json()["has_summary"] is True

    # /memory/propose -> 410
    assert client.post("/memory/propose").status_code == 410


@pytest.mark.asyncio
async def test_memory_callback_handler_summarizer_budget_and_service():
    handler = MemoryCallbackHandler()
    assert (await handler.handle_completion(CallbackPayload(job_id="j1", map_id="", status="completed")))[
        "detail"
    ] == "Invalid map_id"
    assert (await handler.handle_completion(CallbackPayload(job_id="", map_id="m1", status="completed")))[
        "detail"
    ] == "Invalid job_id"
    failed_res = await handler.handle_completion(
        CallbackPayload(job_id="j1", map_id="m1", status="failed", error="err")
    )
    assert failed_res["action"] == "failure_logged"
    unk_res = await handler.handle_completion(CallbackPayload(job_id="j1", map_id="m1", status="weird"))
    assert unk_res["status"] == "unknown_status"

    # Legacy callback_handler router
    legacy_app = FastAPI()
    legacy_app.include_router(legacy_memory_router)
    legacy_client = TestClient(legacy_app)
    cb_resp = legacy_client.post(
        "/memory/callback",
        json={"job_id": "j2", "map_id": "m2", "status": "completed", "summary": "cached"},
    )
    assert cb_resp.status_code == 200
    sum_resp = legacy_client.get("/memory/summary/m2")
    assert sum_resp.status_code == 200 and sum_resp.json()["summary"] == "cached"

    # MemoryService handle_job_callback & get_summary
    svc = MemoryService()
    await svc.handle_job_callback(CallbackPayload(job_id="j3", map_id="m3", status="completed", summary="s3"))
    assert svc.get_summary("m3") == "s3"

    # ContextAssembler window_size slicing when needs_summary is False
    assembler = MemoryContextAssembler(summarizer=RollingSummarizer(max_messages_before_summary=20))
    msgs = [{"role": "user", "content": f"msg {i}"} for i in range(10)]
    ctx = await assembler.assemble("m3", msgs, window_size=3)
    assert len(ctx.messages) == 3

    # Summarizer fallback with no user messages & exception from llm_provider
    summarizer = RollingSummarizer()
    assert (
        summarizer._fallback_summary([{"role": "assistant", "content": "x"}])
        == "Topics discussed: (no user messages found)"
    )
    bad_llm = MagicMock()
    bad_llm.generate = AsyncMock(side_effect=RuntimeError("llm down"))
    fallback_txt = await summarizer.generate_summary([{"role": "user", "content": "topic"}], llm_provider=bad_llm)
    assert "topic" in fallback_txt

    # TokenBudgetManager.fits_in_budget
    mgr = TokenBudgetManager(TokenBudget(max_total_tokens=500, reserved_for_response=100))
    assert mgr.fits_in_budget([{"role": "user", "content": "short"}], "sum") is True


# ---------------------------------------------------------------------------
# 5. app/memories/*
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_memories_routes_and_service_edges():
    assert _jaccard("", "") == 1.0

    pool = _make_mock_pool()
    uid = uuid4()
    map_id = uuid4()

    # memory_owner dependency: admin -> 403, normal -> UUID
    req_admin = SimpleNamespace(state=SimpleNamespace(profile={"role": "admin"}))
    with pytest.raises(HTTPException) as exc:
        memory_owner(req_admin, user=SimpleNamespace(id=str(uid)))
    assert exc.value.status_code == 403
    req_user = SimpleNamespace(state=SimpleNamespace(profile={"role": "user"}))
    assert memory_owner(req_user, user=SimpleNamespace(id=str(uid))) == uid

    # get_memory -> None when missing
    pool.fetchrow.return_value = None
    assert await get_memory(pool, memory_id=uuid4(), user_id=uid) is None

    # _propose_memory_locked: whitespace content -> empty_content, missing map -> ValueError
    empty_req = MemoryProposeRequest(user_id=uid, content="   ")
    res_empty = await _propose_memory_locked(pool, empty_req)
    assert res_empty.stored is False and res_empty.reason == "empty_content"

    pool.fetchval.return_value = None
    with pytest.raises(ValueError):
        await _propose_memory_locked(pool, MemoryProposeRequest(user_id=uid, map_id=map_id, content="hello"))

    # memories routes: internal_list_memories & get_single_memory
    app = FastAPI()
    app.state.pool = pool
    app.dependency_overrides[memory_owner] = lambda: uid
    app.dependency_overrides[require_internal_service] = lambda: {"auth": "internal_service"}
    app.dependency_overrides[worker_memory_owner] = lambda: (uid, map_id)
    app.include_router(memories_router)
    app.include_router(memories_internal_router)
    client = TestClient(app)

    # scope mismatch -> 403
    assert client.get(f"/internal/memory?user_id={uuid4()}&map_id={map_id}").status_code == 403

    # valid internal_list_memories
    pool.fetchval.return_value = 0
    pool.fetch.return_value = []
    r_int = client.get(f"/internal/memory?user_id={uid}&map_id={map_id}")
    assert r_int.status_code == 200 and r_int.json()["total"] == 0

    # get_single_memory 404 and 200
    mem_id = uuid4()
    pool.fetchrow.return_value = None
    assert client.get(f"/memory/{mem_id}").status_code == 404
    pool.fetchrow.return_value = {
        "id": mem_id,
        "user_id": uid,
        "map_id": None,
        "kind": "fact",
        "memory_type": "fact",
        "content": "remember me",
        "importance": 0.9,
        "is_active": True,
        "created_at": datetime.now(UTC),
    }
    assert client.get(f"/memory/{mem_id}").status_code == 200


# ---------------------------------------------------------------------------
# 6. app/routes/users.py, app/routes/auth.py, app/auth/service.py
# ---------------------------------------------------------------------------


def test_users_me_and_auth_oauth_edges():
    pool = _make_mock_pool()
    uid = uuid4()
    app = FastAPI()
    app.state.pool = pool
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=str(uid), email="u@test.com")
    app.include_router(users_router)
    client = TestClient(app)

    # 1. pool.fetchrow returns profile
    pool.fetchrow.return_value = {"id": str(uid), "display_name": "Ada"}
    r1 = client.get("/me")
    assert r1.status_code == 200 and r1.json()["profile"]["display_name"] == "Ada"

    # 2. pool raises -> fallback to admin.table("profiles")
    pool.fetchrow.side_effect = RuntimeError("pg fail")
    fake_admin = _FakeSupabaseAdmin({"profiles": [[{"id": str(uid), "display_name": "Fallback"}]]})
    with patch("routes.users.admin", fake_admin):
        r2 = client.get("/me")
        assert r2.status_code == 200 and r2.json()["profile"]["display_name"] == "Fallback"

    # 3. both fail -> profile is None
    bad_admin = MagicMock()
    bad_admin.table.side_effect = RuntimeError("supa fail")
    with patch("routes.users.admin", bad_admin):
        r3 = client.get("/me")
        assert r3.status_code == 200 and r3.json()["profile"] is None

    # Auth callback disallowed redirect / non-http scheme -> falls back to FRONTEND_URL/auth/callback (line 90)
    main_client = TestClient(main_app)
    with patch("routes.auth.settings.FRONTEND_URL", "ftp://bad.example.com"):
        r_redir = main_client.get("/auth/callback?code=abc", follow_redirects=False)
        assert r_redir.status_code == 307
        assert r_redir.headers["location"] == "ftp://bad.example.com/auth/callback"

    # AuthService.get_google_auth_url when unconfigured (500) and unexpected error (400)
    from auth.service import AuthService

    with patch("core.supabase.is_supabase_configured", return_value=False):
        with pytest.raises(HTTPException) as exc_500:
            AuthService.get_google_auth_url()
        assert exc_500.value.status_code == 500

    with (
        patch("core.supabase.is_supabase_configured", return_value=True),
        patch("core.supabase.SUPABASE_URL", "https://proj.supabase.co"),
        patch("auth.service._generate_pkce_pair", side_effect=RuntimeError("pkce err")),
    ):
        with pytest.raises(HTTPException) as exc_400:
            AuthService.get_google_auth_url()
        assert exc_400.value.status_code == 400
