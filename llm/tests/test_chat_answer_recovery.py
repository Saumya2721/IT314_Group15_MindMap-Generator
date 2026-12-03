from unittest.mock import AsyncMock

import pytest
from chat import qa
from providers.base import LLMResponse, ToolCall
from research.models import ResearchSource

from tests.test_chat_agent import _make_deps, _make_request


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["research", "empty_recovery", "empty_twice", "model_error", "small_talk_error"])
async def test_answer_recovery_after_dependency_failure(
    fake_llm, fake_decision_model, fake_embedding_provider, fake_vector_store, fake_callback, monkeypatch, case
):
    deps = _make_deps(fake_llm, fake_decision_model, fake_embedding_provider, fake_vector_store, fake_callback)
    request = _make_request("How do light reactions supply energy?")
    monkeypatch.setattr(qa, "retrieve_context", AsyncMock(side_effect=RuntimeError("index offline")))
    monkeypatch.setattr(qa, "rerank_context", AsyncMock(side_effect=RuntimeError("reranker offline")))
    monkeypatch.setattr(qa, "should_conduct_research", AsyncMock(return_value=False))
    monkeypatch.setattr(qa, "get_model_context_window", lambda *args, **kwargs: 120000)
    source = ResearchSource(
        content="ATP stores energy", source_title="Energy", source_url="https://example.org/energy", tool="wikipedia"
    )
    research = AsyncMock(return_value=([source], [source.source_url], []))
    monkeypatch.setattr(qa, "invoke_chat_research", research)
    generate = AsyncMock()
    monkeypatch.setattr(deps.llm, "generate", generate)
    if case == "research":
        generate.side_effect = [
            LLMResponse(
                text=None, tool_calls=[ToolCall(name="research_topic", arguments={"query": "ATP"}, call_id="lookup")]
            ),
            LLMResponse(text="ATP stores energy"),
        ]
    elif case in ("model_error", "small_talk_error"):
        generate.side_effect = RuntimeError("model offline")
    else:
        generate.side_effect = [
            LLMResponse(text=""),
            LLMResponse(text="Light is absorbed" if case == "empty_recovery" else ""),
        ]
    if case == "small_talk_error":
        response = await qa.handle_small_talk(deps=deps, request=request)
        assert response.answer.startswith("Hello!")
        return
    response = await qa.answer_question(deps=deps, request=request)
    if case == "research":
        assert response.source_refs == [source.source_url] and response.answer == "ATP stores energy"
        assert research.await_args.kwargs["query"] == "ATP"
        assert source.content in generate.await_args.args[0][0].content
    elif case == "model_error":
        assert "try again" in response.answer
    else:
        assert generate.await_args.kwargs["tools"] is None
        if case == "empty_twice":
            assert "please rephrase" in response.answer.lower()
        else:
            assert response.answer == "Light is absorbed"
