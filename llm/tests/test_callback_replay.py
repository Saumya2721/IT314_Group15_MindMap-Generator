import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from arq import Retry
from callback import client as callbacks
from callback.client import CallbackAlreadySent, JobCallbackClient, NullCallbackClient, replay_terminal_callback


@pytest.fixture
def callback_transport(monkeypatch):
    def configure(*results):
        client_type = httpx.AsyncClient
        requests = Mock(side_effect=results)
        transport = httpx.MockTransport(requests)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs))
        monkeypatch.setattr(callbacks.asyncio, "sleep", AsyncMock())
        return requests

    return configure


@pytest.mark.asyncio
async def test_preflight_status_handles_receipts_http_failures_and_transport_errors(callback_transport):
    requests = callback_transport(
        httpx.Response(200, json={"already_terminal": True, "status": "completed"}),
        httpx.Response(503),
        httpx.ConnectError("offline"),
    )
    job_id = uuid4()
    client = JobCallbackClient(job_id=job_id, base_url="https://api.example.org/", token="test-token")
    try:
        assert await client.check_status() == {"already_terminal": True, "status": "completed"}
        assert await client.check_status() == {}
        assert await client.check_status() == {}
    finally:
        await client.aclose()
    assert [call.args[0].url.path for call in requests.call_args_list] == [f"/internal/jobs/{job_id}"] * 3
    assert requests.call_args.args[0].headers["Authorization"] == "Bearer test-token"


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_chat_callbacks_serialize_result_metadata_and_send_one_terminal_receipt(callback_transport, failed):
    requests = callback_transport(httpx.Response(204))
    job_id, map_id, node_id = uuid4(), uuid4(), uuid4()
    client = JobCallbackClient(job_id=job_id, base_url="https://api.example.org", token="test-token")
    try:
        if failed:
            result = await client.fail_chat(map_id=map_id, error="Generation timed out")
        else:
            result = await client.complete_chat(
                map_id=map_id,
                assistant_message="Updated",
                summary="New outline",
                cited_node_ids=[node_id],
                source_refs=["https://example.org/source"],
            )
        with pytest.raises(CallbackAlreadySent):
            await client.fail_chat(map_id=map_id, error="Duplicate result")
    finally:
        await client.aclose()
    (request,) = requests.call_args.args
    payload = json.loads(request.content)
    assert requests.call_count == 1
    assert request.url.path == f"/internal/chat/{job_id}/complete"
    assert payload["map_id"] == str(map_id)
    assert payload["job_id"] == str(job_id)
    assert result == {"status": "failed" if failed else "completed"}
    if failed:
        assert payload["error"] == "Generation timed out"
        assert payload["assistant_message"] == ""
    else:
        assert payload["assistant_message"] == "Updated"
        assert payload["summary"] == "New outline"
        assert payload["cited_node_ids"] == [str(node_id)]
        assert payload["source_refs"] == ["https://example.org/source"]


@pytest.mark.asyncio
@pytest.mark.parametrize("already_terminal", [True, False])
async def test_replay_only_posts_if_the_backend_has_no_terminal_receipt(callback_transport, already_terminal):
    requests = callback_transport(httpx.Response(200, json={"already_terminal": already_terminal}), httpx.Response(204))
    path = "/internal/jobs/job-1/complete"
    await replay_terminal_callback(
        {}, "job-1", "https://api.example.org", "test-token", path, '{"id":"job-1"}', "completed"
    )

    assert requests.call_count == (1 if already_terminal else 2)
    first = requests.call_args_list[0].args[0]
    assert (first.method, first.url.path) == ("GET", "/internal/jobs/job-1")
    if not already_terminal:
        post = requests.call_args.args[0]
        assert (post.method, post.url.path) == ("POST", path)
        assert json.loads(post.content) == {"id": "job-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize("retryable", [True, False])
async def test_replay_retries_upstream_errors_but_preserves_client_errors(callback_transport, retryable):
    status = 503 if retryable else 403
    requests = callback_transport(
        httpx.Response(200, json={"already_terminal": False}),
        httpx.Response(status),
        httpx.Response(status),
        httpx.Response(status),
    )
    with pytest.raises(Retry if retryable else httpx.HTTPStatusError) as error:
        await replay_terminal_callback(
            {"job_try": 3},
            "job-1",
            "https://api.example.org",
            "test-token",
            "/internal/jobs/job-1/fail",
            "{}",
            "failed",
        )

    assert requests.call_count == (4 if retryable else 2)
    assert [call.args[0] for call in callbacks.asyncio.sleep.await_args_list] == ([0.5, 1.0] if retryable else [])
    if retryable:
        assert isinstance(error.value.__cause__, httpx.HTTPStatusError)
        assert error.value.__cause__.response.status_code == 503


@pytest.mark.asyncio
async def test_null_chat_callbacks_stay_local_and_report_results(caplog):
    caplog.set_level("INFO", logger=callbacks.__name__)
    client = NullCallbackClient(job_id="test-job")
    map_id = uuid4()
    assert await client.check_status() == {}
    await client.complete_chat(map_id=map_id, assistant_message="Local response")
    await client.fail_chat(map_id=map_id, error="Local failure")
    await client.aclose()
    assert "Local response" in caplog.text
    assert "Local failure" in caplog.text
