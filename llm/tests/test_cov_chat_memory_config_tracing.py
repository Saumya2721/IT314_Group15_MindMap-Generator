"""Coverage tests for __init__.py, config, contracts, callback, dynamic_config, tracing, chat/*, and memory/*."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from arq import Retry
from callback.client import JobCallbackClient, NullCallbackClient, replay_terminal_callback
from chat.agent import run_chat_turn
from chat.context import assemble_chat_context
from chat.intents import classify_intent
from chat.prompts import (
    build_chat_qa_user_prompt,
    build_proposal_user_prompt,
    build_small_talk_user_prompt,
)
from chat.proposals import build_action_proposal
from chat.qa import answer_question
from chat.token_budget import TokenBudget
from config import _get_research_engine
from contracts.models import (
    BranchContext,
    ChatIntent,
    ChatMessage,
    ChatTurnRequest,
    EdgeDraft,
    GenerationRequest,
    MapSnapshot,
    NodeDraft,
)
from dynamic_config.manager import DynamicConfigManager
from dynamic_config.prompt_manager import PromptTemplateManager
from dynamic_config.schema import DynamicPipelineConfig, LLMProviderConfig
from memory.extraction import extract_and_propose_memories_async
from memory.prompt import inject_memories_into_system_prompt
from memory.schemas import ProposedMemory
from memory.scoring import (
    calculate_importance_score,
    deduplicate_and_filter_proposals,
    token_jaccard_similarity,
)
from providers.decision_model import ClassifyResult
from providers.registry import SafeDecisionModel

from tests.conftest import FakeCallbackClient, FakeDecisionModel, FakeLLMProvider, FakeVectorStore

# ---------------------------------------------------------------------------
# __init__.py, config.py, contracts/models.py
# ---------------------------------------------------------------------------


def test_init_config_and_contracts(monkeypatch, tmp_path):
    import config as cfg_mod

    import mindmap_llm

    pkg_root_str = str(Path(mindmap_llm.__file__).resolve().parent)
    orig_path = list(sys.path)
    try:
        sys.path = [p for p in sys.path if p != pkg_root_str]
        importlib.reload(mindmap_llm)
        assert pkg_root_str in sys.path
    finally:
        sys.path = orig_path

    # config.py line 27 & line 51
    monkeypatch.setenv("RESEARCH_ENGINE", "invalid_engine")
    assert _get_research_engine() == "subgraph"

    with patch.object(Path, "exists", return_value=True), patch("dotenv.load_dotenv"):
        importlib.reload(cfg_mod)

    # contracts/models.py
    nid = uuid4()
    n = NodeDraft(id=nid, label="Node A", node_type="concept", sources=[])
    e = EdgeDraft(id=uuid4(), source_node_id=nid, target_node_id=nid, label="self")
    bc = BranchContext(branch_nodes=[n], branch_edges=[e], ancestor_labels=["Root"])
    from contracts.models import JobType

    greq = GenerationRequest(
        job_id=uuid4(),
        map_id=uuid4(),
        job_type=JobType.REGENERATE_NODE,
        branch_context=bc,
        callback_base_url="http://localhost:8000",
        callback_token="tok",
    )
    assert greq.effective_branch_nodes == [n]
    assert greq.effective_branch_edges == [e]
    assert greq.effective_ancestor_labels == ["Root"]

    creq1 = ChatTurnRequest(
        map_id=uuid4(),
        message="hi",
        selected_node=n,
        rolling_summary="roll sum",
    )
    assert creq1.effective_selected_node == n
    assert creq1.summary == "roll sum"

    creq2 = ChatTurnRequest(
        map_id=uuid4(),
        message="hi",
        target_node_id=nid,
        map_snapshot=MapSnapshot(map_id=uuid4(), nodes=[n], edges=[]),
    )
    assert creq2.effective_selected_node == n


# ---------------------------------------------------------------------------
# callback/client.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_callback_client_chat_replay_and_null(monkeypatch):
    jid = uuid4()
    mid = uuid4()
    fake_redis = MagicMock()
    fake_redis.enqueue_job = AsyncMock()

    cb = JobCallbackClient(job_id=jid, base_url="http://localhost:8000", token="tok", redis=fake_redis)
    cb._client = MagicMock()
    cb._client.aclose = AsyncMock()
    cb._client.get = AsyncMock(
        side_effect=[
            httpx.Response(200, json={"already_terminal": False, "owner_id": "u1"}),
            httpx.ConnectError("down"),
        ]
    )
    assert (await cb.check_status())["owner_id"] == "u1"
    assert await cb.check_status() == {}

    cb._client.post = AsyncMock(
        return_value=httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", "http://localhost:8000"))
    )
    res_cc = await cb.complete_chat(map_id=mid, assistant_message="done", cited_node_ids=[uuid4()], source_refs=["r1"])
    assert res_cc == {"ok": True}
    fake_redis.enqueue_job.assert_awaited()

    cb2 = JobCallbackClient(job_id=jid, base_url="http://localhost:8000", token="tok")
    cb2._client = MagicMock()
    cb2._client.aclose = AsyncMock()
    cb2._client.post = AsyncMock(
        return_value=httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", "http://localhost:8000"))
    )
    res_fc = await cb2.fail_chat(map_id=mid, error="boom")
    assert res_fc == {"ok": True}

    # replay_terminal_callback: 200 -> _post_result, 4xx -> re-raise, 5xx -> Retry
    mock_replay_client = MagicMock()
    mock_replay_client.check_status = AsyncMock(return_value={"already_terminal": False})
    mock_replay_client._post_result = AsyncMock(return_value={"ok": True})
    mock_replay_client.aclose = AsyncMock()
    with patch("callback.client.JobCallbackClient", return_value=mock_replay_client):
        await replay_terminal_callback({"job_try": 1}, str(jid), "http://x", "t", "/p", "{}", "completed")
        mock_replay_client._post_result.assert_awaited_once()

    err_400 = httpx.HTTPStatusError("400", request=httpx.Request("POST", "http://x"), response=httpx.Response(400))
    mock_replay_client._post_result = AsyncMock(side_effect=err_400)
    with patch("callback.client.JobCallbackClient", return_value=mock_replay_client):
        with pytest.raises(httpx.HTTPStatusError):
            await replay_terminal_callback({"job_try": 1}, str(jid), "http://x", "t", "/p", "{}", "completed")

    err_503 = httpx.HTTPStatusError("503", request=httpx.Request("POST", "http://x"), response=httpx.Response(503))
    mock_replay_client._post_result = AsyncMock(side_effect=err_503)
    with patch("callback.client.JobCallbackClient", return_value=mock_replay_client):
        with pytest.raises(Retry):
            await replay_terminal_callback({"job_try": 1}, str(jid), "http://x", "t", "/p", "{}", "completed")

    # NullCallbackClient
    null_cb = NullCallbackClient()
    assert await null_cb.check_status() == {}
    await null_cb.complete_chat(map_id=mid, assistant_message="hello world")
    await null_cb.fail_chat(map_id=mid, error="err")

    await cb.aclose()
    await cb2.aclose()


# ---------------------------------------------------------------------------
# dynamic_config/* & tracing.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dynamic_config_and_tracing(monkeypatch):
    # schema.py
    with pytest.raises(ValueError, match="Model identifier must not be empty"):
        LLMProviderConfig(provider="mock", model="   ")

    flat = DynamicPipelineConfig.model_validate({"provider": "mock", "model": "mock-model", "temperature": 0.4})
    assert flat.llm.provider == "mock"

    # prompt_manager.py
    pm = PromptTemplateManager(default_version="v1.0", initial_templates={"custom_k": "Hello $who"})
    assert "v1.0" in pm.get_registered_versions()
    pm.register_version("v2.0", {"custom_k": "Hi $who"})
    assert pm.set_active_version("v2.0") is True
    assert pm.set_active_version("nonexistent") is False
    pm.load_config(None)  # type: ignore[arg-type]
    assert pm.get_template("missing_template") == ""

    with patch(
        "dynamic_config.prompt_manager.Template",
        side_effect=[ValueError("bad"), MagicMock(safe_substitute=lambda **kw: "fallback")],
    ):
        assert pm.render_template("custom_k", who="world") == "fallback"

    # manager.py
    from config import get_settings

    settings = get_settings()
    custom_http = MagicMock()
    custom_http.get = AsyncMock(
        return_value=httpx.Response(200, json=["not-a-dict"], request=httpx.Request("GET", "http://x"))
    )
    mgr = DynamicConfigManager(settings=settings, http_client=custom_http)
    assert mgr.current_config is not None

    with pytest.raises(ValueError, match="Expected JSON object"):
        await mgr.fetch_remote_config()

    # _rebuild_provider failure preserves/falls back to default
    with patch(
        "dynamic_config.manager.get_llm_provider", side_effect=[RuntimeError("bad prov"), MagicMock(name="fallback")]
    ):
        mgr._current_provider = None
        prov = mgr.get_llm_provider()
        assert prov is not None

    # fetch_remote_config without custom_client (httpx.AsyncClient path: valid dict + non-dict)
    mgr_no_client = DynamicConfigManager(settings=settings)

    class _FakeAsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            if "ok" in headers.get("X-Test", ""):
                return httpx.Response(200, json={"version": "2.0"}, request=httpx.Request("GET", url))
            return httpx.Response(200, json=["not-dict"], request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    with pytest.raises(ValueError, match="Expected JSON object"):
        await mgr_no_client.fetch_remote_config()

    # Valid dict return path (line 159)
    class _FakeAsyncClientOk:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            return httpx.Response(200, json={"version": "2.0"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClientOk)
    assert (await mgr_no_client.fetch_remote_config()) == {"version": "2.0"}

    # _refresh_loop runs refresh once then exits on sleep / cancellation / crash
    mgr._running = True
    mgr.refresh = AsyncMock(side_effect=lambda: setattr(mgr, "_running", False) or True)
    with patch("dynamic_config.manager.asyncio.sleep", AsyncMock()):
        await mgr._refresh_loop()
    mgr.refresh.assert_awaited_once()

    mgr._running = True
    with patch("dynamic_config.manager.asyncio.sleep", AsyncMock(side_effect=asyncio.CancelledError())):
        await mgr._refresh_loop()

    mgr._running = True
    with patch("dynamic_config.manager.asyncio.sleep", AsyncMock(side_effect=RuntimeError("loop crash"))):
        await mgr._refresh_loop()

    # tracing.py
    import tracing

    orig_cfg = tracing._configured
    try:
        tracing._configured = True
        tracing.configure_langsmith(settings.langsmith)  # early return line 39

        tracing._configured = False
        ls_cfg = SimpleNamespace(
            tracing_enabled=True,
            api_key="ls-key",
            endpoint="https://api.smith.langchain.com",
            project="proj",
            environment="test",
            agent_id="",
        )
        with patch.dict(os.environ), monkeypatch.context() as m:
            m.setitem(sys.modules, "langsmith.utils", None)
            tracing.configure_langsmith(ls_cfg)  # type: ignore[arg-type]

        tracing._configured = False
        with patch.dict(os.environ, {}, clear=False):
            with patch.object(tracing, "os") as mock_os:
                mock_os.environ = {}
                mock_os.environ = MagicMock()
                mock_os.environ.__setitem__.side_effect = RuntimeError("env err")
                tracing.configure_langsmith(ls_cfg)  # type: ignore[arg-type]
    finally:
        tracing._configured = orig_cfg

    # trace_span with LANGSMITH_TRACING=true (both success and traceable error fallback)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    fake_ls = ModuleType("langsmith")
    fake_ls.traceable = lambda **kw: lambda fn: fn
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "langsmith", fake_ls)
        fn = tracing.trace_span("my_span")(lambda x: x + 1)
        assert fn(1) == 2

    fake_ls_bad = ModuleType("langsmith")
    fake_ls_bad.traceable = MagicMock(side_effect=RuntimeError("traceable err"))
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "langsmith", fake_ls_bad)
        fn2 = tracing.trace_span("my_span")(lambda x: x + 2)
        assert fn2(1) == 3

    # annotate_current_span with mock run tree
    fake_run = SimpleNamespace(name="old", tags=None, extra={})
    fake_rh = ModuleType("langsmith.run_helpers")
    fake_rh.get_current_run_tree = lambda: fake_run
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "langsmith.run_helpers", fake_rh)
        tracing.annotate_current_span(name="new_name", tags=["t1"], metadata={"k": "v"})
    assert fake_run.name == "new_name"
    assert fake_run.tags == ["t1"]
    assert fake_run.extra["metadata"]["k"] == "v"

    fake_rh.get_current_run_tree = MagicMock(side_effect=RuntimeError("span err"))
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "langsmith.run_helpers", fake_rh)
        tracing.annotate_current_span(name="x")


# ---------------------------------------------------------------------------
# chat/* & memory/*
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_and_memory_coverage(monkeypatch):
    from config import get_settings
    from orchestration.deps import GenerationDeps

    settings = get_settings()
    nid = uuid4()
    node = NodeDraft(id=nid, label="Storage", node_type="concept", sources=[])
    snap = MapSnapshot(map_id=uuid4(), nodes=[node], edges=[])

    # chat/agent.py: unexpected exception caught on lines 101-103
    deps = GenerationDeps(
        settings=settings,
        llm=FakeLLMProvider(),
        decision_model=FakeDecisionModel(),
        embedding_provider=MagicMock(),
        vector_store=FakeVectorStore(),
        callback=FakeCallbackClient(),
        tools={},
    )
    req = ChatTurnRequest(map_id=uuid4(), message="What is storage?", map_snapshot=snap)
    with patch("chat.agent._execute_chat_turn_internal", AsyncMock(side_effect=RuntimeError("unexpected"))):
        resp = await run_chat_turn(deps, req)
    assert resp.needs_clarification is True

    # chat/context.py: duplicate trailing user message popped (line 63)
    ctx_mem = assemble_chat_context(
        current_message="hello",
        history=[ChatMessage(role="user", content="hello")],
        summary=None,
        budget=TokenBudget(max_context_tokens=4000),
        system_prompt="sys",
    )
    assert ctx_mem.recent_messages == []

    # chat/intents.py
    import chat.intents as intents_mod
    from chat.intents import _matches_node_regeneration

    assert _matches_node_regeneration("Expand on your explanation of Storage", snap) is False
    assert (
        await classify_intent(FakeDecisionModel(), "Expand on your explanation of Storage", snap) == ChatIntent.QUESTION
    )
    assert (
        await classify_intent(FakeDecisionModel(), "I want you to recreate the whole map", snap)
        == ChatIntent.REGEN_WHOLE
    )

    # Unknown label -> QUESTION, SafeDecisionModel bypass, and exception -> QUESTION
    class _UnknownLabelDM(FakeDecisionModel):
        async def classify(self, *, state: str, question: str, labels: list[str]) -> ClassifyResult:
            return ClassifyResult(label="unknown_label_xyz", confidence=1.0)

    assert await classify_intent(_UnknownLabelDM(), "Tell me about photosynthesis", snap) == ChatIntent.QUESTION

    llm_unk = FakeLLMProvider(["question"])
    safe_dm = SafeDecisionModel(primary=None, llm_fallback=llm_unk)
    monkeypatch.setattr(intents_mod, "_USE_JEV_CLASSIFY", False)
    assert await classify_intent(safe_dm, "Tell me about photosynthesis", snap) == ChatIntent.QUESTION

    bad_dm = MagicMock()
    bad_dm.classify = AsyncMock(side_effect=RuntimeError("boom"))
    assert await classify_intent(bad_dm, "Tell me about photosynthesis", snap) == ChatIntent.QUESTION

    # chat/prompts.py
    qa_p = build_chat_qa_user_prompt("q", [], [], selected_node=node)
    assert "Currently Selected Canvas Node" in qa_p
    st_p = build_small_talk_user_prompt("hi", [ChatMessage(role="user", content="prev")])
    assert "User: hi" in st_p
    pr_p = build_proposal_user_prompt("expand", [], selected_node=node)
    assert "Active Selected Node" in pr_p

    # chat/proposals.py: long_term_memories, llm failure, invalid update_nodes ID, research_refs grounding
    llm_fail = MagicMock()
    llm_fail.generate = AsyncMock(side_effect=RuntimeError("llm down"))
    deps_fail_llm = GenerationDeps(
        settings=settings,
        llm=llm_fail,
        decision_model=FakeDecisionModel(),
        embedding_provider=MagicMock(),
        vector_store=FakeVectorStore(),
        callback=FakeCallbackClient(),
        tools={},
    )
    req_mem = ChatTurnRequest(
        map_id=uuid4(),
        message="Add a child node",
        map_snapshot=snap,
        memory_context={"long_term_memories": ["User prefers concise nodes"]},
    )
    with patch("chat.proposals.should_conduct_research", AsyncMock(return_value=False)):
        res_fail = await build_action_proposal(deps=deps_fail_llm, request=req_mem, intent=ChatIntent.EDIT_PROPOSAL)
    assert res_fail.needs_clarification is True

    # invalid update_nodes ID
    bad_upd_json = json.dumps(
        {
            "action_type": "edit_proposal",
            "target_node_ids": [],
            "parameters": {"update_nodes": [{"id": str(uuid4()), "label": "X"}]},
            "explanation": "upd",
        }
    )
    deps_upd = GenerationDeps(
        settings=settings,
        llm=FakeLLMProvider([bad_upd_json]),
        decision_model=FakeDecisionModel(),
        embedding_provider=MagicMock(),
        vector_store=FakeVectorStore(),
        callback=FakeCallbackClient(),
        tools={},
    )
    with patch("chat.proposals.should_conduct_research", AsyncMock(return_value=False)):
        res_bad_upd = await build_action_proposal(deps=deps_upd, request=req_mem, intent=ChatIntent.EDIT_PROPOSAL)
    assert "does not exist on the map" in (res_bad_upd.clarification_question or "")

    # research_refs grounding for create_nodes & update_nodes
    good_ground_json = json.dumps(
        {
            "action_type": "edit_proposal",
            "target_node_ids": [str(nid)],
            "parameters": {
                "create_nodes": [{"id": "new-1", "label": "Child"}],
                "update_nodes": [{"id": str(nid), "label": "Storage Updated"}],
            },
            "explanation": "updated",
        }
    )
    deps_ground = GenerationDeps(
        settings=settings,
        llm=FakeLLMProvider([good_ground_json]),
        decision_model=FakeDecisionModel(),
        embedding_provider=MagicMock(),
        vector_store=FakeVectorStore(),
        callback=FakeCallbackClient(),
        tools={},
    )
    from research.models import ResearchSource

    fake_src = ResearchSource(content="c", source_title="t", source_url="https://ref.test", tool="web_search")
    with (
        patch("chat.proposals.should_conduct_research", AsyncMock(return_value=True)),
        patch(
            "chat.proposals.invoke_chat_research",
            AsyncMock(return_value=([fake_src], ["https://ref.test"], "")),
        ),
    ):
        res_ground = await build_action_proposal(deps=deps_ground, request=req_mem, intent=ChatIntent.EDIT_PROPOSAL)
    assert res_ground.action_proposal is not None

    # chat/qa.py lines 163-170: render_prompt context-shrinking ValueError when map+question > budget
    from contracts.models import ChunkSource
    from rag.pinecone_store import RetrievedChunkRecord
    from rag.retrieval import RetrievedChunk

    big_rec = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="1", chunk_text="R" * 400, source=ChunkSource.UPLOADED_SEED, source_title="T", source_url=None, score=1.0
        ),
        relevance_score=1.0,
    )
    with (
        patch("chat.qa.get_model_context_window", return_value=200),
        patch("chat.qa.retrieve_context", AsyncMock(return_value=[big_rec])),
        patch("chat.qa.rerank_context", AsyncMock(return_value=[big_rec])),
        patch("chat.qa.should_conduct_research", AsyncMock(return_value=True)),
        patch("chat.qa.invoke_chat_research", AsyncMock(return_value=([fake_src], ["https://ref.test"], "ext " * 200))),
    ):
        req_huge = ChatTurnRequest(
            map_id=uuid4(),
            message="X" * 5000,
            history=[ChatMessage(role="user", content="h" * 500)],
            summary="sum",
            map_snapshot=snap,
        )
        res_qa_err = await answer_question(deps=deps, request=req_huge)
    assert "encountered an error" in (res_qa_err.answer or "")

    # memory/extraction.py: no user_id returns 0
    assert (
        await extract_and_propose_memories_async(
            llm=FakeLLMProvider(),
            memory_client=MagicMock(),
            user_id=None,
            map_id=uuid4(),
            user_inputs=["hello"],
        )
        == 0
    )

    # memory/prompt.py: header >= ceiling, oversized item truncated, available <= 20
    assert inject_memories_into_system_prompt("sys", ["mem"], provider="mock", model="mock", max_tokens=5) == "sys"
    trunc = inject_memories_into_system_prompt("sys", ["M" * 2000], provider="mock", model="mock", max_tokens=200)
    assert "[truncated]" in trunc
    assert inject_memories_into_system_prompt("sys", ["M" * 500], provider="mock", model="mock", max_tokens=85) == "sys"

    # memory/schemas.py line 45
    assert ProposedMemory.normalize_kind("not-a-dict") == "not-a-dict"

    # memory/scoring.py lines 45, 47, 118, 147
    assert token_jaccard_similarity("", "") == 1.0
    assert token_jaccard_similarity("", "alpha") == 0.0
    long_mem = "word " * 30
    assert calculate_importance_score(long_mem, "fact") == 0.67
    low_prop = ProposedMemory(content="User prefers concise output always", importance_score=0.1, is_durable=True)
    assert deduplicate_and_filter_proposals([low_prop], existing_memories=[], min_importance=0.5) == []
