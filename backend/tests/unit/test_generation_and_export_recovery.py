import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import httpx
import pytest
from services import export_service, runner
from services.export_service import ExportConversionAdapter, ExportConversionError

from db.repository import ActiveJobAlreadyExists


@pytest.fixture
def conversion_client(monkeypatch):
    def configure(*responses):
        client_type = httpx.AsyncClient
        calls = Mock(side_effect=responses)
        transport = httpx.MockTransport(calls)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs))
        monkeypatch.setattr(export_service.asyncio, "sleep", AsyncMock())
        return calls

    return configure


@pytest.mark.asyncio
async def test_svg_can_be_returned_directly_without_a_remote_converter(conversion_client):
    requests = conversion_client()
    adapter = ExportConversionAdapter()
    svg = "<svg><text>Résumé</text></svg>"
    assert await adapter.convert(svg, "SVG") == svg.encode()
    requests.assert_not_called()
    assert export_service.get_export_adapter() is export_service.get_export_adapter()


@pytest.mark.asyncio
async def test_converter_retries_transient_http_failures_and_preserves_the_requested_format(conversion_client):
    requests = conversion_client(httpx.Response(503), httpx.Response(200, content=b"%PDF-test"))
    adapter = ExportConversionAdapter("https://converter.example.org/convert", timeout_seconds=4, max_retries=1)

    assert await adapter.convert("<svg/>", "PDF", scale=3) == b"%PDF-test"
    assert requests.call_count == 2
    request = requests.call_args.args[0]
    assert request.url.path == "/convert"
    assert json.loads(request.content) == {"svg": "<svg/>", "format": "pdf", "scale": 3}
    assert request.extensions["timeout"]["read"] == 4
    export_service.asyncio.sleep.assert_awaited_once_with(0.3)


@pytest.mark.asyncio
async def test_converter_stops_retrying_after_a_timeout_and_upstream_error(conversion_client):
    requests = conversion_client(httpx.ReadTimeout("converter timed out"), httpx.Response(504, text="upstream timeout"))
    adapter = ExportConversionAdapter("https://converter.example.org/convert", max_retries=1)
    with pytest.raises(ExportConversionError, match=r"after 2 attempts: .*504"):
        await adapter.convert("<svg/>", "png")
    assert requests.call_count == 2


@pytest.mark.asyncio
async def test_nonretryable_converter_errors_are_returned_immediately(conversion_client):
    requests = conversion_client(httpx.Response(400, text="bad SVG"))
    adapter = ExportConversionAdapter("https://converter.example.org/convert", max_retries=2)
    with pytest.raises(ExportConversionError, match="400: bad SVG"):
        await adapter.convert("<svg/>", "png")
    requests.assert_called_once()
    export_service.asyncio.sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("updated", [0, 1])
async def test_job_failure_updates_the_active_job_or_creates_a_failed_record(updated):
    map_id = uuid4()
    pool = MagicMock()
    execute = AsyncMock(side_effect=[f"UPDATE {updated}", "INSERT 0 1"])
    pool.acquire.return_value.__aenter__.return_value = SimpleNamespace(execute=execute)

    await runner.record_failure(pool, map_id, "regenerate_full")

    update = execute.await_args_list[0].args
    assert "status IN ('pending', 'running')" in update[0]
    assert update[1:] == (map_id, runner.FAIL_MESSAGE)
    assert execute.await_count == (2 if updated == 0 else 1)
    if updated == 0:
        insert = execute.await_args_list[1].args
        assert "INSERT INTO public.generation_jobs" in insert[0]
        assert insert[1:] == (map_id, "regenerate_full", runner.FAIL_MESSAGE)


@pytest.mark.asyncio
@pytest.mark.parametrize("usable", [True, False])
async def test_generation_delivers_bounded_extracted_context_and_accepts_unusable_files(monkeypatch, usable):
    files = [object()]
    submission = SimpleNamespace(topic="Graphs", ideas="Shortest paths", files=files)
    seed_factory = Mock(return_value=object())
    normalizer = AsyncMock(
        return_value=SimpleNamespace(combined_text="x" * (runner.MAX_CONTEXT_CHARS + 10)),
        side_effect=None if usable else runner.NoUsableSeedContent("empty"),
    )
    monkeypatch.setattr(runner, "SeedSubmission", seed_factory)
    monkeypatch.setattr(runner, "normalize_seed", normalizer)
    generate = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(mindmap_service=SimpleNamespace(generate=generate)))
    map_id, user_id, job_id = uuid4(), uuid4(), uuid4()

    await runner.run_generate(
        app, map_id=map_id, user_id=user_id, submission=submission, detail_level="balanced", job_id=job_id
    )

    seed_factory.assert_called_once_with(topic=None, ideas=None, files=files)
    normalizer.assert_awaited_once_with(submission=seed_factory.return_value)
    generate.assert_awaited_once_with(
        map_id=map_id,
        user_id=user_id,
        topic="Graphs",
        ideas="Shortest paths",
        detail_level="balanced",
        context="x" * runner.MAX_CONTEXT_CHARS if usable else None,
        existing_job_id=job_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("duplicate", [False, True])
@pytest.mark.parametrize("mode", ["generate", "regenerate_full"])
async def test_generation_crashes_are_recorded_but_existing_jobs_are_left_active(monkeypatch, duplicate, mode):
    map_id, user_id, job_id = uuid4(), uuid4(), uuid4()
    error = ActiveJobAlreadyExists() if duplicate else RuntimeError("worker error")
    task = AsyncMock(side_effect=error)
    service = SimpleNamespace(generate=task, regenerate_full=task)
    db_pool = object()
    app = SimpleNamespace(state=SimpleNamespace(generation=service, pool=db_pool))
    record = AsyncMock(side_effect=OSError("DB disconnected"))
    monkeypatch.setattr(runner, "record_failure", record)
    if mode == "generate":
        await runner.run_generate(
            app, map_id=map_id, user_id=user_id, submission=SimpleNamespace(), detail_level="overview", job_id=job_id
        )
    else:
        await runner.run_regenerate(
            app, map_id=map_id, user_id=user_id, instruction="Add a branch", detail_level="overview", job_id=job_id
        )
    assert task.await_args.kwargs["existing_job_id"] == job_id
    if duplicate:
        record.assert_not_awaited()
    else:
        record.assert_awaited_once_with(db_pool, map_id, mode)


@pytest.mark.parametrize("bundled", [False, True])
def test_generator_loading_uses_installed_package_or_local_fallback(monkeypatch, bundled):
    import builtins
    import runpy
    from unittest.mock import Mock

    from services import generator

    standard_import = builtins.__import__
    application_imports = {
        "orchestration.prompts",
        "providers.base",
        "validation.schema",
    }
    prefixed_imports = {
        "mindmap_llm.orchestration.prompts": SimpleNamespace(
            GENERATION_SYSTEM_PROMPT="bundled prompt",
            JSONExtractionError=ValueError,
            build_generation_user_prompt=Mock(),
            extract_json_object=Mock(),
        ),
        "mindmap_llm.providers.base": SimpleNamespace(LLMProvider=object, Message=dict),
        "mindmap_llm.validation.schema": SimpleNamespace(ValidationFailure=ValueError, validate_draft=Mock()),
    }

    def load(name, globals=None, locals=None, fromlist=(), level=0):
        if globals and globals.get("__name__") == "generator_deployment_fixture":
            if name in application_imports:
                raise ImportError(f"{name} not installed as a top-level module")
            if name in prefixed_imports:
                if bundled:
                    return prefixed_imports[name]
                raise ImportError(f"{name} not available in backend-only deployment")
        return standard_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", load)
    module = runpy.run_path(generator.__file__, run_name="generator_deployment_fixture")
    if bundled:
        assert module["GENERATION_SYSTEM_PROMPT"] == "bundled prompt"
        assert module["validate_draft"] is prefixed_imports["mindmap_llm.validation.schema"].validate_draft
    else:
        prompt = module["build_generation_user_prompt"](
            "Tree growth",
            "detailed",
            ["soil moisture"],
            "Add roots",
            ["root missing"],
        )
        assert all(word in prompt for word in ("Tree growth", "detailed", "soil moisture", "Add roots", "root missing"))
        payload = module["extract_json_object"]('draft: {"nodes": [], "edges": []}')
        assert module["validate_draft"](payload) is payload
        with pytest.raises(module["JSONExtractionError"], match="No JSON object found"):
            module["extract_json_object"]("nothing structured")


@pytest.mark.asyncio
async def test_generator_reports_schema_error_after_bounded_attempts():
    from services.generator import MindMapGenerator

    llm = SimpleNamespace(
        generate=AsyncMock(return_value=SimpleNamespace(text='{"nodes": [], "edges": []}')),
    )
    generator = MindMapGenerator(llm=llm, max_tokens=128, max_retries=1)
    with pytest.raises(RuntimeError, match=r"after 2 attempts.*Last validation errors"):
        await generator.generate(topic="  Ecology  ", ideas="Forest", regeneration_instruction="Add food webs")
    assert llm.generate.await_count == 2
    for call_args in llm.generate.await_args_list:
        assert call_args.kwargs["max_tokens"] == 128
    prompt = llm.generate.await_args.args[0][0].content
    assert "Ecology" in prompt and "Forest" in prompt and "Add food webs" in prompt


def test_incremental_layout_skips_missing_nodes_and_keeps_existing_cards_stable():
    from services.generator import compute_incremental_layout

    parent = {"id": "root", "pos_x": 80, "pos_y": 80}
    blocker = {"id": "blocker", "pos_x": 80, "pos_y": 280}
    child = {"id": "child"}
    orphan = {"id": "orphan"}
    nodes = [parent, blocker, child, orphan]
    edges = [{"source": "root", "target": "child"}]
    compute_incremental_layout(nodes, edges, [])
    assert child == {"id": "child"}
    compute_incremental_layout(nodes, edges, ["missing", "child", "orphan"])
    assert parent == {"id": "root", "pos_x": 80, "pos_y": 80}
    assert blocker == {"id": "blocker", "pos_x": 80, "pos_y": 280}
    assert (child["pos_x"], child["pos_y"]) == (380, 280)
    assert orphan["pos_x"] > blocker["pos_x"]


def test_layout_reconstructs_invalid_coordinates_and_handles_rootless_drafts():
    from services.generator import compute_layout

    nodes = [{"id": "a", "pos_x": "invalid", "node_type": "root"}, {"id": "b", "node_type": "root"}]
    edges = [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}]
    compute_layout(nodes, edges)
    assert nodes[0]["pos_y"] < nodes[1]["pos_y"]
    for node in nodes:
        node.pop("node_type")
        node["pos_x"] = 0
        node["pos_y"] = 0
    compute_layout(nodes, edges)
    assert nodes[0]["pos_y"] < nodes[1]["pos_y"]


def test_branch_layout_places_descendants_below_an_implicit_parent():
    from services.generator import compute_branch_layout

    nodes = [{"id": "new-root"}, {"id": "new-child"}]
    edges = [{"source": "new-root", "target": "new-child"}]
    compute_branch_layout(
        target_node_id="existing",
        anchor_x=100,
        anchor_y=300,
        branch_nodes=[],
        branch_edges=[],
    )
    compute_branch_layout(
        target_node_id="existing",
        anchor_x=100,
        anchor_y=300,
        branch_nodes=nodes,
        branch_edges=edges,
    )
    assert nodes[0]["pos_y"] > 300
    assert nodes[1]["pos_y"] > nodes[0]["pos_y"]
