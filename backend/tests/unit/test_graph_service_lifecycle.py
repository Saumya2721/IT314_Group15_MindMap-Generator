"""Exercise synchronous generation and graph reconciliation against fake persistence."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from services import mindmap_service as service_module

from db.models import JobStatus, SeedAssetType


@pytest.fixture
def graph_service(monkeypatch):
    connection = SimpleNamespace(execute=AsyncMock(), fetch=AsyncMock())

    @asynccontextmanager
    async def transaction(_pool):
        yield connection

    monkeypatch.setattr(service_module, "transaction", transaction)
    service = service_module.MindMapBackendService(SimpleNamespace(acquire=lambda: transaction(None)), AsyncMock())
    return service, connection


def replace_async(monkeypatch, **returns):
    replacements = SimpleNamespace()
    for name, value in returns.items():
        replacement = AsyncMock(return_value=value)
        monkeypatch.setattr(service_module, name, replacement)
        setattr(replacements, name, replacement)
    return replacements


@pytest.mark.asyncio
@pytest.mark.parametrize("reuse_job", [False, True])
async def test_generation_persists_graph_and_job_lifecycle(monkeypatch, graph_service, reuse_job):
    service, connection = graph_service
    map_id, user_id, thread_id, message_id, job_id = (uuid4() for _ in range(5))
    db = replace_async(
        monkeypatch,
        get_or_create_chat_thread=thread_id,
        insert_chat_message=message_id,
        create_generation_job=SimpleNamespace(id=job_id),
        insert_seed_asset=None,
        update_job_status=None,
        lock_map_for_mutation=None,
        persist_generated_graph=None,
        check_and_bump_map_version=2,
    )
    service.generator.generate.return_value = {
        "nodes": [
            {"id": 1, "label": "Root", "pos_x": "16", "text_color": "#123456"},
            {"id": "child", "label": "Child", "node_type": "detail"},
        ],
        "edges": [
            {"source": 1, "target": "child", "label": "contains"},
            {"source": 1, "target": "missing"},
        ],
    }
    topic = "  Trees  " if not reuse_job else None
    context = " Forest " if not reuse_job else "  "
    result = await service.generate(
        map_id=map_id,
        user_id=user_id,
        topic=topic,
        context=context,
        existing_job_id=job_id if reuse_job else None,
    )
    if reuse_job:
        db.create_generation_job.assert_not_awaited()
        db.insert_seed_asset.assert_not_awaited()
        assert connection.execute.await_args.args[1:] == (job_id, message_id)
    else:
        db.create_generation_job.assert_awaited_once()
        seed = db.insert_seed_asset.await_args.kwargs
        assert seed["content_text"] == "Trees\n\nForest"
        assert seed["asset_type"] == SeedAssetType.TEXT
        assert seed["file_size_bytes"] == 13
    assert [call.kwargs["status"] for call in db.update_job_status.await_args_list] == [
        JobStatus.RUNNING,
        JobStatus.COMPLETED,
    ]
    assert db.insert_chat_message.await_args.args[2:] == (
        "assistant",
        "Successfully generated mind map with 2 nodes and 1 edges.",
    )
    persisted = db.persist_generated_graph.await_args.kwargs
    root, child = persisted["nodes"]
    assert (root.pos_x, child.node_type, persisted["source_job_id"]) == (16, "detail", job_id)
    assert result["job_id"] == str(job_id)
    assert result["nodes"][0]["original_id"] == "1"
    assert result["edges"] == [
        {
            "id": str(persisted["edges"][0].id),
            "source": str(root.id),
            "target": str(child.id),
            "label": "contains",
        }
    ]


@pytest.mark.asyncio
async def test_generation_failure_records_bounded_error(monkeypatch, graph_service):
    service, _ = graph_service
    job_id = uuid4()
    db = replace_async(
        monkeypatch,
        get_or_create_chat_thread=uuid4(),
        insert_chat_message=uuid4(),
        update_job_status=None,
        persist_generated_graph=None,
    )
    error = RuntimeError("x" * 700)
    service.generator.generate.side_effect = error
    with pytest.raises(RuntimeError) as raised:
        await service.generate(map_id=uuid4(), user_id=uuid4(), existing_job_id=job_id)
    assert raised.value is error
    assert db.update_job_status.await_args.kwargs == {
        "job_id": job_id,
        "status": JobStatus.FAILED,
        "error_message": "x" * 500,
    }
    db.persist_generated_graph.assert_not_awaited()


@pytest.mark.asyncio
async def test_wholesale_reconciliation_inserts_updates_and_removes_graph_rows(monkeypatch, graph_service):
    service, connection = graph_service
    map_id, user_id, root, child, leaf, removed, kept_edge, removed_edge = (uuid4() for _ in range(8))
    nodes = [{"id": root, "label": "Root"}, {"id": child, "label": "Child"}, {"id": leaf, "label": "Leaf"}]
    edges = [
        {"id": kept_edge, "source_node_id": root, "target_node_id": child},
        {"source_node_id": child, "target_node_id": leaf},
    ]
    connection.fetch.side_effect = [
        [{"id": root}, {"id": removed}],
        [{"id": kept_edge}, {"id": removed_edge}],
        nodes,
        edges,
    ]
    db = replace_async(
        monkeypatch,
        assert_map_owner=True,
        check_and_bump_map_version=8,
        create_map_node=None,
        update_map_node=None,
        create_map_edge=None,
        update_map_edge=None,
        list_map_nodes=nodes,
        list_map_edges=edges,
    )
    updates = [
        (
            "nodes",
            [
                {"id": root, "label": " Root ", "description": " Outline ", "node_data": {"root": True}},
                {"id": child, "label": "Child", "width": 120, "height": 40},
                SimpleNamespace(id=leaf, label="Leaf", description=None),
            ],
        ),
        (
            "edges",
            [
                {**edges[0], "edge_data": {"style": "curved"}},
                SimpleNamespace(source_node_id=child, target_node_id=leaf, label="contains"),
            ],
        ),
    ]
    result = await service.batch_update_graph(
        map_id=map_id,
        user_id=user_id,
        updates=updates,
        expected_version=7,
    )
    assert [call.args[2] for call in connection.execute.await_args_list] == [[removed], [removed_edge]]
    db.check_and_bump_map_version.assert_awaited_once_with(connection, map_id, expected_version=7)
    edited = db.update_map_node.await_args.args[3]
    assert (edited["label"], edited["description"], edited["node_data"]) == ("Root", "Outline", {"root": True})
    assert db.create_map_node.await_args_list[0].kwargs["width"] == 120
    assert db.create_map_node.await_args_list[1].kwargs["node_id"] == leaf
    assert db.update_map_edge.await_args.args[3]["edge_data"] == {"style": "curved"}
    assert db.create_map_edge.await_args.kwargs["target_node_id"] == leaf
    assert result == {"status": "success", "map_id": str(map_id), "version": 8, "nodes": nodes, "edges": edges}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["owner", "self loop", "foreign edge"])
async def test_wholesale_rejections_precede_version_update(monkeypatch, graph_service, case):
    service, _ = graph_service
    root = uuid4()
    db = replace_async(monkeypatch, assert_map_owner=case != "owner", check_and_bump_map_version=None)
    with pytest.raises(HTTPException) as raised:
        await service.batch_update_graph(
            map_id=uuid4(),
            user_id=uuid4(),
            updates={
                "nodes": [{"id": root, "label": "Root"}],
                "edges": [{"source_node_id": root, "target_node_id": root if case == "self loop" else uuid4()}],
            },
            expected_version=1,
        )
    assert raised.value.status_code == (404 if case == "owner" else 422)
    db.check_and_bump_map_version.assert_not_awaited()


@pytest.mark.asyncio
async def test_delta_reconciliation_resolves_local_aliases_and_preserves_ids(monkeypatch, graph_service):
    service, connection = graph_service
    map_id, root, obsolete, edge_id = (uuid4() for _ in range(4))
    connection.fetch.return_value = [{"id": root, "label": "Root"}]
    db = replace_async(
        monkeypatch,
        assert_map_owner=True,
        check_and_bump_map_version=5,
        create_map_node=None,
        update_map_node=None,
        delete_map_node=None,
        create_map_edge=None,
        update_map_edge=None,
        delete_map_edge=None,
        list_map_nodes=connection.fetch.return_value,
        list_map_edges=[],
    )
    updates = SimpleNamespace(
        expected_version=4,
        model_dump=lambda mode: {
            "delete_nodes": [obsolete],
            "delete_edges": [edge_id],
            "update_nodes": {str(root): {"label": "Updated"}},
            "update_edges": [{"id": edge_id, "label": "new label", "edge_data": None}],
            "create_nodes": [{"id": "client-child", "label": "Child"}, {"label": "Detached"}],
            "create_edges": [
                {"source": str(root), "target": "client-child", "label": "contains"},
                SimpleNamespace(source="client-child", target=str(root), label="points back"),
            ],
        },
    )
    result = await service.batch_update_graph(
        map_id=map_id,
        user_id=uuid4(),
        updates=updates,
        validate_graph=False,
    )

    db.check_and_bump_map_version.assert_awaited_once_with(connection, map_id, expected_version=4)
    db.delete_map_node.assert_awaited_once_with(connection, map_id, obsolete)
    db.delete_map_edge.assert_awaited_once_with(connection, map_id, edge_id)
    db.update_map_node.assert_awaited_once_with(connection, map_id, root, {"label": "Updated"})
    db.update_map_edge.assert_awaited_once_with(connection, map_id, edge_id, {"label": "new label"})
    alias = db.create_map_node.await_args_list[0].kwargs["node_id"]
    assert [call.kwargs["label"] for call in db.create_map_node.await_args_list] == ["Child", "Detached"]
    assert [
        (call.kwargs["source_node_id"], call.kwargs["target_node_id"]) for call in db.create_map_edge.await_args_list
    ] == [
        (root, alias),
        (alias, root),
    ]
    assert result["version"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["bad source", "bad target", "version", "empty", "missing version"])
async def test_graph_update_rejects_invalid_payload_without_edge_writes(monkeypatch, graph_service, case):
    service, connection = graph_service
    node = uuid4()
    updates = {"create_edges": [{"source": node, "target": node}]}
    if case == "bad source":
        updates["create_edges"][0]["source"] = "invalid"
    elif case == "bad target":
        updates["create_edges"][0]["target"] = "invalid"
    elif case == "empty":
        updates = {"nodes": [], "edges": [], "expected_version": 1}
    elif case == "missing version":
        updates = {"nodes": [{"id": node, "label": "Root"}], "edges": []}

    db = replace_async(
        monkeypatch,
        assert_map_owner=True,
        check_and_bump_map_version=2,
        list_map_nodes=[{"id": node}],
        create_map_edge=None,
    )
    if case == "version":
        db.check_and_bump_map_version.side_effect = service_module.OptimisticConcurrencyError(2, 1)
    with pytest.raises(HTTPException) as raised:
        await service.batch_update_graph(map_id=uuid4(), user_id=uuid4(), updates=updates)
    details = {
        "bad source": "Invalid source_node_id",
        "bad target": "Invalid target_node_id",
        "empty": "at least one node",
        "missing version": "expected_version is required",
    }
    if case == "version":
        assert raised.value.status_code == 409
        assert raised.value.detail["current_version"] == 2
        assert raised.value.detail["expected_version"] == 1
    else:
        assert raised.value.status_code == 422
        assert details[case] in raised.value.detail
    db.create_map_edge.assert_not_awaited()
    connection.fetch.assert_not_awaited()
