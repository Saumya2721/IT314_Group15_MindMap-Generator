"""Coverage tests for ingestion/*, seed/*, worker/*, and scripts/*."""

from __future__ import annotations

import asyncio
import io
import sys
import zipfile
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from callback.client import CallbackAlreadySent, JobCallbackClient
from config import get_settings
from contracts.models import (
    ChatIntent,
    ChatTurnResponse,
    FileRef,
    GenerationRequest,
    GenerationResult,
    JobType,
    NodeDraft,
)
from ingestion.extractors.base import (
    ExtractionTimeoutError,
    ExtractorSpec,
    FileSizeLimitExceededError,
    SeedExtractionError,
    UnsupportedMediaTypeError,
    detect_structural_cues,
)
from ingestion.extractors.docx import _map_docx_heading_level, extract_text_from_docx
from ingestion.extractors.image import (
    extract_text_from_image,
    extract_text_with_gemini,
    extract_text_with_openrouter,
    extract_text_with_tesseract,
    sniff_image_mime,
)
from ingestion.extractors.office_security import validate_office_archive
from ingestion.extractors.pdf import extract_pdf_outline, extract_text_from_pdf
from ingestion.extractors.pptx import extract_text_from_pptx
from ingestion.extractors.registry import ExtractorRegistry, extract_plain_text
from providers.decision_model import ClassifyResult
from seed.normalizer import SeedSubmission, UploadedFile, _classify_is_supported_upload, normalize_seed
from worker import files as worker_files
from worker import settings as worker_settings
from worker import tasks as worker_tasks

from tests.conftest import FakeDecisionModel, FakeLLMProvider, FakeVectorStore

# ---------------------------------------------------------------------------
# ingestion/extractors/* & ingestion/web_reader.py
# ---------------------------------------------------------------------------


def test_base_office_security_docx_pptx_pdf(monkeypatch):
    import ingestion.web_reader as wr

    assert "WebPageReaderTool" in wr.__all__
    assert detect_structural_cues("") == ""

    # office_security.py
    with pytest.raises(SeedExtractionError, match="empty"):
        validate_office_archive(b"")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.txt", "hi")
        zf.writestr("b.txt", "hi")
    with pytest.raises(SeedExtractionError, match="too many archive entries"):
        validate_office_archive(buf.getvalue(), max_entries=1)

    # Compression ratio guard (>5MB uncompressed with small compressed bytes)
    big_buf = io.BytesIO()
    with zipfile.ZipFile(big_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.xml", "A" * (6 * 1024 * 1024))
    with pytest.raises(SeedExtractionError, match="compression ratio"):
        validate_office_archive(big_buf.getvalue(), max_ratio=5.0)

    # [Content_Types].xml exception swallowed
    bad_ct_buf = io.BytesIO()
    with zipfile.ZipFile(bad_ct_buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "ok")
    with patch("zipfile.ZipFile.read", side_effect=RuntimeError("corrupt entry")):
        validate_office_archive(bad_ct_buf.getvalue())

    # docx.py
    assert _map_docx_heading_level("Subtitle") == 2
    valid_zip_buf = io.BytesIO()
    with zipfile.ZipFile(valid_zip_buf, "w") as zf:
        zf.writestr("dummy.txt", "not a docx")
    with pytest.raises(SeedExtractionError, match="Failed to parse Word document"):
        extract_text_from_docx(valid_zip_buf.getvalue())

    # Rich fake docx covering blank paragraphs, List Number, empty table row
    fake_docx = ModuleType("docx")
    fake_doc = SimpleNamespace(
        paragraphs=[
            SimpleNamespace(text="   ", style=None),
            SimpleNamespace(text="Step one", style=SimpleNamespace(name="List Number")),
        ],
        tables=[
            SimpleNamespace(
                rows=[
                    SimpleNamespace(cells=[SimpleNamespace(text=""), SimpleNamespace(text="")]),
                    SimpleNamespace(cells=[SimpleNamespace(text="Col1"), SimpleNamespace(text="Col2")]),
                ]
            )
        ],
    )
    fake_docx.Document = MagicMock(return_value=fake_doc)
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "docx", fake_docx)
        doc_txt = extract_text_from_docx(valid_zip_buf.getvalue())
    assert "1. Step one" in doc_txt
    assert "| Col1 | Col2 |" in doc_txt

    # pptx.py
    with pytest.raises(SeedExtractionError, match="Failed to parse PowerPoint presentation"):
        extract_text_from_pptx(valid_zip_buf.getvalue())

    fake_pptx = ModuleType("pptx")
    title_shape = SimpleNamespace(text="Slide Title", has_text_frame=False, has_table=False)
    text_shape = SimpleNamespace(
        has_text_frame=True,
        has_table=False,
        text_frame=SimpleNamespace(
            paragraphs=[
                SimpleNamespace(text="   ", level=0),
                SimpleNamespace(text="Bullet", level=1),
            ]
        ),
    )
    table_shape = SimpleNamespace(
        has_text_frame=False,
        has_table=True,
        table=SimpleNamespace(
            rows=[
                SimpleNamespace(cells=[SimpleNamespace(text="H1"), SimpleNamespace(text="H2")]),
                SimpleNamespace(cells=[SimpleNamespace(text=""), SimpleNamespace(text="")]),
                SimpleNamespace(cells=[SimpleNamespace(text="V1"), SimpleNamespace(text="V2")]),
            ]
        ),
    )

    class _Shapes(list):
        def __init__(self, items, title):
            super().__init__(items)
            self.title = title

    fake_prs = SimpleNamespace(
        slides=[SimpleNamespace(shapes=_Shapes([title_shape, text_shape, table_shape], title_shape))]
    )
    fake_pptx.Presentation = MagicMock(return_value=fake_prs)
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "pptx", fake_pptx)
        pptx_txt = extract_text_from_pptx(valid_zip_buf.getvalue())
    assert "Slide Title" in pptx_txt
    assert "| H1 | H2 |" in pptx_txt

    # pdf.py: extract_pdf_outline & extract_text_from_pdf error + TOC
    reader_toc = SimpleNamespace(
        outline=[
            {"/Title": "Chapter 1"},
            SimpleNamespace(title="   "),
            123,
        ],
        get_destination_page_number=MagicMock(side_effect=RuntimeError("no dest")),
    )
    toc = extract_pdf_outline(reader_toc)  # type: ignore[arg-type]
    assert "Chapter 1" in toc
    assert "123" in toc

    class _BrokenOutlineReader:
        @property
        def outline(self):
            raise RuntimeError("boom")

    assert extract_pdf_outline(_BrokenOutlineReader()) == ""  # type: ignore[arg-type]

    with pytest.raises(SeedExtractionError, match="Couldn't parse this PDF"):
        extract_text_from_pdf(b"not a pdf")

    fake_pypdf = ModuleType("pypdf")
    fake_page = SimpleNamespace(extract_text=lambda: "Page one content")
    fake_pdf_reader_inst = SimpleNamespace(
        is_encrypted=False,
        outline=[{"/Title": "Intro"}],
        get_destination_page_number=lambda item: 0,
        pages=[fake_page],
    )
    fake_pypdf.PdfReader = MagicMock(return_value=fake_pdf_reader_inst)
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "pypdf", fake_pypdf)
        pdf_txt = extract_text_from_pdf(b"%PDF-1.4")
    assert "## Table of Contents" in pdf_txt
    assert "Page one content" in pdf_txt


def test_image_extractor_and_registry(monkeypatch):
    # sniff_image_mime
    assert sniff_image_mime(b"\xff\xd8\xff") == "image/jpeg"
    assert sniff_image_mime(b"RIFF1234WEBP") == "image/webp"
    assert sniff_image_mime(b"GIF89a") == "image/gif"
    assert sniff_image_mime(b"BM123") == "image/bmp"
    assert sniff_image_mime(b"II*\x00") == "image/tiff"
    assert sniff_image_mime(b"unknown") == "image/png"

    # extract_text_with_tesseract error paths
    with pytest.raises(SeedExtractionError, match="readable image"):
        extract_text_with_tesseract(b"not-an-image")

    from PIL import Image

    img_buf = io.BytesIO()
    Image.new("RGB", (10, 10), color="white").save(img_buf, format="PNG")
    png_bytes = img_buf.getvalue()

    fake_pytesseract = ModuleType("pytesseract")
    fake_pytesseract.image_to_string = MagicMock(side_effect=[RuntimeError("tesseract missing"), "OCR Extracted Text"])
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "pytesseract", fake_pytesseract)
        with pytest.raises(SeedExtractionError, match="OCR failed"):
            extract_text_with_tesseract(png_bytes)
        assert extract_text_with_tesseract(png_bytes) == "OCR Extracted Text"

    with patch("PIL.Image.open", side_effect=OSError("io err")):
        with pytest.raises(SeedExtractionError, match="Couldn't open"):
            extract_text_with_tesseract(png_bytes)
        with pytest.raises(SeedExtractionError, match="Couldn't open"):
            extract_text_from_image(png_bytes)

    # extract_text_with_gemini model fallback loop
    fake_genai = ModuleType("google.genai")
    fake_types = ModuleType("google.genai.types")
    fake_types.Part = SimpleNamespace(from_bytes=lambda **k: "part")
    fake_client = MagicMock()
    fake_client.models.generate_content.side_effect = RuntimeError("quota")
    fake_genai.Client = MagicMock(return_value=fake_client)
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "google.genai", fake_genai)
        m.setitem(sys.modules, "google.genai.types", fake_types)
        with pytest.raises(RuntimeError, match="quota"):
            extract_text_with_gemini(png_bytes, "image/png", "gemini-x", "key")

    # extract_text_with_openrouter missing key
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        extract_text_with_openrouter(png_bytes, "image/png", "m", "")

    # extract_text_from_image openrouter success + tesseract fallback exception
    with patch("ingestion.extractors.image.extract_text_with_openrouter", return_value="## Diagram\n- Node A"):
        out = extract_text_from_image(png_bytes, extractor="openrouter")
        assert "Diagram" in out

    with (
        patch("ingestion.extractors.image.extract_text_with_openrouter", side_effect=RuntimeError("or fail")),
        patch("ingestion.extractors.image.extract_text_with_tesseract", side_effect=RuntimeError("tess fail")),
    ):
        with pytest.raises(SeedExtractionError, match="No readable text"):
            extract_text_from_image(png_bytes, extractor="openrouter")

    # registry.py
    with pytest.raises(SeedExtractionError, match="empty"):
        extract_plain_text(b"   ")
    assert "café" in extract_plain_text("café".encode("cp1252"))

    # Force all 4 encodings to fail to cover lines 40-43 (utf-16 with invalid surrogate / or mock decode)
    # Actually latin-1 decodes any byte sequence 0x00-0xFF, so mock bytes-like decode for lines 40-43
    class _WeirdBytes(bytes):
        def decode(self, encoding="utf-8", errors="strict"):
            if errors == "strict":
                raise UnicodeDecodeError(encoding, b"", 0, 1, "bad")
            return "recovered"

    assert extract_plain_text(_WeirdBytes(b"x")) == "recovered"

    reg = ExtractorRegistry()
    spec = ExtractorSpec(
        name="custom",
        mime_types=("text/custom",),
        extensions=("cst",),
        asset_type="text",
        max_size_bytes=10,
        timeout_seconds=0.05,
        handler=lambda d: "ok",
    )
    reg.register(spec)
    assert reg.get_max_size("text/custom") == 10
    assert reg.get_max_size("text/missing") == 25 * 1024 * 1024
    assert reg.unregister("custom") is True
    assert reg.unregister("custom") is False

    # _run_handler_with_fallback empty & both failing
    spec_fb = ExtractorSpec(
        name="fb",
        mime_types=("text/fb",),
        extensions=(".fb",),
        asset_type="text",
        max_size_bytes=100,
        timeout_seconds=1.0,
        handler=lambda d: "   ",
        fallback_handler=lambda d: (_ for _ in ()).throw(RuntimeError("fb boom")),
    )
    reg.register(spec_fb)
    with pytest.raises(SeedExtractionError, match="Both primary and fallback"):
        reg.extract(b"abc", mime_type="text/fb")

    spec_empty = ExtractorSpec(
        name="emp",
        mime_types=("text/emp",),
        extensions=(".emp",),
        asset_type="text",
        max_size_bytes=100,
        timeout_seconds=1.0,
        handler=lambda d: "",
    )
    reg.register(spec_empty)
    with pytest.raises(SeedExtractionError, match="No readable text"):
        reg.extract(b"abc", mime_type="text/emp")

    # Primary raises non-SeedExtractionError with no fallback -> wrapped in SeedExtractionError (registry.py:184)
    spec_crash = ExtractorSpec(
        name="crash",
        mime_types=("text/crash",),
        extensions=(".cr",),
        asset_type="text",
        max_size_bytes=100,
        timeout_seconds=1.0,
        handler=lambda d: (_ for _ in ()).throw(RuntimeError("unexpected parser crash")),
    )
    reg.register(spec_crash)
    with pytest.raises(SeedExtractionError, match="Extraction failed for crash"):
        reg.extract(b"abc", mime_type="text/crash")

    # aextract_with_spec guards & async handler + timeout
    async def _run_async_reg():
        with pytest.raises(SeedExtractionError, match="empty"):
            await reg.aextract_with_spec(b"", mime_type="text/emp")
        with pytest.raises(UnsupportedMediaTypeError):
            await reg.aextract_with_spec(b"x", mime_type="application/unknown")

        reg.register(
            ExtractorSpec(
                name="small",
                mime_types=("text/small",),
                extensions=(".sm",),
                asset_type="text",
                max_size_bytes=2,
                timeout_seconds=0.02,
                handler=lambda d: "ok",
            )
        )
        with pytest.raises(FileSizeLimitExceededError):
            await reg.aextract_with_spec(b"12345", mime_type="text/small")

        async def _async_handler(d: bytes, **kw) -> str:
            await asyncio.sleep(0.1)
            return "async ok"

        reg.register(
            ExtractorSpec(
                name="asy",
                mime_types=("text/asy",),
                extensions=(".asy",),
                asset_type="text",
                max_size_bytes=100,
                timeout_seconds=0.02,
                handler=_async_handler,
            )
        )
        with pytest.raises(ExtractionTimeoutError):
            await reg.aextract_with_spec(b"x", mime_type="text/asy")

    asyncio.run(_run_async_reg())


# ---------------------------------------------------------------------------
# seed/normalizer.py & worker/files.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seed_normalizer_and_worker_files(monkeypatch):
    dm_implausible = MagicMock()
    dm_implausible.classify = AsyncMock(return_value=ClassifyResult(label="implausible", confidence=0.9))
    assert await _classify_is_supported_upload(dm_implausible, "a.txt", "text/plain", 10) is False

    dm_err = MagicMock()
    dm_err.classify = AsyncMock(side_effect=RuntimeError("dm down"))
    assert await _classify_is_supported_upload(dm_err, "a.txt", "text/plain", 10) is True

    # normalize_seed rejection paths + image_extractor + seed_url empty/error
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (5, 5)).save(buf, format="PNG")
    png = buf.getvalue()

    files = [
        UploadedFile(file_name="empty.txt", mime_type="text/plain", data=b""),
        UploadedFile(file_name="huge.txt", mime_type="text/plain", data=b"x" * (26 * 1024 * 1024)),
        UploadedFile(file_name="bad.exe", mime_type="application/x-msdownload", data=b"MZ"),
        UploadedFile(file_name="rejected.txt", mime_type="text/plain", data=b"abc"),
    ]
    # Also test plausible image with image_extractor option
    dm_mixed = MagicMock()
    dm_mixed.classify = AsyncMock(
        side_effect=[
            ClassifyResult(label="implausible", confidence=0.9),
            ClassifyResult(label="plausible", confidence=0.9),
        ]
    )
    files.append(UploadedFile(file_name="pic.png", mime_type="image/png", data=png))

    with (
        patch("ingestion.extractors.image.extract_text_with_openrouter", return_value="## Extracted Image"),
        patch("seed.normalizer.fetch_web_page_async", AsyncMock(return_value=("   ", None))),
    ):
        norm = await normalize_seed(
            submission=SeedSubmission(topic="Fallback Topic", ideas=None, files=files, seed_url="https://example.com"),
            decision_model=dm_mixed,
            image_extractor="openrouter",
        )
    assert len(norm.rejected_files) == 5  # empty, huge, bad, rejected, Seed URL
    assert "Extracted Image" in norm.combined_text

    # worker/files.py
    ref_ok = FileRef(file_name="a.txt", mime_type="text/plain", url="https://files.test/a.txt", storage_key="k1")
    ref_bad = FileRef(file_name="b.txt", mime_type="text/plain", url="https://files.test/b.txt", storage_key="k2")

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            if "b.txt" in url:
                raise httpx.ConnectError("404")
            return httpx.Response(200, content=b"hello", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    fetched, failed = await worker_files.fetch_all([ref_ok, ref_bad])
    assert len(fetched) == 1 and fetched[0].data == b"hello"
    assert len(failed) == 1 and failed[0][0] == "b.txt"


# ---------------------------------------------------------------------------
# worker/settings.py & worker/tasks.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_settings_startup_shutdown(monkeypatch):
    # Production guard raises when secret missing/default
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("INTERNAL_SERVICE_KEY", "short")
    with pytest.raises(RuntimeError, match="Production worker credentials"):
        await worker_settings.on_startup({})

    monkeypatch.setenv("ENVIRONMENT", "development")
    fake_dcm_inst = MagicMock()
    fake_dcm_inst.load_initial = AsyncMock()
    fake_dcm_inst.start_background_refresh = MagicMock()
    fake_dcm_inst.stop_background_refresh = AsyncMock()
    fake_dcm_inst.prompt_manager = MagicMock()
    fake_dcm_inst.get_llm_provider = MagicMock(return_value=FakeLLMProvider())

    fake_dc_mod = ModuleType("dynamic_config")
    fake_dc_mod.DynamicConfigManager = MagicMock(return_value=fake_dcm_inst)
    monkeypatch.setitem(sys.modules, "dynamic_config", fake_dc_mod)
    monkeypatch.setattr(worker_settings, "get_embedding_provider", MagicMock(return_value=MagicMock(model_name="emb")))
    monkeypatch.setattr(worker_settings, "PineconeVectorStore", MagicMock(return_value=MagicMock()))
    monkeypatch.setattr(worker_settings, "build_tool_registry", MagicMock(return_value={}))
    monkeypatch.setattr(worker_settings, "configure_langsmith", MagicMock())

    ctx: dict = {"redis": None}
    await worker_settings.on_startup(ctx)
    assert "llm" in ctx
    await worker_settings.on_shutdown(ctx)
    fake_dcm_inst.stop_background_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_tasks_remaining_branches(monkeypatch):
    # worker.tasks.__getattr__
    ws = worker_tasks.WorkerSettings
    assert ws is worker_settings.WorkerSettings
    with pytest.raises(AttributeError):
        _ = worker_tasks.NoSuchAttr

    # delete_account_map_vectors
    vs = MagicMock()
    vs.delete_namespace = AsyncMock()
    mid = uuid4()
    await worker_tasks.delete_account_map_vectors({"vector_store": vs}, [str(mid)])
    vs.delete_namespace.assert_awaited_once_with(str(mid))

    # _send_terminal: CallbackAlreadySent & complete failing -> fallback fail failing
    cb_already = MagicMock()
    cb_already.progress = AsyncMock(side_effect=CallbackAlreadySent("dup"))
    res_ok = GenerationResult(job_id=uuid4(), map_id=uuid4(), status="completed")
    await worker_tasks._send_terminal(cb_already, res_ok)

    cb_broken = MagicMock()
    cb_broken.progress = AsyncMock(side_effect=RuntimeError("net err"))
    cb_broken.fail = AsyncMock(side_effect=RuntimeError("fail err"))
    await worker_tasks._send_terminal(cb_broken, res_ok)

    # _run_regenerate_node branch_nodes lookup + branch_context object + dict parent_edge
    nid = uuid4()
    node = NodeDraft(id=nid, label="Target", node_type="concept", sources=[])
    req = GenerationRequest.model_construct(
        job_id=uuid4(),
        map_id=uuid4(),
        job_type=JobType.REGENERATE_NODE,
        target_node_id=nid,
        selected_node=None,
        branch_nodes=[],
        branch_edges=[],
        ancestor_labels=[],
        comment=None,
        regeneration_instruction=None,
        instruction=None,
        user_id=None,
        branch_context={"branch_nodes": [node.model_dump()], "parent_edge": {"source_node_id": str(uuid4())}},
        callback_base_url="http://localhost:8000",
        callback_token="tok",
    )
    with patch(
        "worker.tasks.run_regenerate_node",
        AsyncMock(return_value={"status": "completed", "nodes": [node], "edges": []}),
    ):
        deps = SimpleNamespace(settings=get_settings())
        r_res = await worker_tasks._run_regenerate_node(req, "ns", deps)  # type: ignore[arg-type]
        assert r_res.status == "completed"

    # branch_context as object with preserved_descendant_ids & parent_edges
    req2 = GenerationRequest(
        job_id=uuid4(),
        map_id=uuid4(),
        job_type=JobType.REGENERATE_NODE,
        selected_node=node,
        callback_base_url="http://localhost:8000",
        callback_token="tok",
    )
    req2.branch_context = SimpleNamespace(preserved_descendant_ids=[uuid4()], parent_edges=[{"source_node_id": "x"}])  # type: ignore[assignment]
    with patch(
        "worker.tasks.run_regenerate_node",
        AsyncMock(return_value={"status": "completed", "nodes": [node], "edges": []}),
    ):
        r_res2 = await worker_tasks._run_regenerate_node(req2, "ns", deps)  # type: ignore[arg-type]
        assert r_res2.status == "completed"

    # _run unsupported job_type
    bad_req = GenerationRequest.model_construct(job_id=uuid4(), map_id=uuid4(), job_type="unknown_type", files=[])
    with pytest.raises(NotImplementedError):
        await worker_tasks._run(bad_req, "ns", deps)  # type: ignore[arg-type]

    # generate_mindmap populating user_id from check_status & firing memory extraction
    owner_id = uuid4()
    fake_cb = MagicMock(spec=JobCallbackClient)
    fake_cb.check_status = AsyncMock(return_value={"already_terminal": False, "owner_id": str(owner_id)})
    fake_cb.progress = AsyncMock()
    fake_cb.complete = AsyncMock()
    fake_cb.aclose = AsyncMock()

    monkeypatch.setattr(worker_tasks, "retrieve_and_inject_memories", AsyncMock(return_value=("", [])))
    monkeypatch.setattr(
        worker_tasks,
        "_run",
        AsyncMock(return_value=GenerationResult(job_id=uuid4(), map_id=uuid4(), status="completed")),
    )
    ff_mock = MagicMock()
    monkeypatch.setattr(worker_tasks, "fire_and_forget_memory_extraction", ff_mock)

    ctx = {
        "settings": get_settings(),
        "llm": FakeLLMProvider(),
        "decision_model": FakeDecisionModel(),
        "embedding_provider": MagicMock(),
        "vector_store": FakeVectorStore(),
        "tools": {},
        "callback": fake_cb,
    }
    gen_payload = {
        "job_id": str(uuid4()),
        "map_id": str(uuid4()),
        "job_type": "generate",
        "topic": "AI",
        "callback_base_url": "http://localhost:8000",
        "callback_token": "tok",
    }
    out = await worker_tasks.generate_mindmap(ctx, gen_payload)
    assert out["status"] == "completed"
    ff_mock.assert_called_once()

    # chat_turn_task: owner_id lookup + empty-answer fallbacks + summarization error + fail_chat error
    fake_cb_chat = MagicMock(spec=JobCallbackClient)
    fake_cb_chat.check_status = AsyncMock(return_value={"owner_id": str(owner_id)})
    fake_cb_chat.complete_chat = AsyncMock()
    fake_cb_chat.fail_chat = AsyncMock(side_effect=RuntimeError("fail_chat down"))
    fake_cb_chat.aclose = AsyncMock()
    ctx_chat = {**ctx, "callback": fake_cb_chat}

    for intent_val, expected_sub in [
        (ChatIntent.QUESTION, "reviewed the mind map"),
        (ChatIntent.REGEN_NODE, "specific changes"),
        (ChatIntent.SMALL_TALK, "could not generate a response"),
    ]:
        monkeypatch.setattr(
            worker_tasks,
            "run_chat_turn",
            AsyncMock(return_value=ChatTurnResponse(intent=intent_val, answer="", needs_clarification=False)),
        )
        with patch("chat.memory.summarize_conversation", AsyncMock(side_effect=RuntimeError("summ err"))):
            chat_out = await worker_tasks.chat_turn_task(
                ctx_chat,
                {
                    "job_id": str(uuid4()),
                    "map_id": str(uuid4()),
                    "message": "hi",
                    "history": [{"role": "user", "content": f"m{i}"} for i in range(6)],
                    "callback_base_url": "http://localhost:8000",
                    "callback_token": "tok",
                },
            )
            assert chat_out["intent"] == intent_val.value
            assert expected_sub in fake_cb_chat.complete_chat.call_args.kwargs["assistant_message"]

    # Unhandled exception in chat_turn_task where fail_chat also raises
    monkeypatch.setattr(worker_tasks, "run_chat_turn", AsyncMock(side_effect=RuntimeError("turn crash")))
    err_out = await worker_tasks.chat_turn_task(
        ctx_chat,
        {
            "job_id": str(uuid4()),
            "map_id": str(uuid4()),
            "message": "hi",
            "callback_base_url": "http://localhost:8000",
            "callback_token": "tok",
        },
    )
    assert "turn crash" in err_out["error"]


# ---------------------------------------------------------------------------
# scripts/create_pinecone_index.py & scripts/run_local.py
# ---------------------------------------------------------------------------


def test_scripts_create_pinecone_index_and_run_local(monkeypatch, capsys):
    import scripts.create_pinecone_index as cpi
    import scripts.run_local as rl

    fake_pc = MagicMock()
    fake_pc.list_indexes.return_value = [{"name": get_settings().pinecone.index_name}]
    fake_pinecone_mod = ModuleType("pinecone")
    fake_pinecone_mod.Pinecone = MagicMock(return_value=fake_pc)
    fake_pinecone_mod.ServerlessSpec = MagicMock()
    monkeypatch.setitem(sys.modules, "pinecone", fake_pinecone_mod)

    cpi.main()
    assert "already exists" in capsys.readouterr().out

    fake_pc.list_indexes.return_value = []
    cpi.main()
    fake_pc.create_index.assert_called_once()
    assert "Created index" in capsys.readouterr().out

    # scripts/run_local.py
    monkeypatch.setattr(rl, "get_llm_provider", MagicMock(return_value=FakeLLMProvider()))
    monkeypatch.setattr(rl, "get_decision_model", MagicMock(return_value=FakeDecisionModel()))
    monkeypatch.setattr(rl, "get_embedding_provider", MagicMock(return_value=MagicMock(dimension=3)))
    monkeypatch.setattr(rl, "PineconeVectorStore", MagicMock(return_value=FakeVectorStore()))
    monkeypatch.setattr(rl, "build_tool_registry", MagicMock(return_value={}))
    monkeypatch.setattr(
        rl,
        "normalize_seed",
        AsyncMock(return_value=SimpleNamespace(combined_text="Normalized topic")),
    )
    monkeypatch.setattr(rl, "reconstruct_seed_from_namespace", AsyncMock(return_value="Reconstructed seed"))
    monkeypatch.setattr(
        rl,
        "run_generation",
        AsyncMock(return_value={"status": "failed", "nodes": [], "edges": [], "error_message": "bad"}),
    )

    mid = str(uuid4())
    monkeypatch.setattr(sys, "argv", ["run_local.py", "generate", mid, "--topic", "AI"])
    asyncio.run(rl.main())
    out1 = capsys.readouterr().out
    assert "status=failed" in out1 and "error=bad" in out1

    monkeypatch.setattr(sys, "argv", ["run_local.py", "regenerate", mid, "--instruction", "Expand"])
    asyncio.run(rl.main())
    out2 = capsys.readouterr().out
    assert "status=failed" in out2
