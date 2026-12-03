from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from memory.callback_handler import MemoryCallbackHandler
from memory.schemas import CallbackPayload, TokenBudget
from memory.service import MemoryService
from memory.summarizer import RollingSummarizer
from memory.token_budget import TokenBudgetManager


@pytest.mark.asyncio
async def test_context_keeps_only_the_most_recent_messages_without_summarizing():
    service = MemoryService()
    messages = [{"role": "user", "content": text} for text in ("old", "recent", "latest")]

    context = await service.build_context("map-1", messages, existing_summary="Prior topics", window_size=2)

    assert [message.content for message in context.messages] == ["recent", "latest"]
    assert context.summary == "Prior topics"
    assert len(messages) == 3
    assert "user: latest" in service.format_context_for_llm(context)
    assert "user: old" not in service.format_context_for_llm(context)


def test_token_budget_includes_summary_and_preserves_response_capacity():
    budget = TokenBudget(max_total_tokens=20, reserved_for_response=10)
    manager = TokenBudgetManager(budget)
    messages = [{"role": "user", "content": "four"}]
    assert manager.fits_in_budget(messages, "0123456789abcdef")
    assert not manager.fits_in_budget(messages, "0123456789abcdefghij")


@pytest.mark.asyncio
async def test_summary_fallback_handles_provider_errors_and_missing_user_messages():
    summarizer = RollingSummarizer()
    messages = [{"role": "assistant", "content": "Welcome"}]
    assert await summarizer.generate_summary(messages) == "Topics discussed: (no user messages found)"

    provider = SimpleNamespace(generate=AsyncMock(side_effect=TimeoutError("model unavailable")))
    messages.append({"role": "user", "content": "Explain the graph"})

    summary = await summarizer.generate_summary(messages, "Previous map", provider)

    assert summary == "Topics discussed: Explain the graph"
    request = provider.generate.await_args.args[0][0]
    assert "Previous map" in request.content
    assert "Explain the graph" in request.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("details", "outcome"),
    [
        ({"map_id": ""}, {"status": "error", "detail": "Invalid map_id"}),
        ({"job_id": ""}, {"status": "error", "detail": "Invalid job_id"}),
        ({"status": "pending"}, {"status": "unknown_status", "map_id": "map-1"}),
        (
            {"status": "failed", "error": "timeout"},
            {
                "status": "acknowledged",
                "map_id": "map-1",
                "job_id": "job-1",
                "action": "failure_logged",
                "error": "timeout",
            },
        ),
    ],
)
async def test_memory_service_handles_incomplete_job_callbacks(details, outcome):
    payload_fields = {"map_id": "map-1", "job_id": "job-1", "status": "completed"}
    payload = CallbackPayload(**(payload_fields | details))
    assert await MemoryService().handle_job_callback(payload) == outcome


@pytest.mark.asyncio
async def test_completed_summary_can_be_retrieved_and_cleared(monkeypatch):
    monkeypatch.setattr(MemoryCallbackHandler, "_summary_cache", {})
    service = MemoryService()
    payload = CallbackPayload(map_id="map-1", job_id="job-1", status="completed", summary="Stored summary")

    result = await service.handle_job_callback(payload)

    assert result["action"] == "summary_stored"
    assert service.get_summary("map-1") == "Stored summary"
    assert service.get_summary("another-map") is None
    service.callback_handler.clear_summary("map-1")
    assert service.get_summary("map-1") is None
