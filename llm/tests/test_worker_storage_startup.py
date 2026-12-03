import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import dynamic_config
import pinecone
import pytest
from config import Settings
from contracts.models import ChunkSource
from rag.pinecone_store import PineconeVectorStore, VectorChunk
from worker import settings as worker


@pytest.fixture
def sdk(monkeypatch):
    pinecone_client = Mock()
    factory = Mock(return_value=pinecone_client)
    index = pinecone_client.Index.return_value
    index.query.return_value = {"matches": []}
    monkeypatch.setattr(pinecone, "Pinecone", factory)
    encoder = Mock()
    encoder.encode_documents.return_value = [{"indices": [4], "values": [0.8]}]
    encoder.encode_queries.return_value = [{"indices": [7], "values": [0.6]}]
    sparse = ModuleType("pinecone_text.sparse")
    bm25 = Mock(return_value=encoder)
    sparse.BM25Encoder = SimpleNamespace(default=bm25)
    monkeypatch.setitem(sys.modules, "pinecone_text.sparse", sparse)
    return SimpleNamespace(factory=factory, client=pinecone_client, index=index, bm25=bm25, encoder=encoder)


@pytest.mark.asyncio
async def test_hybrid_upsert_and_query_scale_vectors_and_round_trip_source_metadata(sdk):
    store = PineconeVectorStore("fake-key", "notes-index", 0.25)
    chunk = VectorChunk(
        id="chunk-1",
        chunk_text="An example",
        embedding=[1.0, -2.0],
        section_path="Examples",
        page_number=2,
        heading_level=3,
        chunk_index=1,
        paper_metadata={"year": 2026},
        source=ChunkSource.UPLOADED_SEED,
    )
    assert await store.upsert_chunks(namespace="map-1", chunks=[]) == 0
    assert await store.upsert_chunks(namespace="map-1", chunks=[chunk]) == 1
    sdk.factory.assert_called_once_with(api_key="fake-key")
    sdk.client.Index.assert_called_once_with("notes-index")
    sdk.encoder.encode_documents.assert_called_once_with(["Examples\nAn example"])
    payload = sdk.index.upsert.call_args.kwargs
    assert payload["namespace"] == "map-1"
    (vector,) = payload["vectors"]
    assert vector["id"] == "chunk-1"
    assert vector["values"] == [0.25, -0.5]
    assert vector["sparse_values"]["indices"] == [4]
    assert vector["sparse_values"]["values"] == pytest.approx([0.6])
    assert json.loads(vector["metadata"]["paper_metadata"]) == {"year": 2026}
    sdk.index.query.return_value = {
        "matches": [
            {"id": "chunk-1", "score": 0.7, "metadata": vector["metadata"]},
        ]
    }
    (match,) = await store.query(
        namespace="map-1",
        query_text="Example",
        query_embedding=[0.4, 0.8],
        top_k=3,
        source_filter=ChunkSource.UPLOADED_SEED,
    )
    query = sdk.index.query.call_args.kwargs
    assert query["namespace"] == "map-1"
    assert query["filter"] == {"source": {"$eq": ChunkSource.UPLOADED_SEED.value}}
    assert query["top_k"] == 3
    assert query["vector"] == pytest.approx([0.1, 0.2])
    assert query["sparse_vector"]["indices"] == [7]
    assert query["sparse_vector"]["values"] == pytest.approx([0.45])
    assert match.id == "chunk-1"
    assert match.chunk_text == "An example"
    assert match.section_path == "Examples"
    assert match.heading_level == 3 and match.page_number == 2
    assert match.paper_metadata == {"year": 2026}

    (replay,) = await store.fetch_all_for_source(
        namespace="map-1", source=ChunkSource.UPLOADED_SEED, dimension=2, limit=21
    )
    assert replay == match
    assert sdk.index.query.call_args.kwargs["vector"] == [1.0, 0.0]
    assert sdk.index.query.call_args.kwargs["top_k"] == 21


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", ["import", "initialization", "encoding"])
async def test_dense_only_fallback_preserves_full_dense_vector_and_omits_sparse_fields(sdk, monkeypatch, unavailable):
    if unavailable == "import":
        monkeypatch.setitem(sys.modules, "pinecone_text.sparse", None)
    elif unavailable == "initialization":
        sdk.bm25.side_effect = RuntimeError("BM25 not ready")
    else:
        sdk.encoder.encode_documents.side_effect = RuntimeError("cannot encode")
        sdk.encoder.encode_queries.side_effect = RuntimeError("cannot encode")
    store = PineconeVectorStore("fake-key", "notes-index", 0.25)

    await store.upsert_chunks(namespace="map-1", chunks=[VectorChunk(chunk_text="Example", embedding=[1.0, 2.0])])
    (vector,) = sdk.index.upsert.call_args.kwargs["vectors"]
    assert vector["values"] == [1.0, 2.0]
    assert "sparse_values" not in vector

    await store.query(namespace="map-1", query_text="Example", query_embedding=[1.0, 2.0], top_k=3)
    query = sdk.index.query.call_args.kwargs
    assert query["vector"] == [1.0, 2.0]
    assert "sparse_vector" not in query
    assert "filter" not in query


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 503])
async def test_delete_namespace_is_idempotent_only_for_a_missing_namespace(sdk, status):
    class IndexFailure(RuntimeError):
        pass

    failure = IndexFailure("delete unavailable")
    failure.status = status
    sdk.index.delete.side_effect = failure
    store = PineconeVectorStore("fake-key", "notes-index")
    if status == 404:
        await store.delete_namespace("map-1")
    else:
        with pytest.raises(IndexFailure, match="delete unavailable"):
            await store.delete_namespace("map-1")
    sdk.index.delete.assert_called_once_with(delete_all=True, namespace="map-1")


@pytest.mark.asyncio
async def test_production_worker_rejects_placeholder_credentials_before_creating_clients(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("INTERNAL_SERVICE_KEY", "short")
    monkeypatch.delenv("PIPELINE_CONFIG_SERVICE_KEY", raising=False)
    create = Mock()
    monkeypatch.setattr(dynamic_config, "DynamicConfigManager", create)
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        await worker.on_startup({})
    create.assert_not_called()


@pytest.mark.asyncio
async def test_startup_registers_shared_worker_dependencies_and_stops_refresh_on_shutdown(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("INTERNAL_SERVICE_KEY", "test-only-key-12345678901234567890")
    monkeypatch.delenv("PIPELINE_CONFIG_SERVICE_KEY", raising=False)
    settings = Settings()
    llm = SimpleNamespace(name="fake-llm")
    manager = SimpleNamespace(
        prompt_manager=object(),
        load_initial=AsyncMock(),
        start_background_refresh=Mock(),
        get_llm_provider=Mock(return_value=llm),
        stop_background_refresh=AsyncMock(),
    )
    create_manager = Mock(return_value=manager)
    embedding = SimpleNamespace(model_name="fake-embedding")
    decision = SimpleNamespace(name="fake-decision")
    vector = object()
    tool = object()
    redis = object()
    quota = object()
    create_decision = Mock(return_value=decision)
    create_embedding = Mock(return_value=embedding)
    create_vector = Mock(return_value=vector)
    create_quota = Mock(return_value=quota)
    create_tools = Mock(return_value=tool)
    configure_trace = Mock()
    monkeypatch.setattr(dynamic_config, "DynamicConfigManager", create_manager)
    for name, implementation in {
        "get_settings": lambda: settings,
        "get_decision_model": create_decision,
        "get_embedding_provider": create_embedding,
        "PineconeVectorStore": create_vector,
        "ToolQuotaLimiter": create_quota,
        "build_tool_registry": create_tools,
        "configure_langsmith": configure_trace,
    }.items():
        monkeypatch.setattr(worker, name, implementation)

    ctx = {"redis": redis}
    await worker.on_startup(ctx)
    assert ctx == {
        "redis": redis,
        "dynamic_config": manager,
        "prompt_manager": manager.prompt_manager,
        "settings": settings,
        "llm": llm,
        "decision_model": decision,
        "embedding_provider": embedding,
        "vector_store": vector,
        "quota_limiter": quota,
        "tools": tool,
    }
    create_manager.assert_called_once_with(settings=settings)
    manager.load_initial.assert_awaited_once()
    manager.start_background_refresh.assert_called_once()
    create_decision.assert_called_once_with(settings, llm_fallback=llm)
    create_embedding.assert_called_once_with(settings)
    create_vector.assert_called_once_with(
        api_key=settings.pinecone.api_key,
        index_name=settings.pinecone.index_name,
        dense_weight=settings.pinecone.dense_weight,
    )
    create_quota.assert_called_once_with(redis_client=redis)
    create_tools.assert_called_once_with(settings, limiter=quota, decision_model=decision)
    configure_trace.assert_called_once_with(settings.langsmith)
    await worker.on_shutdown(ctx)
    await worker.on_shutdown({})
    manager.stop_background_refresh.assert_awaited_once()
