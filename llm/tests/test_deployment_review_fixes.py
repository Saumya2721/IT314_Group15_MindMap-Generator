"""Worker-side regression tests for deployment review fixes (#3, #6, #25)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from callback.client import JobCallbackClient, JobTerminatedError
from config import Settings
from contracts.models import GenerationRequest, JobType, NodeDraft
from orchestration.deps import GenerationDeps
from orchestration.expansion import BranchExpansionResult, merge_expanded_branches
from orchestration.prompts import build_generation_system_prompt, build_outline_system_prompt, size_targets
from validation.schema import DraftMindMap, _DraftEdge, _DraftNode
from worker.settings import WorkerSettings
from worker.tasks import _run_regenerate_node

from tests.conftest import (
    FakeCallbackClient,
    FakeDecisionModel,
    FakeEmbeddingProvider,
    FakeLLMProvider,
    FakeVectorStore,
)


def test_6_worker_settings_enables_allow_abort_jobs():
    assert WorkerSettings.allow_abort_jobs is True


@pytest.mark.asyncio
async def test_6_progress_raises_job_terminated_on_404_and_409():
    for code in (404, 409):
        job_id = uuid.uuid4()
        client = JobCallbackClient(job_id=job_id, base_url="https://api.test", token="secret")
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req, c=code: httpx.Response(c, json={"detail": "stopped"})),
            base_url="https://api.test",
        )
        with pytest.raises(JobTerminatedError):
            await client.progress(50)
        await client.aclose()


def test_25_prompts_and_merger_mark_root_node_type_root():
    targets = size_targets("overview", seed_tokens=150, mode="topic", max_output_tokens=4000)
    gen_prompt = build_generation_system_prompt(targets, mode="topic")
    assert '"node_type": "root"' in gen_prompt
    outline_prompt = build_outline_system_prompt()
    assert '{"id": "root"' in outline_prompt
    assert '"node_type": "root"' in outline_prompt

    outline_root = _DraftNode(id="root", label="Topic", description="Core summary", node_type="default")
    branch_result = BranchExpansionResult(
        selected_node=NodeDraft(id=uuid.uuid4(), label="Branch A", node_type="default"),
        status="completed",
        draft=DraftMindMap(
            nodes=[
                _DraftNode(id="n1", label="Branch A", description="Overview"),
                _DraftNode(id="n2", label="Leaf", description="Detail"),
            ],
            edges=[_DraftEdge(source="n1", target="n2", label="includes")],
        ),
        retrieved_chunks=[],
    )
    merged, resolved_nodes, _, _, _ = merge_expanded_branches(
        outline_root=outline_root,
        branch_results=[branch_result],
    )
    root_draft = next(n for n in merged.nodes if n.id == "root")
    assert root_draft.node_type == "root"
    assert any(n.node_type == "root" and n.label == "Topic" for n in resolved_nodes)


@pytest.mark.asyncio
async def test_3_run_regenerate_node_includes_preserved_descendant_ids_in_allowed_ids():
    target_id = uuid.uuid4()
    removable_id = uuid.uuid4()
    preserved_id = uuid.uuid4()

    req = GenerationRequest(
        job_id=uuid.uuid4(),
        map_id=uuid.uuid4(),
        job_type=JobType.REGENERATE_NODE,
        target_node_id=target_id,
        branch_context={
            "target_node_id": str(target_id),
            "target_node_label": "Target",
            "nodes": [{"id": str(removable_id), "label": "Removable", "node_type": "default"}],
            "preserved_descendant_ids": [str(preserved_id)],
            "edges": [],
        },
        callback_base_url="https://api.test",
        callback_token="tok",
    )
    deps = GenerationDeps(
        llm=FakeLLMProvider([]),
        decision_model=FakeDecisionModel(),
        embedding_provider=FakeEmbeddingProvider(),
        vector_store=FakeVectorStore(),
        tools={},
        settings=Settings(),
        callback=FakeCallbackClient(),
    )

    with patch("worker.tasks.run_regenerate_node", new=AsyncMock(return_value={"status": "failed"})) as mock_run:
        await _run_regenerate_node(req, str(req.map_id), deps)
        allowed = mock_run.call_args.kwargs["initial_state"]["allowed_node_ids"]
        assert str(target_id) in allowed
        assert str(removable_id) in allowed
        assert str(preserved_id) in allowed
