import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from db import repository
from db.models import JobStatus


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "progress", "error", "timestamp"),
    [
        (JobStatus.PENDING, None, None, None),
        (JobStatus.RUNNING, 0, None, "started_at"),
        (JobStatus.COMPLETED, 100, None, "completed_at"),
        (JobStatus.FAILED, 40, "Queue unavailable", "completed_at"),
        (JobStatus.REJECTED, None, "Seed missing", "completed_at"),
    ],
)
async def test_update_job_status_binds_parameters_and_uses_the_correct_timestamp(status, progress, error, timestamp):
    db = SimpleNamespace(execute=AsyncMock())
    job_id = uuid4()
    await repository.update_job_status(db, job_id=job_id, status=status, progress_percent=progress, error_message=error)

    sql, *args = db.execute.await_args.args
    assert args == [job_id, status.value, *[value for value in (progress, error) if value is not None]]
    assert "WHERE id = $1" in sql
    if timestamp:
        assert f"{timestamp} = COALESCE({timestamp}, now())" in sql
    else:
        assert "_at =" not in sql
    if progress is not None:
        assert "progress_percent = $3" in sql
    if error is not None:
        assert "error_message = $" + str(len(args)) in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup", ["get_job", "get_latest_job"])
async def test_job_lookup_limits_exposed_errors_and_returns_none_for_missing_jobs(lookup):
    map_id, job_id = uuid4(), uuid4()
    errors = "x" * 1000
    db = SimpleNamespace(fetchrow=AsyncMock(side_effect=[{"id": job_id, "error_message": errors}, None]))
    args = (map_id, job_id) if lookup == "get_job" else (map_id,)
    method = getattr(repository, lookup)
    assert await method(db, *args) == {"id": job_id, "error_message": "x" * 500}
    assert await method(db, *args) is None
    for call in db.fetchrow.await_args_list:
        query, *bound = call.args
        assert tuple(bound) == ((job_id, map_id) if lookup == "get_job" else (map_id,))
        assert "WHERE" in query


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("proposed", "metadata", "expected_action", "expected_metadata"),
    [
        ('"{\\"type\\":\\"rename\\"}"', '{"source":"assistant"}', {"type": "rename"}, {"source": "assistant"}),
        ("invalid JSON", "invalid JSON", None, None),
        ({"type": "rename"}, ["source"], {"type": "rename"}, ["source"]),
    ],
)
async def test_insert_chat_message_normalizes_legacy_json(proposed, metadata, expected_action, expected_metadata):
    message_id, thread_id = uuid4(), uuid4()
    db = SimpleNamespace(fetchrow=AsyncMock(return_value={"id": message_id}))

    added = await repository.insert_chat_message(db, thread_id, "assistant", "Rename proposal", proposed, metadata)

    assert added == message_id
    query, sent_thread, role, text, action, meta, confirmed = db.fetchrow.await_args.args
    assert "RETURNING id" in query
    assert (sent_thread, role, text, confirmed) == (thread_id, "assistant", "Rename proposal", None)
    assert (json.loads(action) if action else None) == expected_action
    assert (json.loads(meta) if meta else None) == expected_metadata


@pytest.mark.asyncio
async def test_get_chat_messages_preserves_normalized_proposal_and_confirmation_semantics():
    proposal = {"type": "rename"}
    rows = [
        {"id": "accepted", "proposed_action": json.dumps(json.dumps(proposal)), "is_confirmed": True},
        {
            "id": "dismissed",
            "proposed_action": proposal,
            "is_confirmed": False,
            "metadata": json.dumps({"execution_status": "dismissed"}),
        },
        {"id": "pending", "proposed_action": proposal, "is_confirmed": False, "metadata": ["invalid shape"]},
        {"id": "legacy", "proposed_action": "{broken", "metadata": "{broken"},
    ]
    db = SimpleNamespace(fetch=AsyncMock(return_value=rows))
    map_id = uuid4()

    messages = await repository.get_chat_messages(db, map_id)

    assert db.fetch.await_args.args[1:] == (map_id,)
    assert [message["is_confirmed"] for message in messages] == [True, False, None, False]
    assert [message["proposed_action"] for message in messages] == [proposal, proposal, proposal, None]
    assert [message["metadata"] for message in messages] == [{}, {"execution_status": "dismissed"}, {}, {}]
    assert rows[0]["proposed_action"] == json.dumps(json.dumps(proposal))
