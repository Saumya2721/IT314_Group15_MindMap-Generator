"""Coverage tests for orchestration/*, rag/*, research/*, and validation/schema.py."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import replace
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from config import get_settings
from contracts.models import ChunkSource, NodeDraft
from orchestration import context_discovery
from orchestration.context_budget import ContextBudgetManager, provider_limits
from orchestration.deps import GenerationDeps
from orchestration.expansion import (
    BranchExpansionResult,
    check_branch_quality,
    expand_branch,
    generate_outline,
    merge_expanded_branches,
)
from orchestration.graph import _validate_branch_router, build_regenerate_node_graph, run_regenerate_node
from orchestration.nodes import (
    _chunk_source_for_tool,
    _deduplicate_against_seed,
    _extract_shingles,
    make_nodes,
    reconstruct_seed_from_namespace,
)
from orchestration.policy import plan_research
from orchestration.prompts import (
    build_generation_system_prompt,
    build_outline_user_prompt,
    build_regenerate_node_system_prompt,
    build_regenerate_node_user_prompt,
    extract_headings_from_text,
    format_seed_content,
    size_targets,
)
from rag.chunking import StructureAwareChunker
from rag.ingestion import ingest_seed_text, ingest_tool_result
from rag.pinecone_store import PineconeVectorStore, RetrievedChunkRecord, VectorChunk
from rag.retrieval import RetrievedChunk
from research.cache import ResearchCache
from research.dedup import canonicalize_url, merge_two_sources
from research.models import ResearchSource
from research.planner import plan_targeted_queries
from research.subgraph import (
    build_research_subgraph,
    execute_tool_query,
    map_tool_to_chunk_source,
    run_research_subgraph,
)
from tools.base import Tool, ToolError, ToolResult
from tools.fake_tools import FakeWikipediaTool
from tools.policy import ResearchTimeBudget
from validation.schema import (
    DraftMindMap,
    ValidationFailure,
    _compute_tree_depth,
    _DraftEdge,
    _DraftNode,
    _validate_edges_reference_existing_nodes,
    _validate_single_root,
    _validate_unique_ids,
    get_mindmap_response_format,
    resolve_branch_to_records,
    resolve_to_records,
    run_quality_checks,
    score_draft,
    validate_branch_draft,
)

from tests.conftest import FakeCallbackClient, FakeDecisionModel, FakeLLMProvider, FakeVectorStore


class _DummyEmbeddingProvider:
    dimension = 3
    model_name = "dummy-emb"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]


def _make_deps(
    *,
    llm=None,
    dm=None,
    vs=None,
    tools=None,
    enable_dynamic: bool = True,
    research_engine: str = "subgraph",
    enable_two_pass: bool = False,
    prompt_manager=None,
):
    settings = get_settings()
    settings = replace(
        settings,
        generation=replace(
            settings.generation,
            enable_dynamic_prompts=enable_dynamic,
            enable_two_pass=enable_two_pass,
        ),
        tools=replace(settings.tools, research_engine=research_engine),
    )
    return GenerationDeps(
        settings=settings,
        llm=llm or FakeLLMProvider(),
        decision_model=dm or FakeDecisionModel(),
        embedding_provider=_DummyEmbeddingProvider(),
        vector_store=vs or FakeVectorStore(),
        callback=FakeCallbackClient(),
        tools=tools if tools is not None else {},
        prompt_manager=prompt_manager,
    )


def _valid_draft_payload(n_nodes: int = 3) -> dict:
    nodes = [{"id": "root", "label": "Root", "description": "Root desc", "node_type": "root", "sources": ["ctx:1"]}]
    edges = []
    for i in range(1, n_nodes):
        nodes.append(
            {
                "id": f"n{i}",
                "label": f"Node {i}",
                "description": f"Desc {i}",
                "node_type": "concept",
                "sources": ["ctx:1"],
            }
        )
        edges.append({"source": "root", "target": f"n{i}", "label": "includes"})
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------------------
# orchestration/__init__.py, policy.py, context_budget.py, context_discovery.py
# ---------------------------------------------------------------------------


def test_orchestration_init_policy_and_budget():
    import orchestration

    assert orchestration.expand_branch is expand_branch
    with pytest.raises(AttributeError):
        _ = orchestration.does_not_exist

    plan = plan_research(seed_text="quantum computing", has_files=False, available_tools={"wikipedia"})
    assert plan.wikipedia is True

    # context_budget: non-groq qwen limit + emergency pruning + ValueError
    lim = provider_limits("custom", "qwen-7b")
    assert lim.output_ceiling == 900

    mgr = ContextBudgetManager("custom", "unknown-8k", max_output_tokens=500, active_history_window=2)
    # Force emergency pruning of active_history and memory, then fail when prompt alone > input_limit
    big_chunk_text = "x" * 100
    rc = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="1",
            chunk_text=big_chunk_text,
            source=ChunkSource.UPLOADED_SEED,
            source_title=None,
            source_url=None,
            score=0.5,
        ),
        relevance_score=0.5,
    )
    ctx = mgr.allocate(
        system_prompt="sys",
        seed="seed",
        rag_chunks=[rc],
        memories=["mem1 " * 1000],
        history=["h1 " * 15000, "h2 " * 15000],
        external_payloads=["ext " * 500],
        render=lambda c: f"{c.seed} {c.memory_text} {' '.join(c.history)} {' '.join(c.external_payloads)}",
    )
    assert "active_history" in ctx.pruned or "memory" in ctx.pruned

    # Trigger emergency memory pruning (lines 131-132): memory <= 10% of limit, seed uses ~99% of limit
    mgr_mem = ContextBudgetManager("custom", "unknown-8k", max_output_tokens=500, active_history_window=2)
    ctx_mem = mgr_mem.allocate(
        system_prompt="sys",
        seed="S" * 24_400,
        rag_chunks=[],
        memories=["M" * 400],
        history=[],
        external_payloads=[],
        render=lambda c: f"{c.seed} {c.memory_text}",
    )
    assert "memory" in ctx_mem.pruned

    with pytest.raises(ValueError, match="Mandatory prompt instructions"):
        mgr.allocate(
            system_prompt="sys",
            seed="s",
            rag_chunks=[],
            render=lambda c: "Z" * 100_000,
        )


def test_context_discovery_probes(monkeypatch):
    context_discovery.reset_model_context_cache()

    # Gemini probe: mock google.genai via sys.modules and via `from google import genai`
    fake_genai = ModuleType("google.genai")
    fake_client = MagicMock()
    fake_client.models.get.return_value = SimpleNamespace(input_token_limit=32_768)
    fake_genai.Client = MagicMock(return_value=fake_client)
    fake_google = ModuleType("google")
    fake_google.genai = fake_genai
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.delitem(sys.modules, "google.genai", raising=False)
    assert context_discovery.probe_gemini_context_window("models/gemini-test", api_key="k") == 32_768

    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    fake_client.models.get.side_effect = RuntimeError("probe fail")
    assert context_discovery.probe_gemini_context_window("models/gemini-test", api_key="k") is None

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert context_discovery.probe_openrouter_context_window("or-model", api_key=None) is None

    # OpenRouter & Groq probes via httpx.Client mock
    class _ClientOR:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, **kwargs):
            return httpx.Response(200, json={"data": [{"id": "or-model", "context_length": 65_536}]})

    monkeypatch.setattr(httpx, "Client", _ClientOR)
    assert context_discovery.probe_openrouter_context_window("or-model", api_key="k") == 65_536
    assert context_discovery.get_model_context_window("or-model", "openrouter", api_key="k") == 65_536

    class _ClientGroq:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, **kwargs):
            return httpx.Response(200, json={"data": [{"id": "groq-m", "context_window": 16_384}]})

    monkeypatch.setattr(httpx, "Client", _ClientGroq)
    assert context_discovery.probe_groq_context_window("groq-m", api_key="k") == 16_384

    class _ClientErr:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            raise RuntimeError("http err")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(httpx, "Client", _ClientErr)
    assert context_discovery.probe_openrouter_context_window("or-model", api_key="k") is None
    assert context_discovery.probe_groq_context_window("groq-m", api_key="k") is None
    context_discovery.reset_model_context_cache()


# ---------------------------------------------------------------------------
# orchestration/prompts.py & orchestration/expansion.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prompts_and_expansion_coverage():
    # prompts.py: broken custom template falls back to default
    from unittest.mock import patch

    broken_pm = SimpleNamespace(get_template=lambda name: "Custom $level")
    targets = size_targets("balanced", seed_tokens=10, mode="document", max_output_tokens=2048)
    with patch("orchestration.prompts.Template", side_effect=ValueError("bad template")):
        sys_p = build_generation_system_prompt(targets, "document", prompt_manager=broken_pm)
    assert "mind map" in sys_p.lower()

    # > 25 headings truncation in format_seed_content
    many_headings = "\n".join(f"# Heading {i}\nBody text {i} " + ("word " * 30) for i in range(30))
    formatted = format_seed_content(many_headings, max_chars=500)
    assert "more sub-sections" in formatted
    assert extract_headings_from_text("   ") == []

    outline_p = build_outline_user_prompt(
        seed_text="Seed",
        detail_level="detailed",
        previous_validation_errors=["bad root"],
    )
    assert "Target detail level" in outline_p
    assert "bad root" in outline_p

    good_pm = SimpleNamespace(get_template=lambda name: "Custom regen system")
    assert build_regenerate_node_system_prompt(good_pm) == "Custom regen system"

    rc = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="1",
            chunk_text="Context text",
            source=ChunkSource.WIKIPEDIA,
            source_title="Test",
            source_url="https://en.wikipedia.org/wiki/Test",
            score=0.9,
            section_path="Intro > History",
        ),
        relevance_score=0.9,
    )
    regen_user_p = build_regenerate_node_user_prompt(
        selected_node_label="Topic",
        selected_node_description="Desc",
        comment="Expand",
        ancestor_labels=["Root"],
        breadcrumb_path="Root > Topic",
        parent_edges=[{"source_node_id": "p1", "label": "l1"}, {"source_node_id": "p2", "label": "l2"}],
        supporting_context=[rc],
    )
    assert "Multi-Parent Incoming Connections" in regen_user_p
    assert "Section: Intro > History" in regen_user_p

    # expansion.py: check_branch_quality unlabeled edges warning
    sel = NodeDraft(id=uuid4(), label="Branch", description="Desc", node_type="concept", sources=[])
    draft = DraftMindMap.model_validate(
        {
            "nodes": [
                {"id": "root", "label": "Branch", "node_type": "concept", "sources": []},
                {"id": "n1", "label": "Child 1", "node_type": "concept", "sources": []},
                {"id": "n2", "label": "Child 2", "node_type": "concept", "sources": []},
            ],
            "edges": [
                {"source": "root", "target": "n1", "label": ""},
                {"source": "root", "target": "n2", "label": ""},
            ],
        }
    )
    q_rep = check_branch_quality(draft, selected_node=sel, supporting_context=[])
    assert any("missing relationship labels" in w for w in q_rep.warnings)

    # expand_branch with supports_structured_output=True
    class _StructuredFakeLLM(FakeLLMProvider):
        @property
        def supports_structured_output(self) -> bool:
            return True

    llm = _StructuredFakeLLM(
        [
            json.dumps(
                {
                    "nodes": [n.model_dump() for n in draft.nodes],
                    "edges": [
                        {"source": "root", "target": "n1", "label": "a"},
                        {"source": "root", "target": "n2", "label": "b"},
                    ],
                }
            )
        ]
    )
    deps = _make_deps(llm=llm)
    exp_res = await expand_branch(deps, namespace="ns", selected_node=sel, existing_chunks=[])
    assert exp_res.status == "completed"

    # validate_outline_draft root error (bypass validate_draft by mocking or passing valid DraftMindMap?
    # Note validate_outline_draft calls validate_draft which requires 1 root; so test generate_outline retries & failure)
    bad_outline = json.dumps({"nodes": [{"id": "root", "label": "R", "node_type": "root"}], "edges": []})
    llm2 = _StructuredFakeLLM(["not json", bad_outline])
    deps2 = _make_deps(llm=llm2)
    with pytest.raises(ValidationFailure, match="Failed to generate valid outline"):
        await generate_outline(deps2, seed_text="Seed", section_headings=["H1", "H2"], max_retries=1)

    # merge_expanded_branches: draft is None, ctx:n remapping, and empty branch_roots (cyclic draft)
    o_root = _DraftNode(id="root", label="Root", node_type="root", sources=["seed"])
    c_draft = DraftMindMap.model_construct(
        nodes=[
            _DraftNode(id="x", label="B1", node_type="concept", sources=["ctx:1", "seed"]),
            _DraftNode(id="y", label="Leaf", node_type="concept", sources=["ctx:1"]),
        ],
        edges=[_DraftEdge(source="x", target="y", label="to")],
    )
    cyclic_draft = DraftMindMap.model_construct(
        nodes=[_DraftNode(id="a", label="A"), _DraftNode(id="b", label="B")],
        edges=[_DraftEdge(source="a", target="b"), _DraftEdge(source="b", target="a")],
    )
    merged, _, _, merged_chunks, _ = merge_expanded_branches(
        outline_root=o_root,
        branch_results=[
            BranchExpansionResult(selected_node=sel, draft=None, status="completed"),
            BranchExpansionResult(selected_node=sel, draft=c_draft, retrieved_chunks=[rc], status="completed"),
            BranchExpansionResult(selected_node=sel, draft=cyclic_draft, retrieved_chunks=[rc], status="completed"),
        ],
    )
    assert len(merged_chunks) == 2
    assert any("ctx:1" in n.sources for n in merged.nodes)


# ---------------------------------------------------------------------------
# orchestration/graph.py & orchestration/nodes.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_graph_and_nodes_coverage():
    # _validate_branch_router & build_regenerate_node_graph & run_regenerate_node ValueError
    assert _validate_branch_router({"validation_errors": []}) == "finalize_success"
    assert (
        _validate_branch_router({"validation_errors": ["e"], "retry_count": 0, "_max_retries": 2}) == "generate_branch"
    )
    assert (
        _validate_branch_router({"validation_errors": ["e"], "retry_count": 3, "_max_retries": 2}) == "finalize_failure"
    )

    sel = NodeDraft(id=uuid4(), label="Branch", description="Desc", node_type="concept", sources=[])
    branch_draft = json.dumps(
        {
            "nodes": [
                {"id": "root", "label": "Branch", "node_type": "concept", "sources": []},
                {"id": "n1", "label": "Child", "node_type": "concept", "sources": []},
            ],
            "edges": [{"source": "root", "target": "n1", "label": "has"}],
        }
    )
    deps_regen = _make_deps(llm=FakeLLMProvider([branch_draft]))
    regen_graph = build_regenerate_node_graph(deps_regen)
    final_regen = await regen_graph.ainvoke(
        {
            "job_id": uuid4(),
            "namespace": "ns",
            "seed_text": "Seed",
            "selected_node": sel,
            "ancestor_labels": ["Root"],
            "branch_nodes": [],
            "_max_retries": 1,
            "retry_count": 0,
        }
    )
    assert final_regen["status"] == "completed"

    with pytest.raises(ValueError, match="selected_node"):
        await run_regenerate_node(deps_regen, initial_state={"namespace": "ns"}, max_retries=1)  # type: ignore[arg-type]

    # nodes.py helpers
    assert _chunk_source_for_tool("arxiv_search") == ChunkSource.ARXIV
    assert _chunk_source_for_tool("wikipedia") == ChunkSource.WIKIPEDIA
    assert _extract_shingles(["only"], 3) == ["only"]
    no_word_chunk = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="1", chunk_text="!!! ???", source=ChunkSource.WEB_SEARCH, source_title=None, source_url=None, score=0.5
        ),
        relevance_score=0.5,
    )
    assert _deduplicate_against_seed([no_word_chunk], seed_text="quantum physics") == [no_word_chunk]

    # Legacy mode (enable_dynamic=False) with scholar, arxiv_search, wikipedia, ToolError & Exception
    class _FailingTool(Tool):
        @property
        def spec(self):
            raise NotImplementedError

        async def invoke(self, **kwargs):
            raise ToolError("tool err")

    class _CrashTool(Tool):
        @property
        def spec(self):
            raise NotImplementedError

        async def invoke(self, **kwargs):
            raise RuntimeError("boom")

    custom_pm = SimpleNamespace(get_template=lambda name: "Custom Gen System")
    deps_legacy = _make_deps(
        llm=FakeLLMProvider([json.dumps(_valid_draft_payload(3))]),
        tools={
            "web_search": _FailingTool(),
            "arxiv_search": _CrashTool(),
            "wikipedia": FakeWikipediaTool(),
            "scholar": _FailingTool(),
        },
        enable_dynamic=False,
        research_engine="inline",
        prompt_manager=custom_pm,
    )
    nodes_legacy = make_nodes(deps_legacy)
    cr_out = await nodes_legacy["classify_routing"]({"seed_text": "Quantum computing", "purpose": "research"})
    assert cr_out["routing_decision"]["scholar"] is True

    ret_out = await nodes_legacy["retrieve"](
        {
            "job_id": uuid4(),
            "namespace": "ns",
            "seed_text": "Quantum computing",
            "routing_decision": {"web_search": True, "arxiv_search": True, "wikipedia": True},
            "purpose": "research",
        }
    )
    assert len(ret_out["wikipedia_sections"]) > 0
    assert any("Live web search was active" in w for w in ret_out["quality_warnings"])

    gen_legacy = await nodes_legacy["generate"](
        {
            "namespace": "ns",
            "seed_text": "Quantum computing",
            "retrieved_chunks": [],
            "long_term_memories": ["prefers concise"],
            "conversation_history": ["user: hello"],
            "external_search_payloads": ["external fact"],
        }
    )
    assert gen_legacy["draft_payload"] is not None

    # Dynamic mode + inline research engine + medium seed (300..3000 chars) + plan.* is None branches
    deps_dyn = _make_deps(
        llm=FakeLLMProvider(['["q1", "q2"]', json.dumps(_valid_draft_payload(3))]),
        tools={
            "web_search": FakeWikipediaTool(),
            "arxiv_search": FakeWikipediaTool(),
            "wikipedia": FakeWikipediaTool(),
        },
        enable_dynamic=True,
        research_engine="inline",
    )
    nodes_dyn = make_nodes(deps_dyn)
    cr_dyn = await nodes_dyn["classify_routing"](
        {"seed_text": "Document text", "seed_has_files": True, "purpose": None}
    )
    assert cr_dyn["mode"] == "document"

    # Topic seed -> plan.wikipedia is True (nodes.py line 253)
    cr_topic = await nodes_dyn["classify_routing"](
        {"seed_text": "Quantum computing", "seed_has_files": False, "purpose": "study"}
    )
    assert cr_topic["routing_decision"]["wikipedia"] is True

    med_seed = "A" * 500
    ret_dyn = await nodes_dyn["retrieve"](
        {
            "job_id": uuid4(),
            "namespace": "ns",
            "seed_text": med_seed,
            "routing_decision": {"web_search": False, "arxiv_search": False, "wikipedia": True},
        }
    )
    assert len(ret_dyn["wikipedia_sections"]) > 0

    # Two-pass failure branches in generate_node (ValidationFailure and generic Exception)
    deps_2p = _make_deps(llm=FakeLLMProvider(["bad json"] * 5), enable_two_pass=True)
    nodes_2p = make_nodes(deps_2p)
    res_vf = await nodes_2p["generate"]({"namespace": "ns", "seed_text": "Topic", "two_pass_enabled": True})
    assert res_vf["draft_payload"] is None and res_vf["validation_errors"]

    from unittest.mock import patch

    with patch("orchestration.nodes.execute_two_pass_generation", side_effect=RuntimeError("2p crash")):
        res_ex = await nodes_2p["generate"]({"namespace": "ns", "seed_text": "Topic", "two_pass_enabled": True})
        assert res_ex["validation_errors"] == ["2p crash"]

    # Subgraph path in retrieve_node returning wikipedia sections & warnings (lines 314, 318-319)
    wiki_src = ResearchSource(
        content="Wiki article body",
        source_title="Wiki",
        source_url="https://en.wikipedia.org/wiki/Wiki",
        tool="wikipedia",
        metadata={"sections": ["History", "Overview"]},
    )
    deps_sub_node = _make_deps(tools={"wikipedia": FakeWikipediaTool()}, research_engine="subgraph")
    nodes_sub = make_nodes(deps_sub_node)
    with patch(
        "orchestration.nodes.run_research_subgraph",
        AsyncMock(return_value=([wiki_src], ["sub warning"], False, [])),
    ):
        ret_sub = await nodes_sub["retrieve"](
            {
                "job_id": uuid4(),
                "namespace": "ns",
                "seed_text": "Topic",
                "routing_decision": {"wikipedia": True},
            }
        )
        assert ret_sub["wikipedia_sections"] == ["History", "Overview"]
        assert "sub warning" in ret_sub["quality_warnings"]

    # validate_node ValidationFailure without best_valid_draft (line 715)
    val_fail_no_best = await nodes_dyn["validate"](
        {
            "draft_payload": {"bad": "shape"},
            "best_valid_draft": None,
            "retry_count": 0,
            "_max_retries": 2,
            "retrieved_chunks": [],
        }
    )
    assert val_fail_no_best["retry_count"] == 1

    # generate_branch_node failure branch (line 845)
    with patch(
        "orchestration.nodes.expand_branch",
        AsyncMock(return_value=BranchExpansionResult(selected_node=sel, status="failed", errors=["bad branch"])),
    ):
        gb_fail = await nodes_dyn["generate_branch"]({"selected_node": sel, "namespace": "ns"})
        assert gb_fail["draft_payload"] is None and gb_fail["validation_errors"] == ["bad branch"]

    # validate_node fallback to best_valid_draft when retry_count >= max_retries
    best = DraftMindMap.model_validate(_valid_draft_payload(3))
    val_out = await nodes_dyn["validate"](
        {
            "draft_payload": {"bad": "shape"},
            "best_valid_draft": best,
            "retry_count": 2,
            "_max_retries": 2,
            "retrieved_chunks": [],
            "quality_warnings": ["w1"],
        }
    )
    assert val_out["validation_errors"] == []
    assert len(val_out["nodes"]) == 3

    # validate_branch_node manual fallback paths (when branch_result is absent)
    with pytest.raises(ValueError, match="selected_node"):
        await nodes_dyn["retrieve_branch"]({})
    with pytest.raises(ValueError, match="selected_node"):
        await nodes_dyn["generate_branch"]({})
    with pytest.raises(ValueError, match="selected_node"):
        await nodes_dyn["validate_branch"]({"draft_payload": {}})

    vb_none = await nodes_dyn["validate_branch"]({"draft_payload": None, "retry_count": 0})
    assert vb_none["retry_count"] == 1

    vb_bad = await nodes_dyn["validate_branch"](
        {"draft_payload": {"nodes": [], "edges": []}, "selected_node": sel, "retry_count": 0}
    )
    assert vb_bad["retry_count"] == 1

    vb_ok = await nodes_dyn["validate_branch"](
        {
            "draft_payload": {
                "nodes": [
                    {"id": "root", "label": "Branch", "node_type": "concept", "sources": []},
                    {"id": "n1", "label": "Sub", "node_type": "concept", "sources": []},
                ],
                "edges": [{"source": "root", "target": "n1", "label": "has"}],
            },
            "selected_node": sel,
        }
    )
    assert vb_ok["validation_errors"] == []

    # reconstruct_seed_from_namespace edge cases
    class _RichVectorStore(FakeVectorStore):
        async def fetch_all_for_source(self, *, namespace, source, dimension, limit=1000):
            return [
                RetrievedChunkRecord(
                    id="0",
                    chunk_text="",
                    source=ChunkSource.UPLOADED_SEED,
                    source_title=None,
                    source_url=None,
                    score=1.0,
                    section_path="Root",
                    chunk_index=0,
                ),
                RetrievedChunkRecord(
                    id="1",
                    chunk_text="First chunk",
                    source=ChunkSource.UPLOADED_SEED,
                    source_title=None,
                    source_url=None,
                    score=1.0,
                    section_path="Root",
                    chunk_index=1,
                ),
                RetrievedChunkRecord(
                    id="2",
                    chunk_text="disjoint second",
                    source=ChunkSource.UPLOADED_SEED,
                    source_title=None,
                    source_url=None,
                    score=1.0,
                    section_path="Root",
                    chunk_index=2,
                ),
                RetrievedChunkRecord(
                    id="3",
                    chunk_text="# Next Heading",
                    source=ChunkSource.UPLOADED_SEED,
                    source_title=None,
                    source_url=None,
                    score=1.0,
                    section_path="Next",
                    chunk_index=3,
                ),
            ]

    deps_rec = _make_deps(vs=_RichVectorStore())
    reconstructed = await reconstruct_seed_from_namespace(deps_rec, namespace="rec-ns")
    assert reconstructed == "First chunk disjoint second\n\n# Next Heading"


# ---------------------------------------------------------------------------
# rag/chunking.py, rag/ingestion.py, rag/pinecone_store.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rag_chunking_ingestion_and_pinecone(monkeypatch):
    # chunking.py: _push_breadcrumb, root_title, code fence, trailing breadcrumb, line break split, overlap=0
    chunker = StructureAwareChunker(chunk_size=60, overlap=0, root_title="Doc")
    chunker._push_breadcrumb(2, "Sub")
    chunker._push_breadcrumb(2, "Sub2")
    assert chunker.get_breadcrumb_stack() == ["Doc", "Sub2"]

    text = "# Section 1\n```python\n# not a heading\nx = 1\n```\nLine one of body\nLine two of body\nLine three of body\n# TrailingEmpty"
    chunks = chunker.chunk(text, root_title="DocRoot")
    assert any("not a heading" in str(c) for c in chunks)
    assert any(str(c) == "TrailingEmpty" for c in chunks)
    assert chunker._split_into_boundary_chunks("   ", None, [], None, 50, 0) == []

    # ingestion.py empty inputs
    vs = FakeVectorStore()
    emb = _DummyEmbeddingProvider()
    assert (
        await ingest_seed_text(
            vector_store=vs, namespace="n", generation_job_id=uuid4(), seed_text="   ", embedding_provider=emb
        )
        == 0
    )
    assert (
        await ingest_tool_result(
            vector_store=vs,
            namespace="n",
            generation_job_id=uuid4(),
            text="   ",
            source=ChunkSource.WEB_SEARCH,
            source_title="t",
            source_url="https://x.test",
            embedding_provider=emb,
        )
        == 0
    )

    # pinecone_store.py with mocked pinecone & pinecone_text
    fake_index = MagicMock()
    fake_index.query.return_value = {
        "matches": [
            {
                "id": "c1",
                "score": 0.95,
                "metadata": {
                    "chunk_text": "hello",
                    "source": "uploaded_seed",
                    "source_title": "T",
                    "source_url": "",
                    "page_number": 2,
                },
            }
        ]
    }
    fake_pc_instance = MagicMock()
    fake_pc_instance.Index.return_value = fake_index

    fake_pinecone_mod = ModuleType("pinecone")
    fake_pinecone_mod.Pinecone = MagicMock(return_value=fake_pc_instance)
    monkeypatch.setitem(sys.modules, "pinecone", fake_pinecone_mod)

    class _FakeBM25:
        @classmethod
        def default(cls):
            return cls()

        def encode_documents(self, texts):
            return [{"indices": [1], "values": [0.5]} for _ in texts]

        def encode_queries(self, texts):
            return [{"indices": [1], "values": [0.5]} for _ in texts]

    fake_pt = ModuleType("pinecone_text")
    fake_pts = ModuleType("pinecone_text.sparse")
    fake_pts.BM25Encoder = _FakeBM25
    monkeypatch.setitem(sys.modules, "pinecone_text", fake_pt)
    monkeypatch.setitem(sys.modules, "pinecone_text.sparse", fake_pts)

    store = PineconeVectorStore(api_key="pk", index_name="idx")
    assert await store.upsert_chunks(namespace="ns", chunks=[]) == 0
    vc = VectorChunk(
        chunk_text="chunk body",
        embedding=[0.2, 0.8],
        embedding_model="m",
        source=ChunkSource.UPLOADED_SEED,
        generation_job_id=uuid4(),
        page_number=2,
        section_path="Sec",
    )
    assert await store.upsert_chunks(namespace="ns", chunks=[vc]) == 1
    q_res = await store.query(
        namespace="ns",
        query_text="hello",
        query_embedding=[0.2, 0.8],
        top_k=5,
        source_filter=ChunkSource.UPLOADED_SEED,
    )
    assert len(q_res) == 1
    f_res = await store.fetch_all_for_source(namespace="ns", source=ChunkSource.UPLOADED_SEED, dimension=2)
    assert len(f_res) == 1

    await store.delete_namespace("ns")
    fake_index.delete.side_effect = SimpleNamespace  # non-404 -> raises
    exc_404 = RuntimeError("not found")
    exc_404.status = 404  # type: ignore[attr-defined]
    fake_index.delete.side_effect = exc_404
    await store.delete_namespace("ns")  # 404 ignored

    exc_500 = RuntimeError("boom")
    exc_500.status = 500  # type: ignore[attr-defined]
    fake_index.delete.side_effect = exc_500
    with pytest.raises(RuntimeError, match="boom"):
        await store.delete_namespace("ns")

    # BM25 encoder failure fallbacks
    store._bm25.encode_documents = MagicMock(side_effect=RuntimeError("enc fail"))
    store._bm25.encode_queries = MagicMock(side_effect=RuntimeError("q fail"))
    assert store._sparse_vector("a") is None
    assert store._sparse_query_vector("a") is None

    fake_pts.BM25Encoder = SimpleNamespace(default=MagicMock(side_effect=RuntimeError("init fail")))
    store2 = PineconeVectorStore(api_key="pk", index_name="idx")
    assert store2._bm25 is None
    assert store2._sparse_vector("a") is None
    assert store2._sparse_query_vector("a") is None

    # pinecone_text missing -> ImportError branch (lines 119-120)
    monkeypatch.setitem(sys.modules, "pinecone_text", None)
    monkeypatch.setitem(sys.modules, "pinecone_text.sparse", None)
    store3 = PineconeVectorStore(api_key="pk", index_name="idx")
    assert store3._bm25 is None


# ---------------------------------------------------------------------------
# research/*
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_research_cache_dedup_models_planner_subgraph():
    # cache.py
    cache = ResearchCache(ttl_s=60)
    fake_redis = MagicMock()
    del fake_redis.setex  # force .set(..., ex=ttl) branch
    fake_redis.set = AsyncMock()
    fake_redis.get = AsyncMock(return_value=None)
    cache.set_redis(fake_redis)

    src = ResearchSource(content="c", source_title="t", source_url="https://example.com", tool="web_search")
    assert await cache.set("web_search", "q", []) is False
    assert await cache.set("web_page_reader", "q", [src]) is False
    # Unserializable metadata triggers json.dumps TypeError
    bad_src = ResearchSource(
        content="c", source_title="t", source_url="https://x.test", tool="web_search", metadata={"bad": {1, 2}}
    )
    assert await cache.set("web_search", "q", [bad_src]) is False
    assert await cache.set("web_search", "q", [src]) is True
    fake_redis.set.assert_awaited()

    # In-memory fallback: corrupt JSON and expired entry
    cache.set_redis(None)
    from research.cache import make_cache_key

    k1 = make_cache_key("web_search", "corrupt")
    k2 = make_cache_key("web_search", "expired")
    cache._local_cache[k1] = (time.monotonic() + 100, "{bad-json")
    cache._local_cache[k2] = (time.monotonic() - 10, "[]")
    assert await cache.get("web_search", "corrupt") is None
    assert await cache.get("web_search", "expired") is None
    assert k2 not in cache._local_cache
    cache.clear_local()

    # dedup.py
    assert canonicalize_url("") == ""
    assert (
        canonicalize_url("https://www.example.com:443/path/?utm_source=x&b=2&a=1") == "https://example.com/path?a=1&b=2"
    )
    s1 = ResearchSource(
        content="short", source_title="T", source_url="https://a.test", tool="scholar", metadata={"k1": 1}
    )
    s2 = ResearchSource(
        content="much longer content",
        source_title="Longer Title",
        source_url="https://a.test",
        tool="arxiv",
        doi="10.1000/xyz",
        canonical_doi="10.1000/xyz",
        published_date="2024",
        metadata={"k2": 2},
    )
    merged = merge_two_sources(s1, s2)
    assert merged.published_date == "2024"
    assert merged.doi == "10.1000/xyz"
    assert merged.metadata == {"k1": 1, "k2": 2}

    # models.py invalid chunk_source fallback
    rs = ResearchSource.from_dict({"content": "c", "source_url": "https://x.test", "chunk_source": "not_a_source"})
    assert rs.chunk_source == ChunkSource.WEB_SEARCH

    # planner.py malformed JSON inside braces + non-list value + LLM exception fallback
    llm_p = FakeLLMProvider(['{"web_search": "single-str"}', '{"bad": ]}'])
    res_p = await plan_targeted_queries(llm=llm_p, seed_text="AI", active_tools=["web_search"], current_round=1)
    assert res_p["web_search"] == ["single-str"]
    res_p2 = await plan_targeted_queries(llm=llm_p, seed_text="AI", active_tools=["web_search"], current_round=1)
    assert res_p2["web_search"]

    failing_llm = MagicMock()
    failing_llm.generate = AsyncMock(side_effect=RuntimeError("llm fail"))
    res_p3 = await plan_targeted_queries(llm=failing_llm, seed_text="AI", active_tools=["web_search"], current_round=1)
    assert res_p3["web_search"]

    # subgraph.py
    assert map_tool_to_chunk_source("wikipedia") == "wikipedia"
    assert map_tool_to_chunk_source("scholar") == "scholar"
    assert map_tool_to_chunk_source("other") == "web_search"

    expired_budget = ResearchTimeBudget(budget_s=0.01)
    expired_budget.start_time = time.monotonic() - 10.0

    class _CrashTool(Tool):
        @property
        def spec(self):
            raise NotImplementedError

        async def invoke(self, **kwargs):
            raise RuntimeError("boom")

    _, _, err_b = await execute_tool_query(
        tool=_CrashTool(), tool_name="t", query="q", cache=cache, budget=expired_budget
    )
    assert "expired" in (err_b or "")

    live_budget = ResearchTimeBudget(budget_s=10.0)
    _, _, err_c = await execute_tool_query(tool=_CrashTool(), tool_name="t", query="q", cache=cache, budget=live_budget)
    assert "unexpected error" in (err_c or "")

    # run_research_subgraph with arxiv_search only and failing decision_model + 0 sources
    dm_fail = MagicMock()
    dm_fail.classify = AsyncMock(side_effect=RuntimeError("dm err"))
    deps_sub = _make_deps(
        llm=FakeLLMProvider(['{"arxiv_search": ["q1"]}']),
        dm=dm_fail,
        tools={"arxiv_search": _CrashTool()},
    )
    sources, warnings, degraded, logs = await run_research_subgraph(
        deps_sub,
        seed_text="AI",
        namespace="ns",
        job_id=uuid4(),
        active_tools=None,
        max_rounds=1,
    )
    assert degraded is True
    assert sources == []

    # Direct subgraph node / branch paths: expired budget, missing tool fallback, cache hit, >=6 diverse sources, crash
    from unittest.mock import patch

    sg = build_research_subgraph(deps_sub, cache=cache, budget=expired_budget)
    expired_res = await sg.ainvoke(
        {
            "seed_text": "AI",
            "namespace": "ns",
            "job_id": uuid4(),
            "active_tools": ["web_search"],
            "max_rounds": 1,
            "current_round": 1,
            "queries_by_tool": {},
            "executed_queries": [],
            "raw_sources": [],
            "deduped_sources": [],
            "is_sufficient": False,
            "sufficiency_reason": "",
            "degraded": False,
            "warnings": [],
            "cache_hits": 0,
            "tool_failures": [],
            "timed_out": False,
        }
    )
    assert expired_res["timed_out"] is True

    # Missing tool fallback to web_search + cache hit on web_search + evaluate_sufficiency branches
    deps_fb = _make_deps(
        llm=FakeLLMProvider(['{"web_search": ["q_hit"], "missing_tool": ["q_fb"]}']),
        dm=dm_fail,
        tools={"web_search": FakeWikipediaTool()},
    )
    await cache.set("web_search", "q_hit", [src])
    s_fb, w_fb, _, _ = await run_research_subgraph(
        deps_fb,
        seed_text="AI",
        namespace="ns",
        job_id=uuid4(),
        active_tools=["web_search", "missing_tool"],
        cache=cache,
        max_rounds=2,
    )
    assert len(s_fb) >= 2  # cache hit on q_hit + fallback result on q_fb

    # Missing tool with no web_search fallback + >= 6 diverse sources heuristic + BaseException gather + round > max_rounds
    deps_no_ws = _make_deps(
        llm=FakeLLMProvider(['{"missing_tool": ["q1"]}']),
        dm=dm_fail,
        tools={},
    )
    s_nw, w_nw, d_nw, _ = await run_research_subgraph(
        deps_no_ws,
        seed_text="AI",
        namespace="ns",
        job_id=uuid4(),
        active_tools=["missing_tool"],
        max_rounds=2,
    )
    assert any("not configured" in w for w in w_nw)

    # >= 6 sources across >= 2 tools heuristic (line 289) & round > max_rounds (line 340) & gather BaseException (212-214)

    class _MultiTool(Tool):
        def __init__(self, idx_prefix):
            self._p = idx_prefix

        @property
        def spec(self):
            raise NotImplementedError

        async def invoke(self, query="", **kwargs):
            return [
                ToolResult(
                    content=f"body {self._p} {i}",
                    source_title=f"T {self._p} {i}",
                    source_url=f"https://{self._p}-{i}.test",
                )
                for i in range(3)
            ]

    deps_rich = _make_deps(
        llm=FakeLLMProvider(['{"web_search": ["q1"], "wikipedia": ["q2"]}']),
        dm=dm_fail,
        tools={"web_search": _MultiTool("ws"), "wikipedia": _MultiTool("wk")},
    )
    s_rich, _, _, _ = await run_research_subgraph(
        deps_rich,
        seed_text="AI",
        namespace="ns",
        job_id=uuid4(),
        active_tools=["web_search", "wikipedia"],
        max_rounds=3,
    )
    assert len(s_rich) == 6

    with patch("research.subgraph.execute_tool_query", AsyncMock(side_effect=RuntimeError("task crash"))):
        s_tc, w_tc, d_tc, _ = await run_research_subgraph(
            deps_rich,
            seed_text="AI",
            namespace="ns",
            job_id=uuid4(),
            active_tools=["web_search"],
            max_rounds=1,
        )
        assert d_tc is True and any("crashed" in w for w in w_tc)

    # Force round > max_rounds in _sufficiency_router (line 340)
    with patch("research.subgraph.plan_targeted_queries", AsyncMock(return_value={"web_search": []})):
        s_r, _, _, _ = await run_research_subgraph(
            deps_rich,
            seed_text="AI",
            namespace="ns",
            job_id=uuid4(),
            active_tools=["web_search"],
            max_rounds=0,
        )
        assert s_r == []

    # Subgraph crash handler (lines 422-424)
    with patch("research.subgraph.build_research_subgraph") as mock_bg:
        mock_bg.return_value.ainvoke = AsyncMock(side_effect=RuntimeError("graph boom"))
        s_cr, w_cr, d_cr, _ = await run_research_subgraph(
            deps_no_ws,
            seed_text="AI",
            namespace="ns",
            job_id=uuid4(),
        )
        assert d_cr is True
        assert any("graph boom" in w for w in w_cr)


# ---------------------------------------------------------------------------
# validation/schema.py
# ---------------------------------------------------------------------------


def test_validation_schema_edge_cases():
    fmt = get_mindmap_response_format("json_schema")
    assert fmt["type"] == "json_schema"
    assert get_mindmap_response_format("json_object")["type"] == "json_object"

    assert _validate_unique_ids([]) == ["A mind map must contain at least one node"]
    assert _validate_edges_reference_existing_nodes(
        [_DraftNode(id="a", label="A")],
        [_DraftEdge(source="missing", target="a")],
    ) == ["Edge references unknown source node 'missing'"]
    assert _validate_single_root([], []) == []
    assert (
        "No root node found"
        in _validate_single_root(
            [_DraftNode(id="a", label="A"), _DraftNode(id="b", label="B")],
            [_DraftEdge(source="a", target="b"), _DraftEdge(source="b", target="a")],
        )[0]
    )

    # _compute_tree_depth: 0 roots & diamond DAG (visited node skipped)
    assert (
        _compute_tree_depth(
            [_DraftNode(id="a", label="A"), _DraftNode(id="b", label="B")],
            [_DraftEdge(source="a", target="b"), _DraftEdge(source="b", target="a")],
        )
        == 0
    )
    assert (
        _compute_tree_depth(
            [
                _DraftNode(id="r", label="R"),
                _DraftNode(id="a", label="A"),
                _DraftNode(id="b", label="B"),
                _DraftNode(id="c", label="C"),
            ],
            [
                _DraftEdge(source="r", target="a"),
                _DraftEdge(source="r", target="b"),
                _DraftEdge(source="a", target="c"),
                _DraftEdge(source="b", target="c"),
            ],
        )
        == 2
    )

    # score_draft & run_quality_checks flat star graph (> max_n, depth < 2, depth > target_max_depth)
    flat_payload = _valid_draft_payload(9)
    flat_draft = DraftMindMap.model_validate(flat_payload)
    s = score_draft(flat_draft, target_node_range=(2, 5), target_max_depth=0)
    assert s < 100.0
    rep = run_quality_checks(flat_draft, target_node_range=(2, 5), target_max_depth=0)
    assert rep.passed is False
    assert any("too shallow" in w for w in rep.warnings)

    # resolve_to_records source resolution variants
    c_title = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="1",
            chunk_text="t",
            source=ChunkSource.UPLOADED_SEED,
            source_title="OnlyTitle",
            source_url=None,
            score=1.0,
        ),
        relevance_score=1.0,
    )
    c_neither = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="2", chunk_text="t", source=ChunkSource.UPLOADED_SEED, source_title=None, source_url=None, score=1.0
        ),
        relevance_score=1.0,
    )
    c_url = RetrievedChunk(
        record=RetrievedChunkRecord(
            id="3",
            chunk_text="t",
            source=ChunkSource.WEB_SEARCH,
            source_title=None,
            source_url="https://u.test",
            score=1.0,
        ),
        relevance_score=1.0,
    )

    d_src = DraftMindMap.model_validate(
        {
            "nodes": [
                {"id": "root", "label": "R", "node_type": "root", "sources": ["ctx:1", "ctx:2", "ctx:99"]},
            ],
            "edges": [],
        }
    )
    r_nodes, _ = resolve_to_records(d_src, supporting_context=[c_title, c_neither])
    assert r_nodes[0].sources == ["OnlyTitle", "ctx:2", "ctx:99"]

    # validate_branch_draft non-UUID outside allowed_node_ids (line 508)
    sel = NodeDraft(id=uuid4(), label="Branch", node_type="concept", sources=[])
    with pytest.raises(ValidationFailure, match="outside the allowed branch"):
        validate_branch_draft(
            {
                "nodes": [
                    {"id": "root", "label": "Branch", "node_type": "concept"},
                    {"id": "foreign_custom_id", "label": "Child", "node_type": "concept"},
                ],
                "edges": [{"source": "root", "target": "foreign_custom_id", "label": "has"}],
            },
            selected_node=sel,
            allowed_node_ids={str(sel.id)},
        )

    # resolve_branch_to_records: disallowed UUID + url-only/title-only/neither/out-of-range/non-ctx
    foreign_uuid = str(uuid4())
    b_draft = DraftMindMap.model_construct(
        nodes=[
            _DraftNode(id="root", label="Branch", sources=["ctx:1", "ctx:2", "ctx:3", "ctx:99", "seed"]),
            _DraftNode(id=foreign_uuid, label="Child", sources=[]),
        ],
        edges=[_DraftEdge(source="root", target=foreign_uuid, label="has")],
    )
    bnodes, _ = resolve_branch_to_records(
        b_draft,
        selected_node=sel,
        allowed_node_ids={str(sel.id)},
        supporting_context=[c_url, c_title, c_neither],
    )
    assert bnodes[0].sources == ["https://u.test", "OnlyTitle", "ctx:3", "ctx:99", "seed"]
    assert str(bnodes[1].id) != foreign_uuid
