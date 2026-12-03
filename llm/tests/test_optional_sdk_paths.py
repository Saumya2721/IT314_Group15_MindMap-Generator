"""Optional SDK failures and standalone worker import paths."""

import runpy
import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from ingestion.extractors.base import SeedExtractionError
from ingestion.extractors.docx import extract_text_from_docx
from ingestion.extractors.image import extract_text_with_gemini, extract_text_with_tesseract
from ingestion.extractors.pdf import extract_text_from_pdf
from ingestion.extractors.pptx import extract_text_from_pptx
from rag.pinecone_store import PineconeVectorStore
from research.dedup import canonicalize_url
from scripts import create_pinecone_index


@pytest.mark.parametrize(
    ("package", "extract", "message"),
    [
        ("docx", extract_text_from_docx, "python-docx not installed"),
        ("pptx", extract_text_from_pptx, "python-pptx not installed"),
        ("pypdf", extract_text_from_pdf, "pypdf not installed"),
    ],
)
def test_document_extractor_explains_missing_sdk(monkeypatch, package, extract, message):
    seed = BytesIO()
    with ZipFile(seed, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types />")
    monkeypatch.setitem(sys.modules, package, None)
    with pytest.raises(RuntimeError, match=message):
        extract(seed.getvalue())


def test_missing_vision_sdks_have_actionable_errors(monkeypatch):
    import google

    monkeypatch.setitem(sys.modules, "pytesseract", None)
    monkeypatch.setitem(sys.modules, "google.genai", None)
    monkeypatch.setitem(sys.modules, "google.genai.types", None)
    monkeypatch.delattr(google, "genai", raising=False)
    with pytest.raises(SeedExtractionError, match="OCR support unavailable"):
        extract_text_with_tesseract(b"sample")
    with pytest.raises(RuntimeError, match="google-genai not installed"):
        extract_text_with_gemini(b"sample", "image/png", "gemini-test", "test-key")


def test_pinecone_sdk_is_required_for_store_and_index_cli(monkeypatch):
    monkeypatch.setitem(sys.modules, "pinecone", None)
    monkeypatch.setattr(create_pinecone_index, "load_dotenv", Mock())
    with pytest.raises(RuntimeError, match="pinecone package not installed"):
        PineconeVectorStore("test", "test-index")
    with pytest.raises(RuntimeError, match="pinecone package not installed"):
        create_pinecone_index.main()


@pytest.mark.parametrize(
    "entry",
    ["scripts/create_pinecone_index.py", "scripts/run_local.py", "worker/settings.py", "worker/tasks.py"],
)
def test_standalone_entry_restores_worker_source_path(monkeypatch, entry):
    source = Path(__file__).resolve().parents[1] / "mindmap_llm"
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(source)])
    if entry.startswith("worker/"):
        monkeypatch.setenv("LANGSMITH_TRACING", "false")
    runpy.run_path(str(source / entry))
    assert sys.path[0] == str(source)


def test_web_reader_can_import_and_parse_without_lxml(monkeypatch):
    source = Path(__file__).resolve().parents[1] / "mindmap_llm" / "tools" / "web_reader.py"
    monkeypatch.setitem(sys.modules, "lxml.html", None)
    module = runpy.run_path(str(source))
    assert module["lxml"] is None
    markdown, title = module["html_to_markdown"]("<title>Tree</title><h1>Roots</h1>")
    assert title == "Tree"
    assert "Roots" in markdown


def test_malformed_url_has_a_stable_deduplication_key():
    assert canonicalize_url(" HTTPS://[invalid/ ") == "https://[invalid"
