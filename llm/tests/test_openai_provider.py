import json

import httpx
import pytest
from providers.base import Message, ToolSpec
from providers.openai_provider import OpenAIProvider


@pytest.fixture
def mock_chat_completion(monkeypatch):
    def configure(response):
        requests = []

        def respond(request):
            requests.append(request)
            return response

        client_type = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs))
        return requests

    return configure


@pytest.mark.asyncio
async def test_openai_adapter_sends_system_and_tool_messages_and_decodes_tool_calls(mock_chat_completion):
    response = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [
                        {"id": "one", "function": {"name": "lookup", "arguments": '{"query":"trees"}'}},
                        {"id": "two", "function": {"name": "lookup", "arguments": "invalid JSON"}},
                        {"id": "three", "function": {"name": "lookup", "arguments": {"query": "graphs"}}},
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 25, "completion_tokens": 10},
    }
    requests = mock_chat_completion(httpx.Response(200, json=response))
    provider = OpenAIProvider(
        api_key="fake-key",
        model="test-model",
        api_base="https://inference.example.org/v1/",
        timeout_s=6,
    )
    tool = ToolSpec(name="lookup", description="Retrieve sources", input_schema={"type": "object"})
    formatting = {"type": "json_object"}

    result = await provider.generate(
        [
            Message(role="user", content="Compare sources"),
            Message(role="tool", content="Prior source", tool_call_id="prior"),
        ],
        system="Return structured results",
        tools=[tool],
        response_format=formatting,
        temperature=0,
        max_tokens=100,
    )

    assert provider.name == "openai:test-model"
    assert provider.supports_structured_output
    (request,) = requests
    assert str(request.url) == "https://inference.example.org/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer fake-key"
    assert request.extensions["timeout"]["read"] == 6
    assert json.loads(request.content) == {
        "model": "test-model",
        "temperature": 0,
        "max_tokens": 100,
        "response_format": formatting,
        "messages": [
            {"role": "system", "content": "Return structured results"},
            {"role": "user", "content": "Compare sources"},
            {"role": "tool", "content": "Prior source", "tool_call_id": "prior"},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "lookup",
                    "description": "Retrieve sources",
                    "parameters": {"type": "object"},
                },
            }
        ],
    }
    assert result.text is None
    assert result.stop_reason == "tool_calls"
    assert (result.usage_input_tokens, result.usage_output_tokens) == (25, 10)
    assert [(call.call_id, call.name, call.arguments) for call in result.tool_calls] == [
        ("one", "lookup", {"query": "trees"}),
        ("two", "lookup", {}),
        ("three", "lookup", {"query": "graphs"}),
    ]


@pytest.mark.asyncio
async def test_openai_adapter_uses_default_options_without_tools_or_structured_output(mock_chat_completion):
    response = {"choices": [{"message": {"content": "Trees are connected graphs"}, "finish_reason": "stop"}]}
    requests = mock_chat_completion(httpx.Response(200, json=response))
    provider = OpenAIProvider(api_key="fake-key", model="test-model", default_temperature=0.5, default_max_tokens=700)

    result = await provider.generate([Message(role="user", content="What is a tree?")])

    assert result.text == "Trees are connected graphs"
    assert result.tool_calls == []
    assert result.usage_input_tokens is None
    (request,) = requests
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert json.loads(request.content) == {
        "model": "test-model",
        "messages": [{"role": "user", "content": "What is a tree?"}],
        "max_tokens": 700,
        "temperature": 0.5,
    }


@pytest.mark.asyncio
async def test_openai_adapter_reports_upstream_http_failures(mock_chat_completion):
    mock_chat_completion(httpx.Response(429))
    provider = OpenAIProvider(api_key="fake-key", model="test-model")

    with pytest.raises(httpx.HTTPStatusError) as error:
        await provider.generate([Message(role="user", content="Explain graphs")])

    assert error.value.response.status_code == 429
