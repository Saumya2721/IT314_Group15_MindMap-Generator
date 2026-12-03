"""Exercise provider dispatch and real decision fallbacks without network access."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from config import DecisionModelConfig, Settings
from providers import jev_provider
from providers.decision_fallback import HeuristicDecisionModel, LLMBackedDecisionModel
from providers.decision_model import ClassifyResult, DecisionModelUnavailable, ScoreResult
from providers.registry import SafeDecisionModel, get_decision_model, get_llm_provider


def test_registry_rejects_an_unknown_generation_provider():
    with pytest.raises(ValueError, match="Unknown LLM_PROVIDER='unregistered'"):
        get_llm_provider(Settings(), "  Unregistered  ")


@pytest.mark.parametrize(
    ("provider", "enabled", "key", "name"),
    [
        ("jev", True, "fixture", "safe(jev)"),
        ("jev", True, "", "safe(none)"),
        ("not-registered", True, "fixture", "safe(none)"),
        ("jev", False, "fixture", "safe(none)"),
    ],
)
@pytest.mark.asyncio
async def test_registry_builds_or_gracefully_skips_the_primary_model(monkeypatch, provider, enabled, key, name):
    client = Mock()
    monkeypatch.setattr(jev_provider, "httpx", SimpleNamespace(AsyncClient=client))
    settings = Settings(decision_model=DecisionModelConfig(enabled=enabled, provider=provider, api_key=key))
    decision = get_decision_model(settings, llm_fallback=get_llm_provider(settings, "mock"))
    assert decision.name == name
    assert await decision.health_check()
    assert client.call_count == (1 if name == "safe(jev)" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "unavailable", "malformed", "offline"])
async def test_safe_model_runs_primary_llm_and_heuristic_layers(outcome):
    primary = SimpleNamespace(
        name="primary",
        classify=AsyncMock(return_value=ClassifyResult("no", 0.87)),
        score=AsyncMock(return_value=ScoreResult([0.87, 0.11])),
    )
    llm = SimpleNamespace(
        name="fixture-generation",
        generate=AsyncMock(
            side_effect=[
                SimpleNamespace(text="yes"),
                SimpleNamespace(text='[{"index": 1, "score": 0.7}]'),
            ]
        ),
    )
    if outcome in ("unavailable", "offline"):
        primary.classify.side_effect = DecisionModelUnavailable("primary unavailable")
        primary.score.side_effect = DecisionModelUnavailable("primary unavailable")
    elif outcome == "malformed":
        primary.classify.side_effect = ValueError("invalid label")
        primary.score.side_effect = ValueError("invalid score")
    if outcome == "offline":
        llm.generate.side_effect = OSError("LLM offline")
    model = SafeDecisionModel(primary=primary, llm_fallback=llm)
    labels = ["yes", "no"]
    question = "forest"
    items = ["growing trees", "forest"]
    classified = await model.classify(state="habitat", question=question, labels=labels)
    scored = await model.score(state="habitat", question=question, items=items)
    primary.classify.assert_awaited_once_with(state="habitat", question=question, labels=labels)
    primary.score.assert_awaited_once_with(state="habitat", question=question, items=items)
    if outcome == "success":
        assert (classified.label, scored.scores) == ("no", [0.87, 0.11])
        llm.generate.assert_not_awaited()
    elif outcome == "offline":
        assert (classified.label, scored.scores) == ("yes", [0.0, 1.0])
        assert llm.generate.await_count == 2
    else:
        assert (classified.label, scored.scores) == ("yes", [0.5, 0.7])
        assert llm.generate.await_count == 2


@pytest.mark.asyncio
async def test_fallback_scores_invalid_payloads_neutrally_and_preserves_item_order():
    llm = SimpleNamespace(
        name="fixture",
        generate=AsyncMock(
            side_effect=[
                SimpleNamespace(text="unrelated"),
                SimpleNamespace(text='[{"index": 1}, {"index": 0, "score": 0.8}]'),
                SimpleNamespace(text='prefix [{"index": -1, "score": 1}, {"index": 0, "score": 0.7}] suffix'),
            ]
        ),
    )
    model = LLMBackedDecisionModel(llm)
    assert model.name == "llm_fallback:fixture"
    assert await model.health_check()
    classified = await model.classify(state="", question="Go?", labels=["yes", "no"])
    assert classified.label == "yes"
    assert classified.label_probabilities == {"yes": 1.0, "no": 0.0}
    assert (await model.score(state="", items=["a", "b"], question="A?")).scores == [0.5, 0.5]
    assert (await model.score(state="", items=["a", "b"], question="A?")).scores == [0.7, 0.5]
    local = HeuristicDecisionModel()
    assert local.name == "heuristic"
    assert await local.health_check()
    assert (await local.score(state="", items=["", "rain forest"], question="forest")).scores == [0.5, 0.5]
    assert (await local.score(state="", items=["forest"], question="")).scores == [0.5]
