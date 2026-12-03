import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from memory import extraction, integration
from memory.client import MemoryClient
from memory.schemas import UserMemory

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("case", ["active", "inactive", "empty", "offline", "anonymous"])
async def test_worker_injects_only_usable_memories(monkeypatch, case):
    uid = uuid4()
    memory = UserMemory(user_id=uid, content="Use concise summaries", is_active=case != "inactive")
    client = AsyncMock()
    client.retrieve_user_memories.return_value = [] if case == "empty" else [memory]
    if case == "offline":
        client.retrieve_user_memories.side_effect = RuntimeError("offline")
    monkeypatch.setattr(integration, "MemoryClient", lambda **kwargs: client)
    prompt, memories = await integration.retrieve_and_inject_memories(
        system_prompt="Make a map.",
        query="summaries",
        user_id=None if case == "anonymous" else uid,
        map_id=None,
        callback_base_url="https://test.invalid",
        callback_token="token",
        llm_provider="fake",
        llm_model="fake",
    )
    if case == "active":
        assert memory.content in prompt and prompt.startswith("Make a map.")
        assert memories == [memory]
    else:
        assert (prompt, memories) == ("Make a map.", [])
    assert client.aclose.await_count == (0 if case == "anonymous" else 1)


@pytest.mark.parametrize("reply", ["valid", "invalid_json", "offline", "empty", "store_error"])
async def test_extract_and_store_filters_candidates_and_scopes_decisions(reply):
    llm, client = AsyncMock(), AsyncMock()
    proposals = [
        {"content": "Use hierarchical layouts for all maps", "kind": "preference", "importance_score": 0.9},
        {"content": "Organize this map by semester", "kind": "decision", "importance_score": 0.9},
        {"content": "", "kind": "fact"},
    ]
    payload = json.dumps({"memories": [] if reply == "empty" else proposals})
    llm.generate.return_value = SimpleNamespace(text="invalid" if reply == "invalid_json" else payload)
    if reply == "offline":
        llm.generate.side_effect = RuntimeError("offline")
    client.propose_memory.side_effect = (
        RuntimeError("failed")
        if reply == "store_error"
        else [SimpleNamespace(stored=False), SimpleNamespace(stored=True)]
    )
    uid, map_id = uuid4(), uuid4()
    count = await extraction.extract_and_propose_memories_async(
        llm=llm,
        memory_client=client,
        user_id=uid,
        map_id=map_id,
        user_inputs=["Please remember my preferred organization for future maps."],
        interaction_summary="Selected layout",
        existing_memories=["Use short labels"],
    )
    assert count == (1 if reply == "valid" else 0)
    client.aclose.assert_awaited_once()
    if reply == "valid":
        requests = [call.kwargs for call in client.propose_memory.await_args_list]
        assert [(req["kind"], req["map_id"]) for req in requests] == [("preference", None), ("decision", map_id)]
    elif reply != "store_error":
        client.propose_memory.assert_not_awaited()


@pytest.mark.parametrize("starter", ["integration", "extraction"])
async def test_background_task_can_be_awaited_and_skips_missing_user(monkeypatch, starter):
    client = AsyncMock()
    module = integration if starter == "integration" else extraction
    monkeypatch.setattr(module, "MemoryClient", lambda **kwargs: client)
    worker = AsyncMock(return_value=1)
    monkeypatch.setattr(module, "extract_and_propose_memories_async", worker)
    options = dict(llm=AsyncMock(), map_id=None, user_inputs=["Remember this layout"])
    if starter == "integration":
        start = integration.fire_and_forget_memory_extraction
        options.update(callback_base_url="https://test.invalid", callback_token="token")
    else:
        start = extraction.schedule_memory_extraction
        options.update(base_url="https://test.invalid", token="token")
    assert start(user_id=None, **options) is None
    uid = uuid4()
    await start(user_id=uid, **options)
    assert worker.await_args.kwargs["user_id"] == uid
    if starter == "integration":
        worker.side_effect = RuntimeError("worker stopped")
        await start(user_id=uid, **options)
        assert client.aclose.await_count == 2


@pytest.mark.parametrize("outcome", ["fallback", "rejected", "timeout", "invalid_json", "disabled"])
async def test_memory_http_contract(monkeypatch, outcome):
    uid, mid, jid = uuid4(), uuid4(), uuid4()
    paths = []

    def server(request):
        paths.append(request.url.path)
        assert request.headers["X-Internal-Job-ID"] == str(jid)
        if outcome == "timeout":
            raise httpx.ReadTimeout("offline")
        if outcome == "invalid_json":
            return httpx.Response(200, content=b"not json")
        if outcome == "rejected":
            return httpx.Response(403)
        if not request.url.path.startswith("/api/"):
            return httpx.Response(404)
        if request.method == "GET":
            assert request.url.params["map_id"] == str(mid)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "user_id": str(uid),
                            "content": "Use summaries",
                            "memory_type": "convention",
                            "importance": 0.7,
                        },
                        {"content": ""},
                    ]
                },
            )
        assert json.loads(request.content)["map_id"] == str(mid)
        return httpx.Response(201, json={"stored": True, "reason": "accepted"})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(server), **kw))
    client = MemoryClient("" if outcome == "disabled" else "https://test.invalid", "token", job_id=jid)
    try:
        memories = await client.retrieve_user_memories(uid, mid)
        response = await client.propose_memory(uid, "Use summaries", memory_type="convention", map_id=mid)
    finally:
        await client.aclose()
    if outcome == "fallback":
        assert [(m.content, m.kind, m.importance_score) for m in memories] == [("Use summaries", "fact", 0.7)]
        assert response.stored and paths == [
            "/internal/memory",
            "/api/internal/memory",
            "/internal/memory/propose",
            "/api/internal/memory/propose",
        ]
    else:
        assert memories == [] and not response.stored
        if outcome == "disabled":
            assert not paths and response.reason == "no_backend_url"
        if outcome == "timeout":
            assert response.reason == "transport_error"
