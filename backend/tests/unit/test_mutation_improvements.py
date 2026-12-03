"""Targeted unit tests added from mutation testing survivor analysis.

Covers boundary conditions, invariants, and edge cases identified while
analyzing surviving mutants across backend business-logic modules.
"""

from __future__ import annotations

import io
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException, UploadFile
from maps.graph_validator import validate_graph_structure
from memories.schemas import MemoryPatchRequest, MemoryProposeRequest
from memories.service import _row_to_item, patch_memory, propose_memory
from memory.context_assembler import MemoryContextAssembler
from memory.schemas import TokenBudget
from memory.summarizer import RollingSummarizer
from memory.token_budget import estimate_message_tokens, estimate_tokens
from pydantic import ValidationError
from services.branch_regen import prepare_locked_branch_regeneration
from services.export_service import ExportConversionAdapter, build_full_graph_svg
from services.generator import compute_incremental_layout, compute_layout
from services.pipeline_config import PipelineConfigPatch
from services.rate_limiter import RedisRateLimiter
from uploads.service import MAX_FILE_BYTES, read_uploads, storage_name

# ---------------------------------------------------------------------------
# 1. Graph Validator Survivors (M-GV-06, M-GV-10)
# ---------------------------------------------------------------------------


def test_validator_rejects_cross_map_edge_even_when_nodes_match_target_map() -> None:
    """Kills M-GV-06: edge map_id mismatch must still be caught when nodes match map_id."""
    map_1 = uuid4()
    map_2 = uuid4()
    root_id = uuid4()
    child_id = uuid4()
    nodes = [
        {"id": root_id, "label": "Root", "map_id": map_1},
        {"id": child_id, "label": "Child", "map_id": map_1},
    ]
    edges = [
        {
            "id": uuid4(),
            "source_node_id": root_id,
            "target_node_id": child_id,
            "map_id": map_2,
        }
    ]
    errors = validate_graph_structure(nodes, edges, map_id=map_1)
    assert any("belongs to map" in e and str(map_2) in e for e in errors)


# ---------------------------------------------------------------------------
# 2. Generator Layout Survivors (M-GL-03, M-GL-04, M-GL-08, M-GL-09)
# ---------------------------------------------------------------------------


def test_compute_layout_picks_zero_in_degree_root_not_first_list_element() -> None:
    """Kills M-GL-03: when no explicit node_type='root' exists, zero-in-degree node is root."""
    nodes = [
        {"id": "child", "label": "Child", "node_type": "default"},
        {"id": "root", "label": "Root", "node_type": "default"},
    ]
    edges = [{"source": "root", "target": "child"}]
    compute_layout(nodes, edges)
    assert nodes[1]["pos_y"] == 80.0
    assert nodes[0]["pos_y"] == 280.0


def test_compute_layout_disconnected_cycle_component_starts_at_root_y() -> None:
    """Kills M-GL-04: disconnected cyclic component not in ordered_candidates gets depth 0 (y=80.0)."""
    nodes = [
        {"id": "r", "label": "Root", "node_type": "root"},
        {"id": "c1", "label": "Cycle 1", "node_type": "default"},
        {"id": "c2", "label": "Cycle 2", "node_type": "default"},
    ]
    edges = [
        {"source": "c1", "target": "c2"},
        {"source": "c2", "target": "c1"},
    ]
    compute_layout(nodes, edges)
    assert nodes[1]["pos_y"] == 80.0
    assert nodes[2]["pos_y"] == 280.0


def test_compute_incremental_layout_places_first_and_second_child_cleanly() -> None:
    """Kills M-GL-08 and M-GL-09: first child aligns under parent, second shifts right."""
    nodes_first = [
        {"id": "p", "label": "Parent", "pos_x": 200.0, "pos_y": 80.0},
        {"id": "c1", "label": "Child 1", "pos_x": 0.0, "pos_y": 0.0},
    ]
    edges_first = [{"source": "p", "target": "c1"}]
    compute_incremental_layout(nodes_first, edges_first, ["c1"])
    assert nodes_first[1]["pos_x"] == 200.0
    assert nodes_first[1]["pos_y"] == 280.0

    nodes_second = [
        {"id": "p", "label": "Parent", "pos_x": 200.0, "pos_y": 80.0},
        {"id": "c1", "label": "Child 1", "pos_x": 200.0, "pos_y": 280.0},
        {"id": "c2", "label": "Child 2", "pos_x": 0.0, "pos_y": 0.0},
    ]
    edges_second = [
        {"source": "p", "target": "c1"},
        {"source": "p", "target": "c2"},
    ]
    compute_incremental_layout(nodes_second, edges_second, ["c2"])
    assert nodes_second[2]["pos_x"] == 500.0
    assert nodes_second[2]["pos_y"] == 280.0


# ---------------------------------------------------------------------------
# 3. Upload Service Survivors (M-UP-04, M-UP-07)
# ---------------------------------------------------------------------------


def test_storage_name_preserves_up_to_100_chars() -> None:
    """Kills M-UP-04: storage_name keeps trailing 100 characters, not 99."""
    long_name = "a" * 110 + ".pdf"
    sanitized = storage_name(long_name)
    assert len(sanitized) == 100


@pytest.mark.asyncio
async def test_read_uploads_rejects_oversized_non_office_file_with_413() -> None:
    """Kills M-UP-07: non-office files exceeding MAX_FILE_BYTES raise HTTP 413."""
    oversized_pdf = b"%PDF-" + (b"0" * MAX_FILE_BYTES)
    upload = UploadFile(filename="huge.pdf", file=io.BytesIO(oversized_pdf))
    with pytest.raises(HTTPException) as exc_info:
        await read_uploads([upload])
    assert exc_info.value.status_code == 413


# ---------------------------------------------------------------------------
# 4. Rate Limiter Survivors (M-RL-02, M-RL-04, M-RL-06, M-RL-07)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_eval_passes_exact_numkeys_1() -> None:
    """Kills M-RL-02: redis.eval must receive numkeys=1 as second argument."""
    mock_redis = MagicMock()
    mock_redis.eval = AsyncMock(return_value=[1, 0])
    limiter = RedisRateLimiter({"chat": (5, 60)})
    allowed, retry = await limiter.is_allowed("user-1", api="chat", redis=mock_redis)
    assert allowed is True
    assert retry == 0
    assert mock_redis.eval.await_args.args[1] == 1


@pytest.mark.asyncio
async def test_in_memory_is_allowed_limit_1_returns_retry_without_index_error() -> None:
    """Kills M-RL-04: limit=1 rejection accesses dq[0], not dq[1]."""
    limiter = RedisRateLimiter({"strict": (1, 30)})
    allowed1, _ = await limiter.is_allowed("u1", api="strict", redis=None)
    assert allowed1 is True
    allowed2, retry2 = await limiter.is_allowed("u1", api="strict", redis=None)
    assert allowed2 is False
    assert retry2 >= 1


def test_check_in_memory_boundary_and_limit_1_behavior() -> None:
    """Kills M-RL-06 and M-RL-07: exact window boundary uses '>' and limit=1 accesses dq[0]."""
    limiter = RedisRateLimiter({"strict": (1, 10)})
    with patch("services.rate_limiter.time.monotonic", side_effect=[100.0, 110.0]):
        limiter.check_in_memory("u1", api="strict")
        with pytest.raises(HTTPException) as exc_info:
            limiter.check_in_memory("u1", api="strict")
        assert exc_info.value.status_code == 429
        assert int(exc_info.value.headers["Retry-After"]) >= 1


# ---------------------------------------------------------------------------
# 5. Memory Budgeting & Summarizer Survivors (M-MA-01, M-MA-02, M-MA-03, M-MS-01)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_context_assembler_default_window_size_6_and_summary_tokens() -> None:
    """Kills M-MA-01 and M-MA-03: default window_size is 6 and total_tokens includes summary."""
    assembler = MemoryContextAssembler(
        budget=TokenBudget(
            max_total_tokens=4000, max_history_tokens=2000, max_summary_tokens=500, reserved_for_response=500
        ),
        summarizer=RollingSummarizer(max_messages_before_summary=10),
    )
    msgs = [{"role": "user", "content": f"msg {i}"} for i in range(6)]
    summary = "A" * 40  # 10 tokens
    ctx = await assembler.assemble(map_id="m1", raw_messages=msgs, existing_summary=summary)
    assert len(ctx.messages) == 6
    expected_msg_tokens = sum(estimate_message_tokens(m["role"], m["content"]) for m in msgs)
    assert ctx.total_tokens == expected_msg_tokens + estimate_tokens(summary)


@pytest.mark.asyncio
async def test_context_assembler_rolling_summary_keeps_half_threshold_messages() -> None:
    """Kills M-MA-02: rolling summary retains max_messages_before_summary // 2 recent messages."""
    assembler = MemoryContextAssembler(
        budget=TokenBudget(max_total_tokens=4000),
        summarizer=RollingSummarizer(max_messages_before_summary=4),
    )
    msgs = [{"role": "user", "content": f"message {i}"} for i in range(6)]
    ctx = await assembler.assemble(map_id="m1", raw_messages=msgs, window_size=6)
    assert len(ctx.messages) == 2
    assert ctx.messages[0].content == "message 4"
    assert ctx.messages[1].content == "message 5"


def test_rolling_summarizer_needs_summary_exact_threshold_inclusive() -> None:
    """Kills M-MS-01: len(messages) == max_messages_before_summary triggers summary."""
    summarizer = RollingSummarizer(max_messages_before_summary=5)
    exact = [{"role": "user", "content": f"m{i}"} for i in range(5)]
    assert summarizer.needs_summary(exact) is True


# ---------------------------------------------------------------------------
# 6. Export Service Survivors (M-EX-03, M-EX-04, M-EX-05, M-EX-06)
# ---------------------------------------------------------------------------


def test_build_full_graph_svg_default_dimensions_and_zero_coords() -> None:
    """Kills M-EX-03, M-EX-04, M-EX-05: validates default node width/height and pos_x=0.0 rendering."""
    nodes = [
        {"id": "n1", "label": "Src", "pos_x": 0.0, "pos_y": 0.0, "width": 100.0, "height": 40.0},
        {"id": "n2", "label": "Tgt", "pos_x": 200.0, "pos_y": 100.0},  # default width=180, height=60
    ]
    edges = [{"source_node_id": "n1", "target_node_id": "n2"}]
    svg = build_full_graph_svg(nodes, edges)
    # n1 rect at x="0.0" (not 1.0)
    assert '<rect x="0.0" y="0.0" width="100.0" height="40.0"' in svg
    # edge starts at src center (50.0, 20.0) and ends at tgt center (200 + 90 = 290.0, 100 + 30 = 130.0)
    assert "M 50.0 20.0 C 170.0 20.0, 170.0 130.0, 290.0 130.0" in svg


@pytest.mark.asyncio
async def test_export_adapter_convert_default_scale_is_2() -> None:
    """Kills M-EX-06: ExportConversionAdapter.convert defaults scale to 2.0."""
    captured: dict = {}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            captured["json"] = json
            return httpx.Response(200, content=b"PNGDATA")

    with patch("services.export_service.httpx.AsyncClient", _FakeClient):
        adapter = ExportConversionAdapter(converter_url="http://converter.local/convert")
        out = await adapter.convert("<svg/>", "png")
    assert out == b"PNGDATA"
    assert captured["json"]["scale"] == 2.0


# ---------------------------------------------------------------------------
# 7. Memories Service Survivors (M-ME-01, M-ME-02, M-ME-03)
# ---------------------------------------------------------------------------


def test_row_to_item_preserves_valid_kinds_and_normalizes_unknown() -> None:
    """Kills M-ME-01: valid kinds ('preference', 'decision', 'fact') must not be overwritten."""
    base = {"id": uuid4(), "user_id": uuid4(), "content": "Prefer dark theme", "created_at": "2026-01-01T00:00:00Z"}
    assert _row_to_item({**base, "kind": "preference"})["kind"] == "preference"
    assert _row_to_item({**base, "kind": "decision"})["kind"] == "decision"
    assert _row_to_item({**base, "kind": "invalid_kind"})["kind"] == "fact"


@pytest.mark.asyncio
async def test_patch_memory_multiple_fields_increments_sql_placeholders() -> None:
    """Kills M-ME-02: patching content + importance increments $1, $2, $3, $4 properly."""
    uid = uuid4()
    mid = uuid4()
    pool = MagicMock()
    pool.fetchrow = AsyncMock(
        return_value={
            "id": mid,
            "user_id": uid,
            "map_id": None,
            "kind": "fact",
            "memory_type": "fact",
            "content": "Updated",
            "importance": 0.9,
            "is_active": True,
            "disabled_at": None,
            "last_accessed_at": None,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
    )
    payload = MemoryPatchRequest(content="Updated", importance=0.9)
    await patch_memory(pool, memory_id=mid, user_id=uid, payload=payload)
    query = pool.fetchrow.call_args.args[0]
    assert "content = $1" in query
    assert "importance = $2" in query
    assert "WHERE id = $3 AND user_id = $4" in query


@pytest.mark.asyncio
async def test_propose_memory_defaults_memory_type_to_kind_when_omitted() -> None:
    """Kills M-ME-03: when payload.memory_type is None, memory_type falls back to kind."""
    uid = uuid4()
    inserted_id = uuid4()
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=[0, None])  # count=0, exact=None
    conn.fetch = AsyncMock(return_value=[])
    conn.fetchrow = AsyncMock(return_value={"id": inserted_id})

    @asynccontextmanager
    async def _fake_tx():
        yield

    conn.transaction = _fake_tx
    pool = MagicMock()

    @asynccontextmanager
    async def _fake_acquire():
        yield conn

    pool.acquire = _fake_acquire

    payload = MemoryProposeRequest(user_id=uid, content="Prefer concise outlines", kind="preference", memory_type=None)
    res = await propose_memory(pool, payload)
    assert res.stored is True
    insert_args = conn.fetchrow.call_args.args
    # args: (sql, user_id, map_id, kind, memory_type, content, importance)
    assert insert_args[3] == "preference"
    assert insert_args[4] == "preference"


# ---------------------------------------------------------------------------
# 8. Pipeline Config Survivor (M-PC-01)
# ---------------------------------------------------------------------------


def test_pipeline_config_patch_normalizes_uppercase_dict_keys() -> None:
    """Kills M-PC-01: dict keys are lowercased by normalize_case before validation."""
    patch_obj = PipelineConfigPatch.model_validate({"TEMPERATURE": 0.5})
    assert patch_obj.temperature == 0.5
    with pytest.raises(ValidationError):
        PipelineConfigPatch.model_validate("not-a-dict")


# ---------------------------------------------------------------------------
# 9. Branch Regen Survivor (M-BR-02)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_branch_regen_populates_preserved_nodes_in_diamond_graph() -> None:
    """Kills M-BR-02: preserved_nodes contains shared descendants reachable outside target."""
    map_id = uuid4()
    user_id = uuid4()
    job_id = uuid4()
    root_id = uuid4()
    target_id = uuid4()
    other_parent_id = uuid4()
    shared_id = uuid4()

    nodes = [
        {"id": root_id, "label": "Root", "version": 1},
        {"id": target_id, "label": "Target", "version": 2},
        {"id": other_parent_id, "label": "Other", "version": 1},
        {"id": shared_id, "label": "Shared", "version": 1},
    ]
    edges = [
        {"source_node_id": root_id, "target_node_id": target_id},
        {"source_node_id": root_id, "target_node_id": other_parent_id},
        {"source_node_id": target_id, "target_node_id": shared_id},
        {"source_node_id": other_parent_id, "target_node_id": shared_id},
    ]

    conn = MagicMock()
    conn.execute = AsyncMock()

    @asynccontextmanager
    async def _fake_tx(_pool):
        yield conn

    ops = SimpleNamespace(
        transaction=_fake_tx,
        lock_map_for_mutation=AsyncMock(return_value=5),
        get_node_by_id=AsyncMock(return_value=nodes[1]),
        has_active_node_job=AsyncMock(return_value=False),
        has_active_job=AsyncMock(return_value=False),
        list_map_edges=AsyncMock(return_value=edges),
        list_map_nodes=AsyncMock(return_value=nodes),
        list_node_comments=AsyncMock(return_value=[]),
        get_or_create_chat_thread=AsyncMock(return_value=uuid4()),
        insert_chat_message=AsyncMock(return_value=uuid4()),
        create_generation_job=AsyncMock(),
        create_map_snapshot=AsyncMock(return_value=uuid4()),
    )

    res = await prepare_locked_branch_regeneration(
        pool=MagicMock(),
        map_id=map_id,
        node_id=target_id,
        user_id=user_id,
        job_id=job_id,
        callback_token_hash="hash123",
        instruction_override="Expand cleanly",
        ops=ops,
    )
    preserved = res["branch_context"]["preserved_nodes"]
    assert len(preserved) == 1
    assert str(preserved[0]["id"]) == str(shared_id)
