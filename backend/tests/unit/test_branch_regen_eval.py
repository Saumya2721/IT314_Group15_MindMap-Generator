"""Unit tests for the branch regeneration evaluation suite."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "evaluation" / "branch_regen_eval.py"
SPEC = importlib.util.spec_from_file_location("branch_regen_eval", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
branch_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(branch_eval)


def test_branch_regen_cases_dataset_is_valid_and_diverse() -> None:
    cases = branch_eval.load_branch_cases()
    assert len(cases) >= 8
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    assert any(case.get("expected_valid", True) for case in cases)
    assert any(not case.get("expected_valid", True) for case in cases)
    assert any(case.get("expected_preserved_descendants") for case in cases)


def test_branch_regen_eval_all_cases_pass() -> None:
    cases = branch_eval.load_branch_cases()
    report = branch_eval.evaluate_all_cases(cases)
    summary = report["summary"]

    assert summary["passed_cases"] == summary["total_cases"], report["cases"]
    assert summary["pass_rate"] == 1.0
    assert summary["total_unrelated_nodes_moved"] == 0
    assert summary["total_layout_collisions"] == 0
    assert summary["max_anchor_drift_px"] == 0.0
    assert summary["min_shared_descendant_preservation"] == 1.0
    assert summary["adversarial_rejection_rate"] == 1.0


def test_branch_regen_eval_detects_moved_unrelated_node_override() -> None:
    cases = branch_eval.load_branch_cases()
    first = cases[0]
    report = branch_eval.evaluate_all_cases([first])
    assert report["cases"][0]["passed"] is True

    # Inject a duplicate edge to an unknown target in an override on a positive case
    bad_override = {
        first["id"]: {
            "branch_edges": [
                {
                    "id": "90000000-0000-4000-8000-000000000001",
                    "source_node_id": first["target_node_id"],
                    "target_node_id": "00000000-0000-4000-8000-000000000999",
                    "label": "broken",
                }
            ]
        }
    }
    bad_report = branch_eval.evaluate_all_cases([first], external_outputs=bad_override)
    assert bad_report["cases"][0]["passed"] is False
    assert bad_report["cases"][0]["duplicate_or_dangling_edges"] > 0


def test_branch_regen_eval_baseline_deltas_and_cli(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    baseline_path = tmp_path / "baseline.json"

    exit_code = branch_eval.main(["--output", str(report_path)])
    assert exit_code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["pass_rate"] == 1.0

    baseline = {
        "summary": {
            "pass_rate": 0.75,
            "total_unrelated_nodes_moved": 2,
            "total_layout_collisions": 1,
        }
    }
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
    exit_code_with_base = branch_eval.main(["--baseline", str(baseline_path), "--output", str(report_path)])
    assert exit_code_with_base == 0
    updated = json.loads(report_path.read_text(encoding="utf-8"))
    assert updated["baseline_deltas"] == {
        "pass_rate_delta": 0.25,
        "unrelated_nodes_moved_delta": -2,
        "layout_collisions_delta": -1,
    }


def test_load_branch_cases_rejects_duplicate_ids(tmp_path: Path) -> None:
    dup_path = tmp_path / "dup.json"
    dup_path.write_text(json.dumps([{"id": "x"}, {"id": "x"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        branch_eval.load_branch_cases(dup_path)
