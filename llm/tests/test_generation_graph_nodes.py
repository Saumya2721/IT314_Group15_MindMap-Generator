"""Exercise generation graph nodes at their worker dependency boundaries."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest
from config import Settings
from contracts.models import ChunkSource, NodeDraft
from orchestration import nodes


@pytest.fixture
def deps():
    return SimpleNamespace(
        settings=Settings(),
        tools=dict.fromkeys(["web_search", "arxiv_search", "wikipedia", "scholar"]),
        decision_model=SimpleNamespace(classify=AsyncMock()),
        callback=SimpleNamespace(progress=AsyncMock()),
        vector_store=SimpleNamespace(fetch_all_for_source=AsyncMock()),
        embedding_provider=SimpleNamespace(dimension=8),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dynamic", "files", "purpose", "labels", "expected"),
    [
        (False, False, "research", ["balanced", "yes", "no", "yes"], (True, False, True, True)),
        (True, False, "research", ["balanced"], (True, True, True, True)),
        (True, True, "personal", ["balanced", "no"], (False, False, False, False)),
        (True, True, None, ["balanced", "yes", "no"], (True, False, True, False)),
    ],
)
async def test_routing_resolves_tools_and_detail(deps, dynamic, files, purpose, labels, expected):
    deps.settings = replace(deps.settings, generation=replace(deps.settings.generation, enable_dynamic_prompts=dynamic))
    deps.decision_model.classify.side_effect = [SimpleNamespace(label=label, confidence=0.9) for label in labels]
    state = {
        "seed_text": "Forest ecology",
        "seed_has_files": files,
        "regeneration_instruction": "Add trophic levels",
        "purpose": purpose,
    }
    result = await nodes.make_nodes(deps)["classify_routing"](state)
    assert result["resolved_detail_level"] == "balanced"
    assert result["routing_decision"] == dict(zip(("web_search", "arxiv_search", "wikipedia", "scholar"), expected))
    assert deps.decision_model.classify.await_count == len(labels)
    for classification in deps.decision_model.classify.await_args_list:
        assert classification.kwargs["state"] == "Forest ecology\n\nAdd trophic levels"
    if dynamic:
        assert result["mode"] == ("document" if files else "topic")
        size_min, size_max = result["target_node_range"]
        assert 0 < size_min <= size_max
        assert result["target_max_depth"] > 0
    else:
        assert "targets" not in result
    deps.callback.progress.assert_awaited_once_with(20)


@pytest.mark.asyncio
async def test_branch_retrieval_and_expansion_preserve_scope(monkeypatch, deps):
    selected = NodeDraft(id=uuid4(), label="Respiration", description="Energy production")
    existing = NodeDraft(id=uuid4(), label="Cycle")
    context = [SimpleNamespace(chunk_text="Cell metabolism")]
    retrieve = AsyncMock(return_value=context)
    rerank = AsyncMock(return_value=context)
    draft = {"nodes": [{"id": "n1", "label": selected.label}], "edges": []}
    expansion = SimpleNamespace(
        status="completed", nodes=[selected], edges=[], draft=SimpleNamespace(model_dump=lambda: draft)
    )
    expand = AsyncMock(return_value=expansion)
    monkeypatch.setattr(nodes, "retrieve_context", retrieve)
    monkeypatch.setattr(nodes, "rerank_context", rerank)
    monkeypatch.setattr(nodes, "expand_branch", expand)
    graph = nodes.make_nodes(deps)
    state = {
        "selected_node": selected,
        "branch_nodes": [existing],
        "ancestor_labels": ["Biology"],
        "namespace": "seed-map",
        "regeneration_instruction": "Focus on aerobic respiration",
    }
    retrieved = await graph["retrieve_branch"](state)
    query = "Biology > Respiration: Focus on aerobic respiration"
    assert retrieve.await_args.kwargs["namespace"] == "seed-map"
    assert retrieve.await_args.kwargs["query"] == query
    assert rerank.await_args.kwargs["candidates"] == context
    assert retrieved == {"breadcrumb_path": "Biology > Respiration", "retrieved_chunks": context}

    generated = await graph["generate_branch"]({**state, **retrieved})
    assert generated["draft_payload"] == draft
    assert expand.await_args.kwargs["allowed_node_ids"] == {str(selected.id), str(existing.id)}
    assert expand.await_args.kwargs["existing_chunks"] == context
    assert await graph["validate_branch"](generated) == {
        "nodes": [selected],
        "edges": [],
        "validation_errors": [],
    }
    assert deps.callback.progress.await_args_list == [call(40), call(70), call(85)]

    expand.return_value = SimpleNamespace(status="failed", errors=["invalid hierarchy"])
    failure = await graph["generate_branch"](state)
    assert await graph["validate_branch"]({**failure, "retry_count": 1}) == {
        "validation_errors": ["invalid hierarchy"],
        "retry_count": 2,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["retrieve_branch", "generate_branch", "validate_branch"])
async def test_branch_nodes_require_selected_node(deps, step):
    with pytest.raises(ValueError, match="selected_node"):
        await nodes.make_nodes(deps)[step]({"draft_payload": {}})


@pytest.mark.asyncio
async def test_branch_validation_resolves_provisional_ids_and_requests_retry(deps):
    selected = NodeDraft(id=uuid4(), label="Respiration")
    graph = nodes.make_nodes(deps)
    draft = {
        "nodes": [{"id": "root", "label": "Respiration"}, {"id": "n2", "label": "Glycolysis"}],
        "edges": [{"source": "root", "target": "n2"}],
    }
    result = await graph["validate_branch"]({"selected_node": selected, "draft_payload": draft})
    assert result["validation_errors"] == []
    assert result["nodes"][0].id == selected.id
    assert result["edges"][0].target_node_id == result["nodes"][1].id
    bad = await graph["validate_branch"](
        {
            "selected_node": selected,
            "draft_payload": {"nodes": [], "edges": []},
            "retry_count": 2,
        }
    )
    assert bad["retry_count"] == 3
    assert bad["validation_errors"]


@pytest.mark.asyncio
async def test_seed_reconstruction_skips_empty_chunks_and_adds_section_breaks(deps):
    chunks = [
        ("# References", "References", 4),
        ("beta", "Body", 2),
        ("initial", "Body", 1),
        ("", "Body", 0),
        ("delta", "Appendix", 3),
    ]
    deps.vector_store.fetch_all_for_source.return_value = [
        SimpleNamespace(chunk_text=text, section_path=section, chunk_index=index) for text, section, index in chunks
    ]
    result = await nodes.reconstruct_seed_from_namespace(deps, namespace="original")
    assert result == "initial beta\n\n## Appendix\n\ndelta\n\n# References"
    deps.vector_store.fetch_all_for_source.assert_awaited_once_with(
        namespace="original", source=ChunkSource.UPLOADED_SEED, dimension=8
    )
