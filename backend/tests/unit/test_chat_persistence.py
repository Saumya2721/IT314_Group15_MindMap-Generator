import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from chat import service
from chat.schemas import ActionConfirm, MessageCreate


@pytest.fixture
def chat_tables(monkeypatch):
    threads, messages = Mock(), Mock()
    tables = {"chat_threads": threads, "chat_messages": messages}
    monkeypatch.setattr(service, "db", SimpleNamespace(table=tables.__getitem__))
    return threads, messages


def test_thread_lookup_reuses_an_existing_thread(chat_tables):
    threads, _ = chat_tables
    lookup = threads.select.return_value.eq.return_value
    lookup.execute.return_value = SimpleNamespace(data=[None, {"id": "existing"}])

    assert service.get_or_create_thread("map-1", "user-1") == "existing"
    threads.select.return_value.eq.assert_called_once_with("map_id", "map-1")
    threads.insert.assert_not_called()


@pytest.mark.parametrize(("inserted", "expected"), [([{"id": "new"}], "new"), (None, "")])
def test_thread_lookup_creates_a_thread_when_no_row_is_returned(chat_tables, inserted, expected):
    threads, _ = chat_tables
    threads.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=[])
    threads.insert.return_value.execute.return_value = SimpleNamespace(data=inserted)

    assert service.get_or_create_thread("map-1", "user-1") == expected
    threads.insert.assert_called_once_with({"map_id": "map-1", "user_id": "user-1"})


@pytest.mark.parametrize("returns_row", [True, False])
def test_save_message_persists_action_and_returns_map_and_user_metadata(chat_tables, returns_row):
    threads, messages = chat_tables
    threads.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=[{"id": "thread-1"}])
    messages.insert.return_value.execute.return_value = SimpleNamespace(
        data=[{"id": "message-1"}] if returns_row else []
    )
    action = {"type": "rename"}
    expected_payload = {
        "thread_id": "thread-1",
        "role": "assistant",
        "content": "Rename the branch",
        "proposed_action": action,
        "is_confirmed": False,
    }

    result = service.save_message(
        "user-1",
        MessageCreate(map_id="map-1", content=expected_payload["content"], proposed_action=action),
        role="assistant",
    )

    # If the provider returns no row, the service returns the persisted values plus map and user.
    payload = messages.insert.call_args.args[0]
    assert {key: payload[key] for key in expected_payload} == expected_payload
    expected = {"id": "message-1"} if returns_row else expected_payload
    assert result == (expected | {"map_id": "map-1", "user_id": "user-1"})


def test_empty_chat_history_does_not_query_messages(chat_tables):
    threads, messages = chat_tables
    threads.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data={})

    assert service.get_paginated_history("map-1", "user-1") == []
    messages.select.assert_not_called()


def test_chat_history_normalizes_legacy_json_and_confirmation_status(chat_tables):
    threads, messages = chat_tables
    threads.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=[{"id": "thread-1"}])
    history = messages.select.return_value.eq.return_value.order.return_value.range
    action = {"type": "rename"}
    history.return_value.execute.return_value = SimpleNamespace(
        data=[
            {"id": "fourth", "proposed_action": "invalid JSON", "metadata": "invalid JSON", "is_confirmed": None},
            {
                "id": "third",
                "proposed_action": json.dumps(json.dumps(action)),
                "metadata": json.dumps({"execution_status": "dismissed"}),
                "is_confirmed": False,
            },
            {"id": "second", "proposed_action": action, "metadata": [], "is_confirmed": True},
            {"id": "first", "proposed_action": action, "is_confirmed": False},
        ]
    )

    result = service.get_paginated_history("map-1", "user-1", limit=4, offset=8)

    history.assert_called_once_with(8, 11)
    assert [row["id"] for row in result] == ["first", "second", "third", "fourth"]
    assert [row["is_confirmed"] for row in result] == [None, True, False, False]
    assert [row["proposed_action"] for row in result] == [action, action, action, None]
    assert result[-1]["metadata"] == {}
    assert all(row["map_id"] == "map-1" and row["user_id"] == "user-1" for row in result)


@pytest.mark.parametrize("message_data", [[], [{"id": "message-1", "thread_id": "thread-1"}]])
def test_action_confirmation_does_not_update_missing_or_foreign_messages(chat_tables, message_data):
    threads, messages = chat_tables
    messages.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=message_data)
    threads.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{"map_id": "map-1", "user_id": "another-user"}],
    )

    result = service.confirm_proposed_action("message-1", "user-1", ActionConfirm(is_confirmed=True))

    assert result is None
    messages.update.assert_not_called()


@pytest.mark.parametrize("updated_rows", [[], [{"id": "message-1", "thread_id": "thread-1"}]])
def test_action_confirmation_returns_the_confirmed_message_for_its_owner(chat_tables, updated_rows):
    threads, messages = chat_tables
    messages.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{"id": "message-1", "thread_id": "thread-1"}],
    )
    messages.update.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=updated_rows)
    threads.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{"map_id": "map-1", "user_id": "user-1"}],
    )

    result = service.confirm_proposed_action("message-1", "user-1", ActionConfirm(is_confirmed=False))

    messages.update.assert_called_once_with({"is_confirmed": False})
    assert result == {
        "id": "message-1",
        "thread_id": "thread-1",
        "map_id": "map-1",
        "user_id": "user-1",
        "is_confirmed": False,
    }
