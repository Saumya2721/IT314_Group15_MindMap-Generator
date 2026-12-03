"""Coverage tests for mindmap_llm.providers.* and mindmap_llm.embeddings.*."""

from __future__ import annotations

import builtins
import importlib.util
import sys
from dataclasses import replace
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from config import get_settings
from embeddings.base import EmbeddingProvider
from embeddings.cloudflare_provider import CloudflareEmbeddingProvider
from embeddings.huggingface_provider import HuggingFaceEmbeddingProvider
from embeddings.registry import get_embedding_provider
from providers.base import LLMProvider, LLMResponse, Message, ToolSpec
from providers.decision_fallback import HeuristicDecisionModel, LLMBackedDecisionModel
from providers.decision_model import DecisionModel, DecisionModelUnavailable, ScoreResult
from providers.groq_provider import GroqProvider
from providers.jev_provider import JevDecisionModel
from providers.mock_provider import MockProvider
from providers.openai_provider import OpenAIProvider
from providers.registry import SafeDecisionModel, get_decision_model, get_llm_provider

# ---------------------------------------------------------------------------
# providers/base.py & providers/decision_model.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_provider_and_decision_model_base_abstract_super():
    class _BareLLM(LLMProvider):
        async def generate(self, messages, **kwargs):
            return await super().generate(messages, **kwargs)

        @property
        def name(self) -> str:
            return super().name

    llm = _BareLLM()
    with pytest.raises(NotImplementedError):
        await llm.generate([Message(role="user", content="hi")])
    with pytest.raises(NotImplementedError):
        _ = llm.name

    class _BareDM(DecisionModel):
        async def classify(self, *, state, question, labels):
            return await super().classify(state=state, question=question, labels=labels)

        async def score(self, *, state, items, question):
            return await super().score(state=state, items=items, question=question)

        @property
        def name(self) -> str:
            return super().name

        async def health_check(self) -> bool:
            return await super().health_check()

    dm = _BareDM()
    with pytest.raises(NotImplementedError):
        await dm.classify(state="s", question="q", labels=["a"])
    with pytest.raises(NotImplementedError):
        await dm.score(state="s", items=["i"], question="q")
    with pytest.raises(NotImplementedError):
        _ = dm.name
    with pytest.raises(NotImplementedError):
        await dm.health_check()


# ---------------------------------------------------------------------------
# providers/decision_fallback.py & providers/mock_provider.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_decision_fallback_and_mock_provider():
    mock_llm = MockProvider(responses=["not-json"])
    assert mock_llm.name == "mock:mock-model"
    mock_llm.set_responses([])
    assert len(mock_llm._responses) == 1
    mock_llm.set_responses(
        [
            LLMResponse(
                text='[{"index": 0, "score": 0.9}, {"index": 99, "score": 0.1}]', tool_calls=[], stop_reason="stop"
            )
        ]
    )
    mock_llm.add_response("extra")

    llm_dm = LLMBackedDecisionModel(mock_llm)
    assert llm_dm.name == "llm_fallback:mock:mock-model"
    assert await llm_dm.health_check() is True

    sr = await llm_dm.score(state="s", items=["item a", "item b"], question="q")
    assert sr.scores == [0.9, 0.5]

    # Invalid JSON/schema path in score() (KeyError on entry["index"])
    mock_llm.set_responses(['[{"bad": 1}]'])
    sr_bad = await llm_dm.score(state="s", items=["only one"], question="q")
    assert sr_bad.scores == [0.5]

    # HeuristicDecisionModel
    heur = HeuristicDecisionModel()
    assert heur.name == "heuristic"
    assert await heur.health_check() is True
    cr = await heur.classify(state="s", question="q", labels=["x", "y"])
    assert cr.label == "x"
    assert cr.confidence == 0.5
    hs = await heur.score(state="s", items=["", "alpha beta"], question="alpha")
    assert hs.scores[0] == 0.5
    assert hs.scores[1] == 0.5


# ---------------------------------------------------------------------------
# providers/groq_provider.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_groq_provider_branches(monkeypatch):
    # ImportError branch
    monkeypatch.setitem(sys.modules, "groq", None)
    with pytest.raises(RuntimeError, match="groq package not installed"):
        GroqProvider(api_key="k", model="qwen-32b")
    monkeypatch.delitem(sys.modules, "groq", raising=False)

    # Normal init with api_base + mocked AsyncGroq
    fake_client = MagicMock()
    fake_client.models = MagicMock()
    fake_client.models.list = AsyncMock(side_effect=ConnectionError("network down"))

    fake_groq_mod = ModuleType("groq")
    fake_groq_mod.AsyncGroq = MagicMock(return_value=fake_client)
    monkeypatch.setitem(sys.modules, "groq", fake_groq_mod)

    provider = GroqProvider(api_key="k", model="qwen/qwen3-32b", api_base="https://api.groq.custom")
    with pytest.raises(RuntimeError, match="Failed to query Groq model availability"):
        await provider.validate_model_availability()

    # _to_groq_messages and _to_groq_tools
    msgs = [
        Message(role="user", content="hi"),
        Message(role="tool", content="res", tool_call_id="call_1"),
    ]
    tools = [ToolSpec(name="search", description="desc", input_schema={"type": "object"})]
    groq_msgs = provider._to_groq_messages(msgs, system="sys")
    assert groq_msgs[0] == {"role": "system", "content": "sys"}
    assert groq_msgs[2] == {"role": "tool", "tool_call_id": "call_1", "content": "res"}
    assert provider._to_groq_tools(tools)[0]["function"]["name"] == "search"

    # Retry on json_validate_failed + qwen clamp + finish_reason=length + tool_calls
    tc = SimpleNamespace(id="tc_1", function=SimpleNamespace(name="search", arguments='{"q": "test"}'))
    ok_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[tc]), finish_reason="length")],
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=900),
    )
    fake_client.chat = MagicMock()
    fake_client.chat.completions = MagicMock()
    fake_client.chat.completions.create = AsyncMock(
        side_effect=[RuntimeError("json_validate_failed: bad schema"), ok_resp]
    )

    resp = await provider.generate(
        msgs,
        system="sys",
        tools=tools,
        max_tokens=2000,
        response_format={"type": "json_object"},
    )
    assert resp.text == "ok"
    assert resp.tool_calls[0].arguments == {"q": "test"}
    # Confirm first call clamped qwen max_tokens to 900
    assert fake_client.chat.completions.create.call_args_list[0].kwargs["max_tokens"] == 900

    # Non-json_validate_failed exception re-raised
    fake_client.chat.completions.create = AsyncMock(side_effect=RuntimeError("rate_limit"))
    with pytest.raises(RuntimeError, match="rate_limit"):
        await provider.generate(msgs, response_format={"type": "json_object"})


# ---------------------------------------------------------------------------
# providers/openai_provider.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openai_provider_full(monkeypatch):
    provider = OpenAIProvider(api_key="oa-key", model="gpt-4o-mini", api_base="https://api.example.com/v1/")
    assert provider.name == "openai:gpt-4o-mini"
    assert provider.supports_structured_output is True

    msgs = [
        Message(role="user", content="hello"),
        Message(role="tool", content="tool out", tool_call_id="c1"),
    ]
    tools = [ToolSpec(name="calc", description="math", input_schema={"type": "object"})]
    assert provider._to_openai_tools(None) is None

    captured: dict = {}

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, *, json, headers):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "content": "result",
                                "tool_calls": [
                                    {"id": "id1", "function": {"name": "calc", "arguments": '{"x": 1}'}},
                                    {"id": "id2", "function": {"name": "calc", "arguments": "{bad-json"}},
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 22},
                },
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    resp = await provider.generate(
        msgs,
        system="sys",
        tools=tools,
        max_tokens=128,
        temperature=0.5,
        response_format={"type": "json_object"},
    )
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert resp.text == "result"
    assert resp.tool_calls[0].arguments == {"x": 1}
    assert resp.tool_calls[1].arguments == {}
    assert resp.usage_input_tokens == 11
    assert resp.usage_output_tokens == 22


# ---------------------------------------------------------------------------
# providers/jev_provider.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jev_provider_all_paths():
    with pytest.raises(DecisionModelUnavailable):
        JevDecisionModel(api_key="", api_base="https://jevai.org")

    # Test _resolve_endpoint variants
    for base, expected in [
        ("https://openrouter.ai/api/alpha/decisions", "https://openrouter.ai/api/alpha/decisions"),
        ("https://openrouter.ai/api/alpha", "https://openrouter.ai/api/alpha/decisions"),
        ("https://openrouter.ai/api", "https://openrouter.ai/api/alpha/decisions"),
        ("https://openrouter.ai", "https://openrouter.ai/api/alpha/decisions"),
        ("https://jevai.org/api/v1", "/decisions"),
        ("https://jevai.org", "/api/v1/decisions"),
        ("https://custom.local/v1", "/systemone"),
        ("https://custom.local", "/v1/systemone"),
    ]:
        m = JevDecisionModel(api_key="k", api_base=base)
        assert m._resolve_endpoint() == expected
        await m.aclose()

    jev = JevDecisionModel(api_key="k", api_base="https://openrouter.ai/api/alpha")
    assert jev.name == "jev"

    # _extract_answers
    with pytest.raises(DecisionModelUnavailable, match="error code 42"):
        jev._extract_answers({"code": 42, "message": "oops"})
    assert jev._extract_answers({"data": {"answers": {"q1": {"choice": "A"}}}}) == {"q1": {"choice": "A"}}
    assert jev._extract_answers({"raw": 1}) == {"raw": 1}

    # _parse_probabilities
    assert jev._parse_probabilities("not-dict") == {}
    assert jev._parse_probabilities({"probabilities": {"a": "0.8", "b": "bad"}}) == {"a": 0.8}
    assert jev._parse_probabilities(
        {"probabilities": [{"value": "x", "probability": "0.7"}, {"value": "y", "probability": "bad"}]}
    ) == {"x": 0.7}
    assert jev._parse_probabilities({"probabilities": 123}) == {}

    # health_check across openrouter, jevai, custom, and error
    jev._client = MagicMock()
    jev._client.aclose = AsyncMock()
    jev._client.get = AsyncMock(return_value=httpx.Response(200))
    assert await jev.health_check() is True
    jev._client.get = AsyncMock(side_effect=httpx.ConnectError("down"))
    assert await jev.health_check() is False

    jev_direct = JevDecisionModel(api_key="k", api_base="https://jevai.org")
    jev_direct._client = MagicMock()
    jev_direct._client.aclose = AsyncMock()
    jev_direct._client.get = AsyncMock(return_value=httpx.Response(405))
    assert await jev_direct.health_check() is True
    await jev_direct.aclose()

    custom = JevDecisionModel(api_key="k", api_base="https://custom.local/v1")
    custom._client = MagicMock()
    custom._client.aclose = AsyncMock()
    custom._client.get = AsyncMock(return_value=httpx.Response(200))
    assert await custom.health_check() is True
    await custom.aclose()

    # classify errors & fallback label picking
    with pytest.raises(DecisionModelUnavailable, match="No labels"):
        await jev.classify(state="s", question="q", labels=[])

    jev._client.post = AsyncMock(side_effect=httpx.ConnectError("timeout"))
    with pytest.raises(DecisionModelUnavailable, match="Jev classify call failed"):
        await jev.classify(state="s", question="q", labels=["A", "B"])

    jev._client.post = AsyncMock(
        return_value=httpx.Response(
            200,
            json={"answers": {"q1": {"probabilities": {"B": 0.9, "A": 0.1}}}},
            request=httpx.Request("POST", "https://openrouter.ai/api/alpha/decisions"),
        )
    )
    cr = await jev.classify(state="s", question="q", labels=["A", "B"])
    assert cr.label == "B"
    assert cr.confidence == 0.9

    # score empty, HTTPError, and invalid score fallback
    assert (await jev.score(state="s", items=[], question="q")).scores == []
    jev._client.post = AsyncMock(side_effect=httpx.ConnectError("timeout"))
    with pytest.raises(DecisionModelUnavailable, match="Jev score call failed"):
        await jev.score(state="s", items=["item1"], question="q")

    jev._client.post = AsyncMock(
        return_value=httpx.Response(
            200,
            json={"answers": {"item_0": {"score": "not-a-float"}}},
            request=httpx.Request("POST", "https://openrouter.ai/api/alpha/decisions"),
        )
    )
    sr = await jev.score(state="s", items=["item1"], question="q")
    assert sr.scores == [0.5]
    await jev.aclose()


# ---------------------------------------------------------------------------
# providers/registry.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_provider_registry_and_safe_decision_model():
    settings = get_settings()
    with pytest.raises(ValueError, match="Unknown LLM_PROVIDER"):
        get_llm_provider(settings, provider="nonexistent")

    # SafeDecisionModel fallback chain
    primary = MagicMock()
    primary.name = "primary"
    primary.classify = AsyncMock(side_effect=DecisionModelUnavailable("down"))
    primary.score = AsyncMock(side_effect=RuntimeError("malformed"))

    failing_llm = MagicMock()
    failing_llm.name = "fail-llm"
    failing_llm.generate = AsyncMock(side_effect=RuntimeError("llm down"))

    safe = SafeDecisionModel(primary=primary, llm_fallback=failing_llm)
    assert safe.name == "safe(primary)"
    assert await safe.health_check() is True

    cr = await safe.classify(state="s", question="q", labels=["L1", "L2"])
    assert cr.label == "L1"

    sr = await safe.score(state="s", items=["alpha"], question="alpha")
    assert sr.scores == [1.0]

    # Unexpected exception in primary.classify + primary.score success + DMUnavailable in score
    primary.classify = AsyncMock(side_effect=ValueError("weird"))
    cr2 = await safe.classify(state="s", question="q", labels=["L1"])
    assert cr2.label == "L1"

    primary.score = AsyncMock(return_value=ScoreResult(scores=[0.77]))
    assert (await safe.score(state="s", items=["x"], question="q")).scores == [0.77]

    primary.score = AsyncMock(side_effect=DecisionModelUnavailable("down"))
    sr2 = await safe.score(state="s", items=["x"], question="q")
    assert sr2.scores == [0.0]

    # get_decision_model enabled with jev (missing key -> fallback only), and unknown provider
    s_jev = replace(settings, decision_model=replace(settings.decision_model, enabled=True, provider="jev", api_key=""))
    dm1 = get_decision_model(s_jev, MockProvider())
    assert dm1.name == "safe(none)"

    s_jev_key = replace(
        settings, decision_model=replace(settings.decision_model, enabled=True, provider="jev", api_key="secret")
    )
    dm2 = get_decision_model(s_jev_key, MockProvider())
    assert dm2.name == "safe(jev)"
    if dm2._primary is not None:
        await dm2._primary.aclose()

    s_unk = replace(settings, decision_model=replace(settings.decision_model, enabled=True, provider="other"))
    dm3 = get_decision_model(s_unk, MockProvider())
    assert dm3.name == "safe(none)"


# ---------------------------------------------------------------------------
# embeddings/*
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_embeddings_base_cloudflare_fastembed_hf_registry(monkeypatch):
    # embeddings/base.py abstract super calls
    class _BareEmb(EmbeddingProvider):
        async def embed(self, texts):
            return await super().embed(texts)

        @property
        def dimension(self) -> int:
            return super().dimension

        @property
        def model_name(self) -> str:
            return super().model_name

    bare = _BareEmb()
    with pytest.raises(NotImplementedError):
        await bare.embed(["a"])
    with pytest.raises(NotImplementedError):
        _ = bare.dimension
    with pytest.raises(NotImplementedError):
        _ = bare.model_name

    # cloudflare_provider.py line 80: 1D vector return
    cf = CloudflareEmbeddingProvider(account_id="acc", api_token="tok", model="@cf/baai/bge", expected_dimension=3)
    cf._client = MagicMock()
    cf._client.aclose = AsyncMock()
    cf._client.post = AsyncMock(
        return_value=httpx.Response(
            200,
            json={"success": True, "result": {"data": [0.1, 0.2, 0.3]}},
            request=httpx.Request("POST", "https://api.cloudflare.com"),
        )
    )
    vecs = await cf.embed(["hello"])
    assert vecs == [[0.1, 0.2, 0.3]]
    await cf.aclose()

    # fastembed_provider.py (mock fastembed module)
    class _FakeVec:
        def __init__(self, vals):
            self._vals = vals

        def tolist(self):
            return list(self._vals)

    class _FakeTextEmbedding:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def embed(self, texts, batch_size=32):
            return [_FakeVec([0.1, 0.2, 0.3]) for _ in texts]

    fake_fe_mod = ModuleType("fastembed")
    fake_fe_mod.TextEmbedding = _FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", fake_fe_mod)

    from embeddings.fastembed_provider import FastEmbedProvider

    fe = FastEmbedProvider(model_name="BAAI/bge-small-en-v1.5", expected_dimension=3, batch_size=2)
    assert fe.dimension == 3
    assert fe.model_name == "fastembed:BAAI/bge-small-en-v1.5"
    assert await fe.embed([]) == []
    assert await fe.embed(["a", "b"]) == [[0.1, 0.2, 0.3], [0.1, 0.2, 0.3]]

    # huggingface_provider.py (including ImportError branch on numpy via reload)
    orig_import = builtins.__import__

    def _no_numpy_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "numpy":
            raise ImportError("no numpy")
        return orig_import(name, globals, locals, fromlist, level)

    import embeddings.huggingface_provider as hf_mod

    spec = importlib.util.spec_from_file_location("embeddings._without_numpy", hf_mod.__file__)
    assert spec is not None and spec.loader is not None
    isolated_hf = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as m:
        m.setattr(builtins, "__import__", _no_numpy_import)
        spec.loader.exec_module(isolated_hf)
    assert isolated_hf.np is None

    with pytest.raises(RuntimeError, match="EMBEDDING_API_KEY"):
        HuggingFaceEmbeddingProvider(
            api_key="", api_base="https://router.huggingface.co", model="m", expected_dimension=2
        )

    hf = HuggingFaceEmbeddingProvider(
        api_key="hf-tok",
        api_base="https://router.huggingface.co/hf-inference/models",
        model="BAAI/bge",
        expected_dimension=2,
        batch_size=2,
    )
    assert hf.dimension == 2
    assert hf.model_name == "huggingface:BAAI/bge"
    await hf._client.aclose()
    hf._client = MagicMock()
    hf._client.base_url = httpx.URL("https://router.huggingface.co/hf-inference/models")
    hf._client.post = AsyncMock(
        return_value=httpx.Response(
            200,
            json=[
                [[1.0, 3.0], [3.0, 5.0]],  # 3D -> mean pooled [2.0, 4.0]
                [0.5, 0.6],  # 2D -> [0.5, 0.6]
            ],
            request=httpx.Request("POST", "https://router.huggingface.co"),
        )
    )
    hf_vecs = await hf.embed(["t1", "t2"])
    assert hf_vecs == [[2.0, 4.0], [0.5, 0.6]]

    # embeddings/registry.py
    settings = get_settings()
    s_hf = replace(
        settings, embedding=replace(settings.embedding, provider="huggingface", api_key="k", api_base="https://x")
    )
    p_hf = get_embedding_provider(s_hf)
    assert p_hf.model_name.startswith("huggingface:")
    await p_hf._client.aclose()

    s_fe = replace(settings, embedding=replace(settings.embedding, provider="local"))
    p_fe = get_embedding_provider(s_fe)
    assert p_fe.model_name.startswith("fastembed:")

    s_bad = replace(settings, embedding=replace(settings.embedding, provider="unknown"))
    with pytest.raises(ValueError, match="Unknown EMBEDDING_PROVIDER"):
        get_embedding_provider(s_bad)
