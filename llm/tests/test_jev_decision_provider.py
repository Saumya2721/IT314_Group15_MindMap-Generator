import json
from unittest.mock import Mock

import httpx
import pytest
from providers.decision_model import DecisionModelUnavailable
from providers.jev_provider import JevDecisionModel


@pytest.fixture
def decision_responses(monkeypatch):
    def configure(*responses):
        real_client = httpx.AsyncClient
        requests = Mock(side_effect=responses)
        transport = httpx.MockTransport(requests)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))
        return requests

    return configure


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "endpoint", "health_endpoint", "health_status"),
    [
        ("https://api.jevai.org/api/v1", "/api/v1/decisions", "/api/v1/decisions", 405),
        ("https://jevai.org", "/api/v1/decisions", "/api/v1/decisions", 200),
        ("https://provider.example.org/v1", "/v1/systemone", "/v1/models", 200),
        ("https://provider.example.org", "/v1/systemone", "/v1/models", 200),
    ],
)
async def test_decision_and_health_requests_follow_the_configured_api_prefix(
    decision_responses,
    base_url,
    endpoint,
    health_endpoint,
    health_status,
):
    requests = decision_responses(
        httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "answers": {
                        "q1": {"decision": "public", "probabilities": {"public": 0.75, "internal": 0.25}},
                    }
                },
            },
        ),
        httpx.Response(health_status),
    )
    provider = JevDecisionModel("test-key", base_url)
    try:
        result = await provider.classify(state="Public article", question="Audience?", labels=["public", "internal"])
        assert await provider.health_check()
    finally:
        await provider.aclose()

    post, health = [call.args[0] for call in requests.call_args_list]
    assert post.url.path == endpoint
    assert health.url.path == health_endpoint
    assert post.headers["Authorization"] == "Bearer test-key"
    assert json.loads(post.content)["questions"]["q1"]["criteria"] == {"public": "public", "internal": "internal"}
    assert provider.name == "jev"
    assert result.label == "public"
    assert result.confidence == 0.75


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "label", "confidence"),
    [
        ({"answers": {"q1": {"probabilities": {"first": 0.3, "second": 0.7}}}}, "second", 0.7),
        ({"data": {"q1": {}}}, "first", 1.0),
        ({"choice": "second", "confidence": 0.8}, "second", 0.8),
        ([], "first", 1.0),
    ],
)
async def test_classification_falls_back_to_probabilities_or_the_first_choice(
    decision_responses,
    response,
    label,
    confidence,
):
    decision_responses(httpx.Response(200, json=response))
    provider = JevDecisionModel("test-key", "https://provider.example.org")
    try:
        result = await provider.classify(state="text", question="Rank", labels=["first", "second"])
    finally:
        await provider.aclose()
    assert (result.label, result.confidence) == (label, confidence)


@pytest.mark.asyncio
async def test_scores_use_neutral_defaults_for_invalid_or_missing_provider_values(decision_responses):
    requests = decision_responses(
        httpx.Response(
            200,
            json={
                "answers": {
                    "item_0": {"score": "0.75"},
                    "item_1": {"score": "unknown"},
                    "item_2": 7,
                }
            },
        )
    )
    provider = JevDecisionModel("test-key", "https://provider.example.org")
    try:
        assert (await provider.score(state="A", items=[], question="Rank")).scores == []
        requests.assert_not_called()
        result = await provider.score(state="A", items=["a", "b", "c", "d"], question="Rank")
    finally:
        await provider.aclose()
    assert result.scores == [0.75, 0.5, 0.5, 0.5]
    request = requests.call_args.args[0]
    questions = json.loads(request.content)["questions"]
    assert questions["item_0"]["type"] == "score"
    assert questions["item_3"]["instructions"].endswith("Item to score: d")


@pytest.mark.asyncio
async def test_decision_provider_translates_upstream_and_api_errors(decision_responses):
    with pytest.raises(DecisionModelUnavailable, match="TYPESAFE_API_KEY"):
        JevDecisionModel("", "https://provider.example.org")
    decision_responses(
        httpx.Response(200, json={"code": 10, "message": "invalid decision"}),
        httpx.Response(503),
        httpx.Response(429),
        httpx.ConnectError("offline"),
    )
    provider = JevDecisionModel("test-key", "https://provider.example.org")
    try:
        with pytest.raises(DecisionModelUnavailable, match="error code 10"):
            await provider.classify(state="A", question="Rank", labels=["a"])
        with pytest.raises(DecisionModelUnavailable, match="classify call failed"):
            await provider.classify(state="A", question="Rank", labels=["a"])
        with pytest.raises(DecisionModelUnavailable, match="score call failed"):
            await provider.score(state="A", items=["a"], question="Rank")
        assert await provider.health_check() is False
    finally:
        await provider.aclose()
