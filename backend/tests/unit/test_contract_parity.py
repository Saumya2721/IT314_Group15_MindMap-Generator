"""Automated cross-workspace parity checks between backend and LLM wire contracts."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from uuid import uuid4

import contracts.models as backend_contracts
import pytest
from routes.internal import ChatCompleteCallback as BackendChatCompleteCallback

REPO_ROOT = Path(__file__).resolve().parents[3]
LLM_CONTRACTS_PATH = REPO_ROOT / "llm" / "mindmap_llm" / "contracts" / "models.py"


def _load_llm_contracts():
    if not LLM_CONTRACTS_PATH.exists():
        pytest.skip("Standalone backend checkout without sibling llm/ contracts module")
    module_name = "llm_wire_contracts"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, LLM_CONTRACTS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_enum_and_boundary_field_parity():
    llm_contracts = _load_llm_contracts()

    for enum_name in ("JobType", "SeedAssetType", "ChunkSource"):
        be_vals = {m.value for m in getattr(backend_contracts, enum_name)}
        llm_vals = {m.value for m in getattr(llm_contracts, enum_name)}
        assert be_vals == llm_vals

    for model_name in (
        "FileRef",
        "BranchContext",
        "RegenerateNodeRequest",
        "SeedAssetDraft",
        "GenerationError",
        "GenerationResult",
        "RegenerateNodeResult",
    ):
        be_fields = set(getattr(backend_contracts, model_name).model_fields.keys())
        llm_fields = set(getattr(llm_contracts, model_name).model_fields.keys())
        assert be_fields == llm_fields, f"{model_name} fields diverged: {be_fields ^ llm_fields}"

    # Every field produced by backend GenerationRequest must be accepted by LLM worker;
    # only known worker-optional/legacy fields may remain extra on llm side.
    be_req_fields = set(backend_contracts.GenerationRequest.model_fields.keys())
    llm_req_fields = set(llm_contracts.GenerationRequest.model_fields.keys())
    assert be_req_fields <= llm_req_fields, f"Backend emits unknown fields: {be_req_fields - llm_req_fields}"
    assert llm_req_fields - be_req_fields == {"selected_node", "comment", "branch_nodes", "branch_edges"}

    assert set(BackendChatCompleteCallback.model_fields.keys()) == set(
        llm_contracts.ChatCompleteCallback.model_fields.keys()
    )


def test_queue_and_callback_round_trip_serialization():
    llm_contracts = _load_llm_contracts()
    job_id, map_id, node_id, preserved_id = uuid4(), uuid4(), uuid4(), uuid4()

    be_gen_req = backend_contracts.GenerationRequest(
        job_id=job_id,
        map_id=map_id,
        user_id=uuid4(),
        job_type=backend_contracts.JobType.REGENERATE_NODE,
        target_node_id=node_id,
        branch_context=backend_contracts.BranchContext(
            target_node_id=node_id,
            target_node_label="Target",
            preserved_descendant_ids=[str(preserved_id)],
        ),
        expected_map_version=3,
        callback_base_url="https://api.test",
        callback_token="tok-123",
    )
    llm_gen_req = llm_contracts.GenerationRequest.model_validate_json(be_gen_req.model_dump_json())
    assert llm_gen_req.branch_context.preserved_descendant_ids == [str(preserved_id)]
    assert llm_gen_req.expected_map_version == 3

    llm_gen_res = llm_contracts.GenerationResult(
        job_id=job_id,
        map_id=map_id,
        status="completed",
        resolved_detail_level="balanced",
        nodes=[llm_contracts.NodeDraft(id=node_id, label="Root", node_type="root")],
        edges=[],
        expected_map_version=3,
    )
    be_gen_res = backend_contracts.GenerationResult.model_validate_json(llm_gen_res.model_dump_json())
    assert be_gen_res.nodes[0].node_type == "root"

    be_chat_req = backend_contracts.ChatTurnRequest(
        job_id=job_id,
        map_id=map_id,
        message="Summarize key ideas",
        callback_base_url="https://api.test",
        callback_token="tok-chat",
    )
    llm_chat_req = llm_contracts.ChatTurnRequest.model_validate_json(be_chat_req.model_dump_json())
    assert llm_chat_req.message == "Summarize key ideas"

    llm_chat_cb = llm_contracts.ChatCompleteCallback(
        map_id=map_id,
        job_id=job_id,
        assistant_message="Summary complete.",
        cited_node_ids=[node_id],
    )
    be_chat_cb = BackendChatCompleteCallback.model_validate_json(llm_chat_cb.model_dump_json())
    assert be_chat_cb.cited_node_ids == [node_id]
