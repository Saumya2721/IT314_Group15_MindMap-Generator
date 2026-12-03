"""Test startup with optional dependencies and local environment overrides."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import Mock

import core.supabase
import dotenv
import main
import pytest

import db.repository


def load_isolated(name, source):
    spec = importlib.util.spec_from_file_location(name, source.__file__)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_supabase_module_defers_dependency_errors_until_client_creation(monkeypatch):
    monkeypatch.setitem(sys.modules, "jwt", None)
    monkeypatch.setitem(sys.modules, "supabase", None)
    module = load_isolated("core._optional_supabase", core.supabase)

    assert module._try_local_jwt_verify("header.payload.signature") is None
    with pytest.raises(RuntimeError, match="supabase package is not installed"):
        module.create_client("https://example.invalid", "test-key")


def test_repository_loads_without_mocking_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "unittest.mock", None)
    module = load_isolated("db._optional_mock", db.repository)
    assert module.AsyncMock is None and module.MagicMock is None


def test_startup_loads_existing_environment_candidates(monkeypatch):
    candidate = Path(main.__file__).resolve().parent / ".env"
    real_exists = Path.exists
    load = Mock()
    monkeypatch.setattr(Path, "exists", lambda path: path == candidate or real_exists(path))
    monkeypatch.setattr(dotenv, "load_dotenv", load)
    monkeypatch.setattr(dotenv, "find_dotenv", lambda: "")
    monkeypatch.setattr(sys, "path", sys.path.copy())

    load_isolated("core._env_supabase", core.supabase)
    load.assert_any_call(candidate)
    load.reset_mock()

    load_isolated("_env_main", main)
    load.assert_any_call(candidate)
