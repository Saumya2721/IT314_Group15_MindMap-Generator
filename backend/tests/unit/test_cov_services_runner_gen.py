"""Unit tests targeting uncovered lines in services, uploads, and snapshots modules."""

from __future__ import annotations

import builtins
import importlib
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from pydantic import BaseModel
from services import generator as gen_mod
from services import queue as queue_mod
from services.branch_regen import prepare_locked_branch_regeneration
from services.export_service import ExportConversionAdapter, ExportConversionError, get_export_adapter
from services.mindmap_service import MindMapBackendService
from services.pipeline_config import pipeline_pool, read_config_overrides
from services.rate_limiter import RedisRateLimiter, extract_client_key, get_rate_limiter
from services.runner import record_failure, run_generate, run_regenerate
from snapshots.routes import router as snapshots_router
from snapshots.service import restore_snapshot_by_version_or_id, restore_snapshot_data_to_map
from uploads.service import (
    MAX_FILES,
    _fetch_seed_storage_keys,
    _list_storage_prefix_recursive,
    create_signed_url,
    read_uploads,
    store_files,
    validate_seed_url,
)

from db.repository import ActiveJobAlreadyExists, OptimisticConcurrencyError


def _make_mock_pool():
    pool = MagicMock()
    pool.fetchval = AsyncMock()
    pool.fetchrow = AsyncMock()
    pool.fetch = AsyncMock()
    pool.execute = AsyncMock()
    pool.acquire.return_value.__aenter__.return_value = pool
    return pool


# ---------------------------------------------------------------------------
# 1. services/runner.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_record_failure_and_run_workflows():
    pool = _make_mock_pool()
    map_id = uuid4()
    user_id = uuid4()
    job_id = uuid4()

    # record_failure: UPDATE hits 0 rows -> INSERT fallback
    pool.execute = AsyncMock(side_effect=["UPDATE 0", "INSERT 1"])
    await record_failure(pool, map_id, "generate")
    assert pool.execute.await_count == 2

    # run_generate: missing service -> _fail_quietly (and _fail_quietly swallows exception)
    app_no_svc = SimpleNamespace(state=SimpleNamespace(pool=pool))
    pool.execute = AsyncMock(side_effect=RuntimeError("db down"))
    await run_generate(
        app_no_svc, map_id=map_id, user_id=user_id, submission=SimpleNamespace(), detail_level="overview"
    )

    # run_generate: with files -> normalize_seed + NoUsableSeedContent fallback + ActiveJobAlreadyExists
    svc = MagicMock()
    svc.generate = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(pool=pool, mindmap_service=svc))
    sub = SimpleNamespace(topic="AI", ideas="trees", files=["f1"])

    fake_seed_cls = lambda **kw: SimpleNamespace(**kw)  # noqa: E731
    with (
        patch("services.runner.SeedSubmission", fake_seed_cls),
        patch(
            "services.runner.normalize_seed", new_callable=AsyncMock, return_value=SimpleNamespace(combined_text="ctx")
        ),
    ):
        await run_generate(app, map_id=map_id, user_id=user_id, submission=sub, detail_level="deep", job_id=job_id)
        svc.generate.assert_awaited_once()

    class _FakeNoUsable(Exception):
        pass

    svc.generate = AsyncMock(side_effect=ActiveJobAlreadyExists("busy"))
    with (
        patch("services.runner.SeedSubmission", fake_seed_cls),
        patch("services.runner.NoUsableSeedContent", _FakeNoUsable),
        patch("services.runner.normalize_seed", new_callable=AsyncMock, side_effect=_FakeNoUsable("empty")),
    ):
        await run_generate(app, map_id=map_id, user_id=user_id, submission=sub, detail_level="overview")

    # run_regenerate: missing service -> fail quietly; ActiveJobAlreadyExists; success
    pool.execute = AsyncMock(return_value="UPDATE 1")
    await run_regenerate(app_no_svc, map_id=map_id, user_id=user_id, instruction="redo", detail_level="overview")

    svc.regenerate_full = AsyncMock()
    await run_regenerate(
        app, map_id=map_id, user_id=user_id, instruction="redo", detail_level="overview", job_id=job_id
    )
    svc.regenerate_full.assert_awaited_once()

    svc.regenerate_full = AsyncMock(side_effect=ActiveJobAlreadyExists("busy"))
    await run_regenerate(app, map_id=map_id, user_id=user_id, instruction="redo", detail_level="overview")


# ---------------------------------------------------------------------------
# 2. services/queue.py & services/rate_limiter.py & services/pipeline_config.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_queue_rate_limiter_and_pipeline_config():
    # _redact_redis_url invalid URL fallback
    with patch("services.queue.urlsplit", side_effect=ValueError("bad")):
        assert queue_mod._redact_redis_url("x") == "<redacted-redis-url>"

    # create_redis_pool when create_pool is None
    with patch.object(queue_mod, "create_pool", None):
        assert await queue_mod.create_redis_pool("redis://localhost:6379") is None

    # close_redis_pool: success & error
    rpool = MagicMock()
    rpool.close = AsyncMock()
    await queue_mod.close_redis_pool(rpool)
    rpool.close = AsyncMock(side_effect=RuntimeError("close err"))
    await queue_mod.close_redis_pool(rpool)

    # get_redis_pool: state object & direct attribute
    assert queue_mod.get_redis_pool(SimpleNamespace(state=SimpleNamespace(redis_pool="rp1"))) == "rp1"
    assert queue_mod.get_redis_pool(SimpleNamespace(redis_pool="rp2")) == "rp2"

    # enqueue functions returning None when pool.enqueue_job returns None
    rpool.enqueue_job = AsyncMock(return_value=None)
    assert await queue_mod.enqueue_generation_job(rpool, {"job_id": "1"}) is None
    assert await queue_mod.enqueue_node_regeneration_job(rpool, {"job_id": "1"}) is None
    assert await queue_mod.enqueue_chat_turn_job(rpool, {"job_id": "1"}) is None

    # queue.py ImportError fallback via reload with blocked arq
    orig_import = builtins.__import__

    def block_arq(name, *args, **kwargs):
        if name == "arq" or name.startswith("arq."):
            raise ImportError("no arq")
        return orig_import(name, *args, **kwargs)

    try:
        with patch("builtins.__import__", side_effect=block_arq):
            importlib.reload(queue_mod)
            assert queue_mod.create_pool is None
    finally:
        importlib.reload(queue_mod)

    # rate_limiter.py uncovered lines: 127, 178, 202, 208, 219
    assert get_rate_limiter() is not None
    assert extract_client_key(None) == "ip:unknown"  # type: ignore[arg-type]
    assert extract_client_key(SimpleNamespace(state=SimpleNamespace(), client=None)) == "ip:unknown"  # type: ignore[arg-type]

    limiter = RedisRateLimiter({"test": (2, 10)})
    limiter._local_hits["test:k1"].append(0.0)  # expired timestamp -> popped at line 127
    allowed, _ = await limiter.is_allowed("k1", api="test", redis=None)
    assert allowed is True
    limiter._local_hits["test:k2"].append(0.0)  # expired timestamp -> popped at line 178
    limiter.check_in_memory("k2", api="test")

    # pipeline_config.py lines 59, 81
    with pytest.raises(HTTPException) as exc_503:
        pipeline_pool(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))  # type: ignore[arg-type]
    assert exc_503.value.status_code == 503

    pool = _make_mock_pool()
    pool.fetchval.return_value = None
    with pytest.raises(HTTPException) as exc_cfg:
        await read_config_overrides(pool)
    assert exc_cfg.value.status_code == 503


# ---------------------------------------------------------------------------
# 3. services/export_service.py & services/branch_regen.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_export_adapter_and_branch_regen_edges():
    adapter = ExportConversionAdapter(converter_url="http://conv.local", timeout_seconds=1.0, max_retries=1)
    assert get_export_adapter() is not None
    assert await adapter.convert("<svg/>", "svg") == b"<svg/>"

    # 502 retry -> exhausted; non-5xx -> immediate error; TimeoutException -> exhausted
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.post.return_value = SimpleNamespace(status_code=502, text="bad gateway")
    with (
        patch("services.export_service.httpx.AsyncClient", return_value=mock_client),
        patch("services.export_service.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(ExportConversionError),
    ):
        await adapter.convert("<svg/>", "png")

    mock_client.post.return_value = SimpleNamespace(status_code=400, text="bad svg")
    with (
        patch("services.export_service.httpx.AsyncClient", return_value=mock_client),
        pytest.raises(ExportConversionError),
    ):
        await adapter.convert("<svg/>", "png")

    mock_client.post.side_effect = httpx.TimeoutException("timed out")
    with (
        patch("services.export_service.httpx.AsyncClient", return_value=mock_client),
        patch("services.export_service.asyncio.sleep", new_callable=AsyncMock),
        pytest.raises(ExportConversionError),
    ):
        await adapter.convert("<svg/>", "png")

    # branch_regen.py lines: 69, 74, 85, 88-92, 185, 187
    pool = _make_mock_pool()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    map_id, node_id, user_id, job_id = uuid4(), uuid4(), uuid4(), uuid4()
    ops_base = dict(
        transaction=fake_tx,
        lock_map_for_mutation=AsyncMock(return_value=1),
        get_node_by_id=AsyncMock(return_value=None),
        has_active_node_job=AsyncMock(return_value=False),
        has_active_job=AsyncMock(return_value=False),
        list_node_comments=AsyncMock(return_value=[]),
        list_map_edges=AsyncMock(return_value=[]),
        list_map_nodes=AsyncMock(return_value=[]),
        get_or_create_chat_thread=AsyncMock(return_value=uuid4()),
        insert_chat_message=AsyncMock(return_value=uuid4()),
        create_generation_job=AsyncMock(),
        create_map_snapshot=AsyncMock(return_value=uuid4()),
    )

    # 69: node not found
    with pytest.raises(HTTPException) as exc:
        await prepare_locked_branch_regeneration(
            pool,
            map_id=map_id,
            node_id=node_id,
            user_id=user_id,
            job_id=job_id,
            callback_token_hash="h",
            ops=SimpleNamespace(**ops_base),
        )
    assert exc.value.status_code == 404

    # 74: has_active_job -> 409
    ops_base["get_node_by_id"] = AsyncMock(return_value={"id": node_id, "label": "Topic"})
    ops_base["has_active_job"] = AsyncMock(return_value=True)
    with pytest.raises(HTTPException) as exc:
        await prepare_locked_branch_regeneration(
            pool,
            map_id=map_id,
            node_id=node_id,
            user_id=user_id,
            job_id=job_id,
            callback_token_hash="h",
            ops=SimpleNamespace(**ops_base),
        )
    assert exc.value.status_code == 409

    # 85: comment_id not found -> 404
    ops_base["has_active_job"] = AsyncMock(return_value=False)
    pool.fetchrow.return_value = None
    with pytest.raises(HTTPException) as exc:
        await prepare_locked_branch_regeneration(
            pool,
            map_id=map_id,
            node_id=node_id,
            user_id=user_id,
            job_id=job_id,
            callback_token_hash="h",
            comment_id=uuid4(),
            ops=SimpleNamespace(**ops_base),
        )
    assert exc.value.status_code == 404

    # 88-92: comment fallback with comment present and without comment
    ops_base["list_node_comments"] = AsyncMock(return_value=[{"content": "expand this"}])
    res_c = await prepare_locked_branch_regeneration(
        pool,
        map_id=map_id,
        node_id=node_id,
        user_id=user_id,
        job_id=job_id,
        callback_token_hash="h",
        use_comment_fallback=True,
        ops=SimpleNamespace(**ops_base),
    )
    assert res_c["instruction"] == "expand this"

    ops_base["list_node_comments"] = AsyncMock(return_value=[])
    res_nc = await prepare_locked_branch_regeneration(
        pool,
        map_id=map_id,
        node_id=node_id,
        user_id=user_id,
        job_id=job_id,
        callback_token_hash="h",
        use_comment_fallback=True,
        ops=SimpleNamespace(**ops_base),
    )
    assert "Refine and expand" in res_nc["instruction"]

    # 185 & 187: ValueError -> 404, ActiveJobAlreadyExists -> 409
    ops_base["lock_map_for_mutation"] = AsyncMock(side_effect=ValueError("no map"))
    with pytest.raises(HTTPException) as exc:
        await prepare_locked_branch_regeneration(
            pool,
            map_id=map_id,
            node_id=node_id,
            user_id=user_id,
            job_id=job_id,
            callback_token_hash="h",
            ops=SimpleNamespace(**ops_base),
        )
    assert exc.value.status_code == 404

    ops_base["lock_map_for_mutation"] = AsyncMock(side_effect=ActiveJobAlreadyExists("active"))
    with pytest.raises(HTTPException) as exc:
        await prepare_locked_branch_regeneration(
            pool,
            map_id=map_id,
            node_id=node_id,
            user_id=user_id,
            job_id=job_id,
            callback_token_hash="h",
            ops=SimpleNamespace(**ops_base),
        )
    assert exc.value.status_code == 409


# ---------------------------------------------------------------------------
# 4. services/generator.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generator_layout_and_fallbacks():
    assert gen_mod._has_valid_coords({"pos_x": "bad", "pos_y": "bad"}) is False

    # compute_layout cyclic graph (no zero in-degree / explicit root) + visited skip
    cyc_nodes = [{"id": "a"}, {"id": "b"}]
    cyc_edges = [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}]
    gen_mod.compute_layout(cyc_nodes, cyc_edges)
    assert cyc_nodes[0]["pos_x"] != 0

    # compute_layout duplicate root candidate skipped (r1 -> r2 where both are node_type='root')
    gen_mod.compute_layout(
        [{"id": "r1", "node_type": "root"}, {"id": "r2", "node_type": "root"}],
        [{"source": "r1", "target": "r2"}],
    )

    # compute_incremental_layout edge cases: empty new_node_ids, missing nid, collision shift, orphan fallback
    gen_mod.compute_incremental_layout([], [], [])
    nodes = [
        {"id": "p", "pos_x": 100.0, "pos_y": 100.0},
        {"id": "c1", "pos_x": 100.0, "pos_y": 300.0},
        {"id": "c2", "pos_x": 0.0, "pos_y": 0.0},
        {"id": "orphan", "pos_x": 0.0, "pos_y": 0.0},
    ]
    edges = [{"source": "p", "target": "c1"}, {"source": "p", "target": "c2"}]
    # Place obstacle right where c2 would go to trigger collision loop
    nodes.append({"id": "obs", "pos_x": 400.0, "pos_y": 300.0})
    gen_mod.compute_incremental_layout(nodes, edges, ["missing-id", "c2", "orphan"])
    assert nodes[2]["pos_x"] > 400.0
    assert nodes[3]["pos_y"] == 280.0

    # compute_branch_layout: empty, and target_entry missing
    gen_mod.compute_branch_layout(
        target_node_id="t",
        anchor_x=100.0,
        anchor_y=100.0,
        branch_nodes=[],
        branch_edges=[],
    )
    bn = [{"id": "child1"}, {"id": "child2"}]
    gen_mod.compute_branch_layout(
        target_node_id="not-in-branch",
        anchor_x=200.0,
        anchor_y=200.0,
        branch_nodes=bn,
        branch_edges=[],
        retained_nodes=[{"id": "ret", "pos_x": 200.0, "pos_y": 400.0}],
    )
    assert bn[0]["pos_x"] != 0.0

    # MindMapGenerator ValidationFailure retry exhausted -> RuntimeError
    class _FakeValFailure(Exception):
        def __init__(self, errors):
            self.errors = errors

    llm = MagicMock()
    llm.generate = AsyncMock(return_value=SimpleNamespace(text='{"nodes": [], "edges": []}'))
    g = gen_mod.MindMapGenerator(llm=llm, max_retries=0)
    with (
        patch("services.generator.extract_json_object", return_value={"nodes": []}),
        patch("services.generator.ValidationFailure", _FakeValFailure),
        patch("services.generator.validate_draft", side_effect=_FakeValFailure(["bad schema"])),
        pytest.raises(RuntimeError, match="failed to produce a valid schema"),
    ):
        await g.generate(topic="Test")

    # generator.py ImportError fallback paths (lines 34-83)
    orig_import = builtins.__import__

    def block_top_level_llm(name, *args, **kwargs):
        if name.startswith(("orchestration", "providers", "validation")):
            raise ImportError("blocked top-level")
        return orig_import(name, *args, **kwargs)

    def block_all_llm_imports(name, *args, **kwargs):
        if name.startswith(("orchestration", "providers", "validation", "mindmap_llm")):
            raise ImportError("blocked")
        return orig_import(name, *args, **kwargs)

    try:
        with patch("builtins.__import__", side_effect=block_top_level_llm):
            importlib.reload(gen_mod)
        with patch("builtins.__import__", side_effect=block_all_llm_imports):
            importlib.reload(gen_mod)
            prompt = gen_mod.build_generation_user_prompt(
                "seed",
                supporting_context=["ctx"],
                regeneration_instruction="ins",
                previous_validation_errors=["err"],
            )
            assert "Errors to fix" in prompt
            assert gen_mod.extract_json_object('{"a": 1}') == {"a": 1}
            with pytest.raises(gen_mod.JSONExtractionError, match="No JSON object found"):
                gen_mod.extract_json_object("no json")
            assert gen_mod.validate_draft({"x": 1}) == {"x": 1}
    finally:
        importlib.reload(gen_mod)


# ---------------------------------------------------------------------------
# 5. services/mindmap_service.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mindmap_service_generate_regenerate_and_batch():
    pool = _make_mock_pool()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    llm_gen = MagicMock()
    llm_gen.generate = AsyncMock(
        return_value={
            "nodes": [
                {"id": "n1", "label": "Root", "node_type": "root", "pos_x": 10.0, "pos_y": 10.0},
                {"id": "n2", "label": "Child", "node_type": "concept", "pos_x": 20.0, "pos_y": 20.0},
            ],
            "edges": [{"source": "n1", "target": "n2", "label": "rel"}],
        }
    )

    svc = MindMapBackendService(pool=pool, generator=llm_gen, redis_pool=None)
    map_id, user_id, existing_job_id = uuid4(), uuid4(), uuid4()

    with (
        patch("services.mindmap_service.transaction", fake_tx),
        patch("services.mindmap_service.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("services.mindmap_service.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch(
            "services.mindmap_service.create_generation_job",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=uuid4()),
        ),
        patch("services.mindmap_service.insert_seed_asset", new_callable=AsyncMock),
        patch("services.mindmap_service.update_job_status", new_callable=AsyncMock),
        patch("services.mindmap_service.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("services.mindmap_service.persist_generated_graph", new_callable=AsyncMock),
        patch("services.mindmap_service.check_and_bump_map_version", new_callable=AsyncMock, return_value=2),
    ):
        res1 = await svc.generate(map_id=map_id, user_id=user_id, topic="Python", existing_job_id=existing_job_id)
        assert res1["status"] == "completed" and len(res1["nodes"]) == 2
        res2 = await svc.generate(map_id=map_id, user_id=user_id, topic="Python")
        assert res2["status"] == "completed"

    # generate: LLM failure updates status to FAILED and re-raises
    llm_gen.generate = AsyncMock(side_effect=RuntimeError("llm fail"))
    with (
        patch("services.mindmap_service.transaction", fake_tx),
        patch("services.mindmap_service.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("services.mindmap_service.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch(
            "services.mindmap_service.create_generation_job",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=uuid4()),
        ),
        patch("services.mindmap_service.update_job_status", new_callable=AsyncMock),
        pytest.raises(RuntimeError, match="llm fail"),
    ):
        await svc.generate(map_id=map_id, user_id=user_id, topic=None)

    # regenerate_full: existing_job_id + in-process fallback success & failure
    llm_gen.generate = AsyncMock(
        return_value={
            "nodes": [{"id": "r1", "label": "R", "node_type": "root"}],
            "edges": [],
        }
    )
    pool.fetchval = AsyncMock(return_value="original seed")
    with (
        patch("services.mindmap_service.transaction", fake_tx),
        patch("services.mindmap_service.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("services.mindmap_service.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("services.mindmap_service.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch("services.mindmap_service.create_map_snapshot", new_callable=AsyncMock),
        patch("services.mindmap_service.update_job_status", new_callable=AsyncMock),
        patch("services.mindmap_service.replace_map_graph", new_callable=AsyncMock),
    ):
        regen_ok = await svc.regenerate_full(
            map_id=map_id, user_id=user_id, instruction="redo", existing_job_id=existing_job_id
        )
        assert regen_ok["status"] == "completed"

        llm_gen.generate = AsyncMock(side_effect=RuntimeError("regen crash"))
        with pytest.raises(RuntimeError, match="regen crash"):
            await svc.regenerate_full(
                map_id=map_id, user_id=user_id, instruction="redo", existing_job_id=existing_job_id
            )

    # regenerate_full with redis enqueue returning None -> 503
    svc_redis = MindMapBackendService(pool=pool, generator=llm_gen, redis_pool="fake_redis")
    with (
        patch("services.mindmap_service.transaction", fake_tx),
        patch("services.mindmap_service.lock_map_for_mutation", new_callable=AsyncMock, return_value=1),
        patch("services.mindmap_service.get_or_create_chat_thread", new_callable=AsyncMock, return_value=uuid4()),
        patch("services.mindmap_service.insert_chat_message", new_callable=AsyncMock, return_value=uuid4()),
        patch(
            "services.mindmap_service.create_generation_job",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=uuid4()),
        ),
        patch("services.mindmap_service.create_map_snapshot", new_callable=AsyncMock),
        patch("services.mindmap_service.enqueue_generation_job", new_callable=AsyncMock, return_value=None),
    ):
        with pytest.raises(HTTPException) as exc_503:
            await svc_redis.regenerate_full(map_id=map_id, user_id=user_id, instruction="redo")
        assert exc_503.value.status_code == 503

    # regenerate_node: not owner -> 404; enqueue returns None + compensation DB fail -> 502
    with patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=False):
        with pytest.raises(HTTPException) as exc_404:
            await svc_redis.regenerate_node(map_id=map_id, node_id=uuid4(), user_id=user_id)
        assert exc_404.value.status_code == 404

    pool.execute = AsyncMock(side_effect=RuntimeError("comp fail"))
    with (
        patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch(
            "services.branch_regen.prepare_locked_branch_regeneration",
            new_callable=AsyncMock,
            return_value={
                "instruction": "go",
                "ancestor_labels": [],
                "branch_context": {},
                "expected_map_version": 1,
                "expected_node_version": 1,
                "snapshot_id": uuid4(),
            },
        ),
        patch("services.mindmap_service.enqueue_generation_job", new_callable=AsyncMock, return_value=None),
    ):
        with pytest.raises(HTTPException) as exc_502:
            await svc_redis.regenerate_node(map_id=map_id, node_id=uuid4(), user_id=user_id)
        assert exc_502.value.status_code == 502
    pool.execute = AsyncMock()


@pytest.mark.asyncio
async def test_mindmap_service_batch_update_graph_paths():
    pool = _make_mock_pool()
    svc = MindMapBackendService(pool=pool, generator=MagicMock(), redis_pool=None)
    map_id, user_id = uuid4(), uuid4()

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    # 1. Not owner -> 404
    with patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=False):
        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(map_id=map_id, user_id=user_id, updates={})
        assert exc.value.status_code == 404

    # 2. Pydantic model input + incomplete wholesale (only nodes) -> 422
    class _UpdModel(BaseModel):
        nodes: list[dict]
        edges: list[dict] | None = None
        expected_version: int = 1

    with patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=True):
        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(
                map_id=map_id, user_id=user_id, updates=_UpdModel(nodes=[{"id": str(uuid4())}])
            )
        assert exc.value.status_code == 422

        # 3. tuple/items input + wholesale missing expected_version -> 422
        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(map_id=map_id, user_id=user_id, updates=[("nodes", []), ("edges", [])])
        assert exc.value.status_code == 422

        # 4. Wholesale empty nodes -> 422
        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(
                map_id=map_id, user_id=user_id, updates={"nodes": [], "edges": [], "expected_version": 1}
            )
        assert exc.value.status_code == 422

        # 5. Wholesale self-loop & unknown endpoint -> 422
        n1 = uuid4()
        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(
                map_id=map_id,
                user_id=user_id,
                updates={
                    "nodes": [{"id": str(n1), "label": "A"}],
                    "edges": [{"source_node_id": str(n1), "target_node_id": str(n1)}],
                    "expected_version": 1,
                },
            )
        assert exc.value.status_code == 422

        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(
                map_id=map_id,
                user_id=user_id,
                updates={
                    "nodes": [{"id": str(n1), "label": "A"}],
                    "edges": [{"source_node_id": str(n1), "target_node_id": str(uuid4())}],
                    "expected_version": 1,
                },
            )
        assert exc.value.status_code == 422

    # 6. OptimisticConcurrencyError -> 409
    with (
        patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("services.mindmap_service.transaction", fake_tx),
        patch(
            "services.mindmap_service.check_and_bump_map_version",
            new_callable=AsyncMock,
            side_effect=OptimisticConcurrencyError(current_version=3, expected_version=1),
        ),
    ):
        with pytest.raises(HTTPException) as exc:
            await svc.batch_update_graph(map_id=map_id, user_id=user_id, updates={})
        assert exc.value.status_code == 409

    # 7. Wholesale reconciliation full flow (existing+new+deleted nodes and edges)
    n_keep, n_new, n_del = uuid4(), uuid4(), uuid4()
    e_keep, e_new, e_del = uuid4(), uuid4(), uuid4()
    pool.fetch = AsyncMock(
        side_effect=[
            [{"id": n_keep}, {"id": n_del}],  # existing_node_rows
            [{"id": e_keep}, {"id": e_del}],  # existing_edge_rows
            [{"id": n_keep, "node_type": "root"}, {"id": n_new, "node_type": "concept"}],  # remaining_node_rows
            [{"id": e_keep, "source_node_id": n_keep, "target_node_id": n_new}],  # remaining_edge_rows
        ]
    )
    with (
        patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("services.mindmap_service.transaction", fake_tx),
        patch("services.mindmap_service.check_and_bump_map_version", new_callable=AsyncMock, return_value=2),
        patch("services.mindmap_service.update_map_node", new_callable=AsyncMock),
        patch("services.mindmap_service.create_map_node", new_callable=AsyncMock),
        patch("services.mindmap_service.update_map_edge", new_callable=AsyncMock),
        patch("services.mindmap_service.create_map_edge", new_callable=AsyncMock),
        patch("services.mindmap_service.list_map_nodes", new_callable=AsyncMock, return_value=[]),
        patch("services.mindmap_service.list_map_edges", new_callable=AsyncMock, return_value=[]),
        patch("maps.graph_validator.validate_graph_structure", return_value=[]),
    ):
        res = await svc.batch_update_graph(
            map_id=map_id,
            user_id=user_id,
            updates={
                "expected_version": 1,
                "nodes": [
                    {"id": str(n_keep), "label": "Keep", "node_data": {"a": 1}},
                    {"id": str(n_new), "label": "New", "node_data": {"b": 2}},
                ],
                "edges": [
                    {
                        "id": str(e_keep),
                        "source_node_id": str(n_keep),
                        "target_node_id": str(n_new),
                        "edge_data": {"x": 1},
                    },
                    {"id": str(e_new), "source_node_id": str(n_keep), "target_node_id": str(n_new)},
                ],
            },
        )
        assert res["status"] == "success" and res["version"] == 2

    # 8. Delta mutations: dict update_nodes/update_edges, list update_nodes/update_edges, alias edges, invalid src/tgt, self-loop, non-existent node
    n_existing = uuid4()
    e_existing = uuid4()

    class _NodeUpd(BaseModel):
        id: str
        label: str

    class _EdgeUpd(BaseModel):
        id: str
        label: str

    with (
        patch("services.mindmap_service.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("services.mindmap_service.transaction", fake_tx),
        patch("services.mindmap_service.check_and_bump_map_version", new_callable=AsyncMock, return_value=3),
        patch("services.mindmap_service.delete_map_node", new_callable=AsyncMock),
        patch("services.mindmap_service.update_map_node", new_callable=AsyncMock),
        patch("services.mindmap_service.create_map_node", new_callable=AsyncMock),
        patch("services.mindmap_service.delete_map_edge", new_callable=AsyncMock),
        patch("services.mindmap_service.update_map_edge", new_callable=AsyncMock),
        patch("services.mindmap_service.create_map_edge", new_callable=AsyncMock),
        patch("services.mindmap_service.list_map_nodes", new_callable=AsyncMock, return_value=[{"id": n_existing}]),
        patch("services.mindmap_service.list_map_edges", new_callable=AsyncMock, return_value=[]),
    ):
        # Dict update_nodes/update_edges + create_nodes without id + delete_edges + create_edges using alias
        pool.fetch = AsyncMock(side_effect=[[{"id": n_existing}], []])
        res_delta1 = await svc.batch_update_graph(
            map_id=map_id,
            user_id=user_id,
            validate_graph=False,
            updates={
                "update_nodes": {str(n_existing): {"label": "U"}},
                "create_nodes": [{"label": "NoId"}, {"id": "temp-1", "label": "Aliased"}],
                "delete_edges": [str(e_existing)],
                "update_edges": {str(e_existing): {"label": "E"}},
                "create_edges": [{"source": "temp-1", "target": str(n_existing)}],
            },
        )
        assert res_delta1["status"] == "success"

        # List update_nodes/update_edges with Pydantic models
        pool.fetch = AsyncMock(side_effect=[[{"id": n_existing}], []])
        res_delta2 = await svc.batch_update_graph(
            map_id=map_id,
            user_id=user_id,
            validate_graph=False,
            updates={
                "update_nodes": [_NodeUpd(id=str(n_existing), label="M")],
                "update_edges": [_EdgeUpd(id=str(e_existing), label="EM")],
            },
        )
        assert res_delta2["status"] == "success"

        # Invalid source / invalid target / self-loop / missing source / missing target -> 422
        bad_edges = [
            {"source": "not-uuid", "target": str(n_existing)},
            {"source": str(n_existing), "target": "not-uuid"},
            {"source": str(n_existing), "target": str(n_existing)},
            {"source": str(uuid4()), "target": str(n_existing)},
            {"source": str(n_existing), "target": str(uuid4())},
        ]
        for bad_e in bad_edges:
            with pytest.raises(HTTPException) as exc:
                await svc.batch_update_graph(
                    map_id=map_id,
                    user_id=user_id,
                    validate_graph=False,
                    updates={"create_edges": [bad_e]},
                )
            assert exc.value.status_code == 422


# ---------------------------------------------------------------------------
# 6. uploads/service.py & snapshots/
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_uploads_and_snapshots_edges():
    # create_signed_url: object attr, dict response, and exception -> ""
    ok_admin = MagicMock()
    ok_admin.storage.from_.return_value.create_signed_url.side_effect = [
        SimpleNamespace(signedURL="https://obj"),
        {"signedUrl": "https://dict"},
    ]
    with patch("uploads.service.admin", ok_admin):
        assert await create_signed_url("k") == "https://obj"
        assert await create_signed_url("k") == "https://dict"

    bad_admin = MagicMock()
    bad_admin.storage.from_.return_value.create_signed_url.side_effect = RuntimeError("fail")
    with patch("uploads.service.admin", bad_admin):
        assert await create_signed_url("k") == ""

    # read_uploads: > MAX_FILES -> 422, empty file -> 422
    too_many = [UploadFile(file=BytesIO(b"x"), filename=f"f{i}.pdf") for i in range(MAX_FILES + 1)]
    with pytest.raises(HTTPException) as exc:
        await read_uploads(too_many)
    assert exc.value.status_code == 422

    empty_file = [UploadFile(file=BytesIO(b""), filename="empty.pdf")]
    with pytest.raises(HTTPException) as exc:
        await read_uploads(empty_file)
    assert exc.value.status_code == 422

    # validate_seed_url hostname empty
    ok, reason = validate_seed_url("https://")
    assert ok is False and "hostname" in (reason or "")

    # store_files: cleanup on upload error + cleanup on empty signed URL + success
    uid, mid, jid = uuid4(), uuid4(), uuid4()
    bucket_mock = MagicMock()
    bucket_mock.upload.side_effect = [None, RuntimeError("upload 2 failed")]
    bucket_mock.remove.side_effect = RuntimeError("cleanup failed")
    admin_mock = MagicMock()
    admin_mock.storage.from_.return_value = bucket_mock
    with (
        patch("uploads.service.admin", admin_mock),
        patch("uploads.service.create_signed_url", new_callable=AsyncMock, return_value="https://signed"),
    ):
        with pytest.raises(HTTPException) as exc:
            await store_files(uid, mid, jid, [("a.pdf", "application/pdf", b"1"), ("b.pdf", "application/pdf", b"2")])
        assert exc.value.status_code == 502

    bucket_mock.upload.side_effect = None
    with (
        patch("uploads.service.admin", admin_mock),
        patch("uploads.service.create_signed_url", new_callable=AsyncMock, return_value=""),
    ):
        with pytest.raises(HTTPException) as exc:
            await store_files(uid, mid, jid, [("a.pdf", "application/pdf", b"1")])
        assert exc.value.status_code == 502

    with (
        patch("uploads.service.admin", admin_mock),
        patch("uploads.service.create_signed_url", new_callable=AsyncMock, return_value="https://signed"),
    ):
        stored = await store_files(uid, mid, jid, [("a.pdf", "application/pdf", b"1")])
        assert len(stored) == 1

    # _list_storage_prefix_recursive: non-list page, empty page, missing name, duplicate folder skip
    b_list = MagicMock()
    b_list.list.side_effect = [
        [{"name": "", "id": "1"}, {"name": "sub", "id": None}, {"name": "sub", "id": None}],
        [],
    ]
    keys = await _list_storage_prefix_recursive(b_list, "root")
    assert keys == set()

    b_list2 = MagicMock()
    b_list2.list.side_effect = ["not-a-list"]
    assert await _list_storage_prefix_recursive(b_list2, "root") == set()

    # delete_map_storage_files bucket.remove failure -> RuntimeError (lines 343-345)
    from uploads.service import delete_map_storage_files

    rm_fail_bucket = MagicMock()
    rm_fail_bucket.list.return_value = [{"name": "file.pdf", "id": "1"}]
    rm_fail_bucket.remove.side_effect = RuntimeError("remove failed")
    rm_fail_admin = MagicMock()
    rm_fail_admin.storage.from_.return_value = rm_fail_bucket
    with patch("uploads.service.admin", rm_fail_admin), pytest.raises(RuntimeError, match="Storage deletion failed"):
        await delete_map_storage_files(uid, mid, pool=None)

    # _fetch_seed_storage_keys with storage_path fallback
    pool = _make_mock_pool()
    pool.fetch.return_value = [{"storage_path": "p/1"}]
    assert await _fetch_seed_storage_keys(pool, "SELECT ...", mid) == {"p/1"}

    # snapshots/service.py uncovered lines: 112, 123, 160, 169-170, 181, 186
    e_del, e_upd = uuid4(), uuid4()
    n1, n2 = uuid4(), uuid4()
    pool.fetch.side_effect = [
        [{"id": n1}],  # existing_node_rows
        [{"id": e_del}, {"id": e_upd}],  # existing_edge_rows
    ]
    with (
        patch("snapshots.service.update_map_node", new_callable=AsyncMock),
        patch("snapshots.service.update_map_edge", new_callable=AsyncMock) as mock_upd_edge,
        patch("snapshots.service.create_map_edge", new_callable=AsyncMock),
    ):
        await restore_snapshot_data_to_map(
            pool,
            mid,
            {
                "nodes": [{"id": str(n1), "label": "N1"}],
                "edges": [{"id": str(e_upd), "source_node_id": str(n1), "target_node_id": str(n2)}],
            },
        )
        mock_upd_edge.assert_awaited_once()

    with patch("snapshots.service.assert_map_owner", new_callable=AsyncMock, return_value=False):
        assert await restore_snapshot_by_version_or_id(pool, mid, "1", uid) is None

    with patch("snapshots.service.assert_map_owner", new_callable=AsyncMock, return_value=True):
        assert await restore_snapshot_by_version_or_id(pool, mid, "not-int-or-uuid", uid) is None

    @asynccontextmanager
    async def fake_tx(_pool):
        yield pool

    snap_uuid = uuid4()
    with (
        patch("snapshots.service.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("snapshots.service.transaction", fake_tx),
        patch("snapshots.service.lock_map_for_mutation", new_callable=AsyncMock),
        patch("snapshots.service.get_map_snapshot", new_callable=AsyncMock, return_value=None),
    ):
        assert await restore_snapshot_by_version_or_id(pool, mid, str(snap_uuid), uid) is None

    with (
        patch("snapshots.service.assert_map_owner", new_callable=AsyncMock, return_value=True),
        patch("snapshots.service.transaction", fake_tx),
        patch("snapshots.service.lock_map_for_mutation", new_callable=AsyncMock),
        patch(
            "snapshots.service.get_snapshot_by_version",
            new_callable=AsyncMock,
            return_value={"graph": {"nodes": [], "edges": []}},
        ),
        patch(
            "snapshots.service.restore_snapshot_data_to_map",
            new_callable=AsyncMock,
            return_value={"nodes": [], "edges": []},
        ),
        patch("snapshots.service.create_map_snapshot", new_callable=AsyncMock),
    ):
        restored = await restore_snapshot_by_version_or_id(pool, mid, "1", uid)
        assert restored is not None

    # snapshots/routes.py lines 24 (no pool -> 503), 66 (not result -> 404)
    from core.supabase import current_user_id

    snap_app = FastAPI()
    snap_app.state.pool = None
    snap_app.dependency_overrides[current_user_id] = lambda: uid
    snap_app.include_router(snapshots_router)
    snap_client = TestClient(snap_app)
    assert snap_client.post(f"/maps/{mid}/snapshots/1/restore").status_code == 503
    snap_app.state.pool = pool
    with patch("snapshots.service.restore_snapshot_by_version_or_id", new_callable=AsyncMock, return_value=None):
        assert snap_client.post(f"/maps/{mid}/snapshots/1/restore").status_code == 404
