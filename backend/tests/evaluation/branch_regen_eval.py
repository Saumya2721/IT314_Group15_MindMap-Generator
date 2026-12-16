"""Offline evaluation suite for branch regeneration invariants.

Measures and verifies:
1. Unrelated-node position preservation & target anchoring (`compute_branch_layout`).
2. Shared-descendant & external-edge preservation (`get_removable_subtree_ids` + `replace_node_branch` merge semantics).
3. Post-merge DAG & edge validity (`validate_graph_structure`).

Usage (from backend/):
  python tests/evaluation/branch_regen_eval.py
  python tests/evaluation/branch_regen_eval.py --output tests/evaluation/branch_eval_report.json
  python tests/evaluation/branch_regen_eval.py --results path/to/results.json --baseline prev.json
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

_EVAL_DIR = Path(__file__).resolve().parent
_BACKEND_ROOT = _EVAL_DIR.parents[1]
_APP_ROOT = _BACKEND_ROOT / "app"
for _p in (str(_BACKEND_ROOT), str(_APP_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from maps.graph_validator import get_removable_subtree_ids, validate_graph_structure  # noqa: E402
from services.generator import _CARD_WIDTH, _ROW_HEIGHT, compute_branch_layout  # noqa: E402

DEFAULT_CASES_PATH = _EVAL_DIR / "branch_regen_cases.json"


def load_branch_cases(path: Path = DEFAULT_CASES_PATH) -> list[dict[str, Any]]:
    """Load and validate unique case IDs from a branch-regeneration benchmark JSON file."""
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected non-empty list of branch regeneration evaluation cases")
    ids = [str(case["id"]) for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate case IDs found in branch regeneration cases")
    return cases


def _edge_pair(edge: dict[str, Any]) -> tuple[str, str]:
    src = str(edge.get("source_node_id") or edge.get("source") or "")
    tgt = str(edge.get("target_node_id") or edge.get("target") or "")
    return src, tgt


def _simulate_branch_merge(case: dict[str, Any]) -> dict[str, Any]:
    """Execute real layout anchoring + subtree analysis + replace_node_branch merge rules."""
    target_id = str(case["target_node_id"])
    target_uuid = UUID(target_id)
    existing_nodes = copy.deepcopy(case["existing_nodes"])
    existing_edges = copy.deepcopy(case["existing_edges"])
    branch_nodes = copy.deepcopy(case["branch_nodes"])
    branch_edges = copy.deepcopy(case["branch_edges"])

    safe_to_delete, preserved = get_removable_subtree_ids(
        existing_edges,
        target_uuid,
        include_target=False,
    )
    safe_delete_strs = {str(x) for x in safe_to_delete}
    preserved_strs = {str(x) for x in preserved}

    retained_nodes = [n for n in existing_nodes if str(n["id"]) not in safe_delete_strs]
    target_row = next((n for n in existing_nodes if str(n["id"]) == target_id), None)
    if target_row is None:
        raise ValueError(f"Case {case['id']!r}: target_node_id {target_id!r} missing from existing_nodes")

    anchor_x = float(target_row.get("pos_x", 0.0))
    anchor_y = float(target_row.get("pos_y", 0.0))

    compute_branch_layout(
        target_node_id=target_id,
        anchor_x=anchor_x,
        anchor_y=anchor_y,
        branch_nodes=branch_nodes,
        branch_edges=branch_edges,
        retained_nodes=retained_nodes,
    )

    # Mirror replace_node_branch: exclude target (updated in place) and preserved shared descendants
    excluded_insert_ids = {target_id, *preserved_strs}
    new_branch_inserts = [n for n in branch_nodes if str(n["id"]) not in excluded_insert_ids]
    target_update = next((n for n in branch_nodes if str(n["id"]) == target_id), None)

    merged_nodes: list[dict[str, Any]] = []
    for node in retained_nodes:
        nid = str(node["id"])
        if nid == target_id and target_update is not None:
            updated = dict(node)
            updated["label"] = target_update.get("label", node.get("label"))
            if "description" in target_update:
                updated["description"] = target_update["description"]
            merged_nodes.append(updated)
        else:
            merged_nodes.append(dict(node))
    merged_nodes.extend(new_branch_inserts)

    # Mirror replace_node_branch edge deletion & reconciliation
    surviving_edges: list[dict[str, Any]] = []
    retained_pairs: set[tuple[str, str]] = set()
    for edge in existing_edges:
        src, tgt = _edge_pair(edge)
        if src == target_id:
            continue
        if src in safe_delete_strs and tgt in preserved_strs:
            continue
        if src in safe_delete_strs or tgt in safe_delete_strs:
            continue
        surviving_edges.append(dict(edge))
        retained_pairs.add((src, tgt))

    merged_edges = list(surviving_edges)
    seen_new_pairs: set[tuple[str, str]] = set()
    for edge in branch_edges:
        src, tgt = _edge_pair(edge)
        if not src or not tgt or src == tgt:
            continue
        if (src, tgt) in retained_pairs or (src, tgt) in seen_new_pairs:
            continue
        seen_new_pairs.add((src, tgt))
        merged_edges.append(dict(edge))

    return {
        "anchor_x": anchor_x,
        "anchor_y": anchor_y,
        "safe_delete_ids": safe_delete_strs,
        "preserved_ids": preserved_strs,
        "retained_nodes": retained_nodes,
        "new_branch_inserts": new_branch_inserts,
        "surviving_edges": surviving_edges,
        "merged_nodes": merged_nodes,
        "merged_edges": merged_edges,
    }


def evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
    """Run and score one branch-regeneration benchmark case."""
    sim = _simulate_branch_merge(case)
    target_id = str(case["target_node_id"])
    merged_nodes: list[dict[str, Any]] = sim["merged_nodes"]
    merged_edges: list[dict[str, Any]] = sim["merged_edges"]
    merged_by_id = {str(n["id"]): n for n in merged_nodes}

    # 1. Target anchoring & unrelated position preservation
    merged_target = merged_by_id.get(target_id)
    if merged_target is not None:
        dx_t = float(merged_target.get("pos_x", 0.0)) - round(sim["anchor_x"], 1)
        dy_t = float(merged_target.get("pos_y", 0.0)) - round(sim["anchor_y"], 1)
        anchor_drift_px = round(math.hypot(dx_t, dy_t), 3)
    else:
        anchor_drift_px = float("inf")

    unrelated_nodes_moved = 0
    for orig in sim["retained_nodes"]:
        oid = str(orig["id"])
        if oid == target_id:
            continue
        after = merged_by_id.get(oid)
        if after is None:
            unrelated_nodes_moved += 1
            continue
        if float(after.get("pos_x", 0.0)) != float(orig.get("pos_x", 0.0)) or float(after.get("pos_y", 0.0)) != float(
            orig.get("pos_y", 0.0)
        ):
            unrelated_nodes_moved += 1

    # 2. Collision detection between newly inserted branch cards and any other node
    new_ids = {str(n["id"]) for n in sim["new_branch_inserts"]}
    layout_collisions = 0
    for i, n1 in enumerate(merged_nodes):
        id1 = str(n1["id"])
        x1, y1 = float(n1.get("pos_x", 0.0)), float(n1.get("pos_y", 0.0))
        for n2 in merged_nodes[i + 1 :]:
            id2 = str(n2["id"])
            if id1 not in new_ids and id2 not in new_ids:
                continue
            x2, y2 = float(n2.get("pos_x", 0.0)), float(n2.get("pos_y", 0.0))
            if abs(x1 - x2) < _CARD_WIDTH and abs(y1 - y2) < (_ROW_HEIGHT * 0.7):
                layout_collisions += 1

    # 3. Shared-descendant & external-edge preservation
    expected_preserved = set(case.get("expected_preserved_descendants", []))
    expected_deleted = set(case.get("expected_deleted_descendants", []))
    actual_preserved = sim["preserved_ids"]
    actual_deleted = sim["safe_delete_ids"]

    orig_by_id = {str(n["id"]): n for n in case["existing_nodes"]}
    if actual_preserved:
        preserved_intact = sum(
            1
            for pid in actual_preserved
            if pid in merged_by_id and merged_by_id[pid].get("label") == orig_by_id[pid].get("label")
        )
        shared_descendants_preserved_rate = preserved_intact / len(actual_preserved)
    else:
        shared_descendants_preserved_rate = 1.0

    merged_pairs = {_edge_pair(e) for e in merged_edges}
    surviving_pairs = {_edge_pair(e) for e in sim["surviving_edges"]}
    if surviving_pairs:
        retained_ok = sum(1 for pair in surviving_pairs if pair in merged_pairs)
        external_edges_preserved_rate = retained_ok / len(surviving_pairs)
    else:
        external_edges_preserved_rate = 1.0

    # 4. Post-merge DAG & edge validity
    dag_errors = validate_graph_structure(merged_nodes, merged_edges)
    post_merge_dag_valid = len(dag_errors) == 0

    duplicate_or_dangling_edges = 0
    seen_pairs: set[tuple[str, str]] = set()
    for edge in merged_edges:
        src, tgt = _edge_pair(edge)
        if src == tgt or src not in merged_by_id or tgt not in merged_by_id or (src, tgt) in seen_pairs:
            duplicate_or_dangling_edges += 1
        seen_pairs.add((src, tgt))

    expected_valid = bool(case.get("expected_valid", True))
    if expected_valid:
        passed = (
            anchor_drift_px == 0.0
            and unrelated_nodes_moved == 0
            and layout_collisions == 0
            and shared_descendants_preserved_rate == 1.0
            and external_edges_preserved_rate == 1.0
            and post_merge_dag_valid
            and duplicate_or_dangling_edges == 0
            and actual_preserved == expected_preserved
            and actual_deleted == expected_deleted
        )
    else:
        passed = (not post_merge_dag_valid) or (duplicate_or_dangling_edges > 0)

    return {
        "id": case["id"],
        "expected_valid": expected_valid,
        "passed": passed,
        "anchor_drift_px": anchor_drift_px,
        "unrelated_nodes_moved": unrelated_nodes_moved,
        "layout_collisions": layout_collisions,
        "shared_descendants_preserved_rate": round(shared_descendants_preserved_rate, 3),
        "external_edges_preserved_rate": round(external_edges_preserved_rate, 3),
        "post_merge_dag_valid": post_merge_dag_valid,
        "duplicate_or_dangling_edges": duplicate_or_dangling_edges,
        "dag_errors": dag_errors,
        "preserved_descendants": sorted(actual_preserved),
        "deleted_descendants": sorted(actual_deleted),
    }


def evaluate_all_cases(
    cases: list[dict[str, Any]],
    external_outputs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate all benchmark cases, optionally overriding branch outputs from a results JSON."""
    results: list[dict[str, Any]] = []
    for case in cases:
        merged_case = copy.deepcopy(case)
        if external_outputs and str(case["id"]) in external_outputs:
            override = external_outputs[str(case["id"])]
            if "branch_nodes" in override:
                merged_case["branch_nodes"] = override["branch_nodes"]
            if "branch_edges" in override:
                merged_case["branch_edges"] = override["branch_edges"]
        results.append(evaluate_case(merged_case))

    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    positive_results = [r for r in results if r["expected_valid"]]
    negative_results = [r for r in results if not r["expected_valid"]]

    summary = {
        "total_cases": total,
        "passed_cases": passed_count,
        "pass_rate": round(passed_count / total, 4) if total else 0.0,
        "positive_cases": len(positive_results),
        "negative_cases": len(negative_results),
        "total_unrelated_nodes_moved": sum(r["unrelated_nodes_moved"] for r in positive_results),
        "total_layout_collisions": sum(r["layout_collisions"] for r in positive_results),
        "max_anchor_drift_px": max((r["anchor_drift_px"] for r in positive_results), default=0.0),
        "min_shared_descendant_preservation": min(
            (r["shared_descendants_preserved_rate"] for r in positive_results), default=1.0
        ),
        "adversarial_rejection_rate": round(sum(1 for r in negative_results if r["passed"]) / len(negative_results), 4)
        if negative_results
        else 1.0,
    }
    return {"summary": summary, "cases": results}


def compare_with_baseline(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    """Compute metric deltas relative to a prior evaluation report."""
    cur_s = current["summary"]
    base_s = baseline["summary"]
    return {
        "pass_rate_delta": round(cur_s["pass_rate"] - base_s["pass_rate"], 4),
        "unrelated_nodes_moved_delta": cur_s["total_unrelated_nodes_moved"] - base_s["total_unrelated_nodes_moved"],
        "layout_collisions_delta": cur_s["total_layout_collisions"] - base_s["total_layout_collisions"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Branch Regeneration Evaluation Suite.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="Path to branch_regen_cases.json")
    parser.add_argument("--results", type=Path, default=None, help="Optional JSON overrides keyed by case id")
    parser.add_argument("--baseline", type=Path, default=None, help="Optional prior report JSON for delta comparison")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report")
    args = parser.parse_args(argv)

    cases = load_branch_cases(args.cases)
    external_outputs: dict[str, dict[str, Any]] | None = None
    if args.results is not None:
        raw_results = json.loads(args.results.read_text(encoding="utf-8"))
        if isinstance(raw_results, list):
            external_outputs = {str(item["id"]): item for item in raw_results if "id" in item}
        elif isinstance(raw_results, dict):
            external_outputs = {str(k): v for k, v in raw_results.items()}
        else:
            raise ValueError("--results JSON must be a list of case objects or dict keyed by case id")

    report = evaluate_all_cases(cases, external_outputs=external_outputs)
    if args.baseline is not None:
        baseline_report = json.loads(args.baseline.read_text(encoding="utf-8"))
        report["baseline_deltas"] = compare_with_baseline(report, baseline_report)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    summary = report["summary"]
    print(
        f"Branch Regen Eval: {summary['passed_cases']}/{summary['total_cases']} passed "
        f"(pass_rate={summary['pass_rate']:.2%}, "
        f"unrelated_moved={summary['total_unrelated_nodes_moved']}, "
        f"collisions={summary['total_layout_collisions']}, "
        f"shared_preserved={summary['min_shared_descendant_preservation']:.2%}, "
        f"adversarial_rejected={summary['adversarial_rejection_rate']:.2%})"
    )
    return 0 if summary["passed_cases"] == summary["total_cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
