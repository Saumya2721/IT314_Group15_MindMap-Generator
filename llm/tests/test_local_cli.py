import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import config
import dotenv
import pytest
from embeddings import registry as embedding_registry
from orchestration import graph, nodes
from providers import registry as provider_registry
from rag import pinecone_store
from seed import normalizer
from tools import registry as tool_registry

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "mindmap_llm" / "scripts"
MAP_ID = "00000000-0000-0000-0000-000000000abc"


@pytest.mark.parametrize("index_exists", [False, True])
def test_pinecone_setup_is_idempotent_and_respects_the_embedding_dimension(monkeypatch, capsys, index_exists):
    client = Mock()
    client.list_indexes.return_value = [{"name": "map-index" if index_exists else "other-index"}]
    sdk = ModuleType("pinecone")
    sdk.Pinecone = Mock(return_value=client)
    sdk.ServerlessSpec = Mock(return_value=object())
    settings = SimpleNamespace(
        pinecone=SimpleNamespace(index_name="map-index", api_key="test-key"),
        embedding=SimpleNamespace(dimension=384, model="test-model"),
    )
    monkeypatch.setitem(sys.modules, "pinecone", sdk)
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(dotenv, "load_dotenv", Mock())

    runpy.run_path(str(SCRIPT_DIR / "create_pinecone_index.py"), run_name="__main__")

    sdk.Pinecone.assert_called_once_with(api_key="test-key")
    if index_exists:
        client.create_index.assert_not_called()
        assert "already exists" in capsys.readouterr().out
    else:
        sdk.ServerlessSpec.assert_called_once_with(cloud="aws", region="us-east-1")
        client.create_index.assert_called_once_with(
            name="map-index",
            dimension=384,
            metric="dotproduct",
            spec=sdk.ServerlessSpec.return_value,
        )
        assert "Created index 'map-index'" in capsys.readouterr().out


@pytest.fixture
def local_runner(monkeypatch):
    settings = SimpleNamespace(
        pinecone=SimpleNamespace(index_name="map-index", api_key="test-key", dense_weight=0.8),
        generation=SimpleNamespace(max_generation_retries=2),
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(dotenv, "load_dotenv", Mock())
    monkeypatch.setattr(provider_registry, "get_llm_provider", Mock(return_value=object()))
    decision_model = Mock()
    monkeypatch.setattr(provider_registry, "get_decision_model", Mock(return_value=decision_model))
    monkeypatch.setattr(embedding_registry, "get_embedding_provider", Mock(return_value=object()))
    monkeypatch.setattr(pinecone_store, "PineconeVectorStore", Mock(return_value=object()))
    monkeypatch.setattr(tool_registry, "build_tool_registry", Mock(return_value={}))
    normalize = AsyncMock(return_value=SimpleNamespace(combined_text="Seed from topic and ideas"))
    reconstruct = AsyncMock(return_value="Seed from stored chunks")
    run = AsyncMock()
    monkeypatch.setattr(normalizer, "normalize_seed", normalize)
    monkeypatch.setattr(nodes, "reconstruct_seed_from_namespace", reconstruct)
    monkeypatch.setattr(graph, "run_generation", run)
    return SimpleNamespace(normalize=normalize, reconstruct=reconstruct, run=run, decision_model=decision_model)


def test_local_generate_builds_initial_state_and_prints_graph_size(monkeypatch, capsys, local_runner):
    script = SCRIPT_DIR / "run_local.py"
    monkeypatch.setattr(sys, "argv", [str(script), "generate", MAP_ID, "--topic", "Graphs", "--ideas", "Trees"])
    local_runner.run.return_value = {"status": "completed", "nodes": [{}], "edges": []}

    runpy.run_path(str(script), run_name="__main__")

    submission = local_runner.normalize.await_args.kwargs["submission"]
    assert (submission.topic, submission.ideas, submission.files) == ("Graphs", "Trees", [])
    local_runner.reconstruct.assert_not_awaited()
    kwargs = local_runner.run.await_args.kwargs
    state = kwargs["initial_state"]
    assert state["map_id"] == UUID(MAP_ID)
    assert state["namespace"] == MAP_ID
    assert state["seed_text"] == "Seed from topic and ideas"
    assert state["is_regeneration"] is False
    assert kwargs["max_retries"] == 2
    assert capsys.readouterr().out == "status=completed\nnodes=1 edges=0\n"


def test_local_regeneration_reloads_the_seed_and_prints_generation_errors(monkeypatch, capsys, local_runner):
    script = SCRIPT_DIR / "run_local.py"
    arguments = [
        str(script),
        "regenerate",
        MAP_ID,
        "--instruction",
        "Add related topics",
        "--detail-level",
        "detailed",
    ]
    monkeypatch.setattr(sys, "argv", arguments)
    local_runner.run.return_value = {"status": "failed", "error_message": "Model did not produce a graph"}

    runpy.run_path(str(script), run_name="__main__")

    deps = local_runner.run.await_args.args[0]
    local_runner.reconstruct.assert_awaited_once_with(deps, namespace=MAP_ID)
    local_runner.normalize.assert_not_awaited()
    state = local_runner.run.await_args.kwargs["initial_state"]
    assert state["seed_text"] == "Seed from stored chunks"
    assert state["regeneration_instruction"] == "Add related topics"
    assert state["detail_level"] == "detailed"
    assert state["is_regeneration"] is True
    assert capsys.readouterr().out == "status=failed\nnodes=0 edges=0\nerror=Model did not produce a graph\n"
