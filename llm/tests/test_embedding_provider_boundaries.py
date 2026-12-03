import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from config import EmbeddingConfig, Settings
from embeddings.base import EmbeddingDimensionMismatch
from embeddings.fastembed_provider import FastEmbedProvider
from embeddings.huggingface_provider import HuggingFaceEmbeddingProvider
from embeddings.registry import get_embedding_provider


def fastembed_sdk(monkeypatch, vectors):
    model = Mock()
    model.embed.return_value = [SimpleNamespace(tolist=lambda vector=vector: vector) for vector in vectors]
    sdk = ModuleType("fastembed")
    sdk.TextEmbedding = Mock(return_value=model)
    monkeypatch.setitem(sys.modules, "fastembed", sdk)
    return sdk, model


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["FASTEMBED", "local"])
async def test_fastembed_registry_embeds_with_the_configured_model_and_batch(monkeypatch, provider):
    sdk, model = fastembed_sdk(monkeypatch, [[0.5, 1.0], [2.0, 3.0]])
    settings = Settings(embedding=EmbeddingConfig(provider=provider, model="test-model", dimension=2, batch_size=3))
    implementation = get_embedding_provider(settings)

    assert isinstance(implementation, FastEmbedProvider)
    assert implementation.dimension == 2
    assert implementation.model_name == "fastembed:test-model"
    assert await implementation.embed([]) == []
    model.embed.assert_not_called()
    assert await implementation.embed(["A", "B"]) == [[0.5, 1.0], [2.0, 3.0]]
    sdk.TextEmbedding.assert_called_once_with(model_name="test-model")
    model.embed.assert_called_once_with(["A", "B"], batch_size=3)


@pytest.mark.asyncio
async def test_fastembed_validates_the_vector_length(monkeypatch):
    fastembed_sdk(monkeypatch, [[7.0]])
    provider = FastEmbedProvider(model_name="small", expected_dimension=2)
    with pytest.raises(EmbeddingDimensionMismatch, match="expected 2"):
        await provider.embed(["text"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base", "path"),
    [
        (
            "https://router.huggingface.co/hf-inference/models/",
            "/hf-inference/models/embedder/pipeline/feature-extraction",
        ),
        ("https://inference.example.org/", "/embedder"),
    ],
)
async def test_huggingface_mean_pools_token_embeddings_and_batches_requests(monkeypatch, base, path):
    requests = []

    def inference(request):
        requests.append(request)
        inputs = json.loads(request.content)["inputs"]
        vectors = [[[1, 3], [3, 5]], [8, 9]] if len(inputs) == 2 else [[10, 11]]
        return httpx.Response(200, json=vectors)

    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(inference)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs))
    settings = Settings(
        embedding=EmbeddingConfig(
            provider="huggingface",
            model="embedder",
            api_key="fake-token",
            api_base=base,
            dimension=2,
            batch_size=2,
        )
    )
    provider = get_embedding_provider(settings)
    assert isinstance(provider, HuggingFaceEmbeddingProvider)
    try:
        assert provider.dimension == 2
        assert provider.model_name == "huggingface:embedder"
        assert await provider.embed(["one", "two", "three"]) == [[2.0, 4.0], [8.0, 9.0], [10.0, 11.0]]
    finally:
        await provider._client.aclose()

    assert [request.url.path for request in requests] == [path, path]
    assert [json.loads(request.content)["inputs"] for request in requests] == [["one", "two"], ["three"]]
    assert all(request.headers["Authorization"] == "Bearer fake-token" for request in requests)


def test_huggingface_and_unknown_providers_fail_with_actionable_errors():
    settings = Settings(embedding=EmbeddingConfig(provider="huggingface", api_key=""))
    with pytest.raises(RuntimeError, match="EMBEDDING_API_KEY"):
        get_embedding_provider(settings)
    settings = Settings(embedding=EmbeddingConfig(provider="not-configured"))
    with pytest.raises(ValueError, match="not-configured"):
        get_embedding_provider(settings)
