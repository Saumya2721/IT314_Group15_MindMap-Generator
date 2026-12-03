from __future__ import annotations

import uuid

import pytest
from contracts.models import NodeDraft
from validation.schema import (
    ValidationFailure,
    resolve_branch_to_records,
    resolve_to_records,
    validate_branch_draft,
    validate_draft,
)

from tests.conftest import VALID_DRAFT_PAYLOAD


def test_valid_draft_passes():
    draft = validate_draft(VALID_DRAFT_PAYLOAD)
    assert len(draft.nodes) == 3
    assert len(draft.edges) == 2


def test_duplicate_node_ids_rejected():
    payload = {
        "nodes": [
            {"id": "n1", "label": "A"},
            {"id": "n1", "label": "B (duplicate id)"},
        ],
        "edges": [],
    }
    with pytest.raises(ValidationFailure) as exc_info:
        validate_draft(payload)
    assert "Duplicate node id" in str(exc_info.value)


def test_multiple_roots_rejected():
    payload = {
        "nodes": [{"id": "n1", "label": "A"}, {"id": "n2", "label": "B"}],
        "edges": [],  # two nodes, no edges => two roots, violates DR-02
    }
    with pytest.raises(ValidationFailure) as exc_info:
        validate_draft(payload)
    assert "DR-02" in str(exc_info.value) or "root" in str(exc_info.value).lower()


def test_disconnected_cluster_rejected():
    payload = {
        "nodes": [{"id": "n1", "label": "Root"}, {"id": "n2", "label": "Child"}, {"id": "n3", "label": "Orphan"}],
        "edges": [{"source": "n1", "target": "n2", "label": None}],
        # n3 has no incoming edge either, so this is actually a 2-root case;
        # covered separately by test_multiple_roots_rejected. This case
        # specifically checks reachability once there IS a single root:
    }
    with pytest.raises(ValidationFailure):
        validate_draft(payload)


def test_self_loop_rejected():
    payload = {
        "nodes": [{"id": "n1", "label": "A"}, {"id": "n2", "label": "B"}],
        "edges": [{"source": "n1", "target": "n1", "label": None}],
    }
    with pytest.raises(ValidationFailure):
        validate_draft(payload)


def test_edge_referencing_unknown_node_rejected():
    payload = {
        "nodes": [{"id": "n1", "label": "A"}],
        "edges": [{"source": "n1", "target": "does-not-exist", "label": None}],
    }
    with pytest.raises(ValidationFailure):
        validate_draft(payload)


def test_invalid_hex_color_rejected():
    payload = {
        "nodes": [{"id": "n1", "label": "A", "background_color": "not-a-hex-color"}],
        "edges": [],
    }
    with pytest.raises(ValidationFailure):
        validate_draft(payload)


def test_resolve_to_records_produces_valid_uuids_and_preserves_edges():
    draft = validate_draft(VALID_DRAFT_PAYLOAD)
    nodes, edges = resolve_to_records(draft)

    assert len(nodes) == 3
    # NodeDraft has no map_id — the backend assigns it when inserting
    node_ids = {n.id for n in nodes}
    assert len(node_ids) == 3  # all unique real UUIDs

    assert len(edges) == 2
    for e in edges:
        assert e.source_node_id in node_ids
        assert e.target_node_id in node_ids
        assert e.source_node_id != e.target_node_id


def test_draft_with_sources_resolves_properly():
    payload = {
        "nodes": [
            {"id": "n1", "label": "Photosynthesis", "description": "Root", "sources": ["seed"]},
            {"id": "n2", "label": "Light Reactions", "description": "Step 1", "sources": ["ctx:1", "general"]},
        ],
        "edges": [{"source": "n1", "target": "n2", "label": "includes"}],
    }
    draft = validate_draft(payload)
    nodes, _ = resolve_to_records(draft)
    assert nodes[0].sources == ["seed"]
    assert nodes[1].sources == ["ctx:1", "general"]


def test_validate_branch_draft_rejects_altered_root_id():
    selected = NodeDraft(id=uuid.uuid4(), label="Root Node", description="Test")
    altered_root = str(uuid.uuid4())
    payload = {
        "nodes": [
            {"id": altered_root, "label": "Root Node"},
            {"id": "n2", "label": "Child"},
        ],
        "edges": [{"source": altered_root, "target": "n2"}],
    }
    with pytest.raises(ValidationFailure) as exc:
        validate_branch_draft(payload, selected_node=selected)
    assert "Branch root ID cannot be modified" in str(exc.value)


def test_validate_branch_draft_rejects_outside_ids():
    selected = NodeDraft(id=uuid.uuid4(), label="Root Node", description="Test")
    outside_id = str(uuid.uuid4())
    payload = {
        "nodes": [
            {"id": "n1", "label": "Root Node"},
            {"id": outside_id, "label": "Outside Node"},
        ],
        "edges": [{"source": "n1", "target": outside_id}],
    }
    with pytest.raises(ValidationFailure) as exc:
        validate_branch_draft(
            payload,
            selected_node=selected,
            allowed_node_ids={str(selected.id)},
        )
    assert "outside the allowed branch" in str(exc.value)


def test_validate_branch_draft_rejects_ancestor_labels_as_nodes():
    selected = NodeDraft(id=uuid.uuid4(), label="Root Node", description="Test")
    payload = {
        "nodes": [
            {"id": "n1", "label": "Root Node"},
            {"id": "n2", "label": "Read Only Ancestor"},
        ],
        "edges": [{"source": "n1", "target": "n2"}],
    }
    with pytest.raises(ValidationFailure) as exc:
        validate_branch_draft(
            payload,
            selected_node=selected,
            ancestor_labels=["Read Only Ancestor"],
        )
    assert "ancestors are read-only" in str(exc.value)


def test_downstream_cycle_rejected_and_dag_diamond_accepted():
    cyclic_payload = {
        "nodes": [
            {"id": "R", "label": "Root"},
            {"id": "A", "label": "Branch A"},
            {"id": "B", "label": "Branch B"},
        ],
        "edges": [
            {"source": "R", "target": "A"},
            {"source": "A", "target": "B"},
            {"source": "B", "target": "A"},
        ],
    }
    with pytest.raises(ValidationFailure) as exc_info:
        validate_draft(cyclic_payload)
    assert "cycle" in str(exc_info.value).lower()

    disconnected_cyclic = {
        "nodes": [
            {"id": "R", "label": "Root"},
            {"id": "A", "label": "Branch A"},
            {"id": "B", "label": "Cycle 1"},
            {"id": "C", "label": "Cycle 2"},
        ],
        "edges": [
            {"source": "R", "target": "A"},
            {"source": "B", "target": "C"},
            {"source": "C", "target": "B"},
        ],
    }
    with pytest.raises(ValidationFailure):
        validate_draft(disconnected_cyclic)

    diamond_payload = {
        "nodes": [
            {"id": "R", "label": "Root"},
            {"id": "A", "label": "Branch A"},
            {"id": "B", "label": "Branch B"},
            {"id": "S", "label": "Shared Node"},
            {"id": "T", "label": "Shared Tail"},
        ],
        "edges": [
            {"source": "R", "target": "A"},
            {"source": "R", "target": "B"},
            {"source": "A", "target": "S"},
            {"source": "B", "target": "S"},
            {"source": "S", "target": "T"},
        ],
    }
    draft = validate_draft(diamond_payload)
    assert len(draft.nodes) == 5
    assert len(draft.edges) == 5


def test_long_node_type_rejected_and_duplicate_edges_deduplicated():
    too_long_payload = {
        "nodes": [{"id": "root", "label": "Root", "node_type": "x" * 51}],
        "edges": [],
    }
    with pytest.raises(ValidationFailure):
        validate_draft(too_long_payload)

    dup_payload = {
        "nodes": [
            {"id": "root", "label": "Root", "node_type": "root"},
            {"id": "c1", "label": "Child", "node_type": "default"},
        ],
        "edges": [
            {"source": "root", "target": "c1", "label": "includes"},
            {"source": "root", "target": "c1", "label": " includes "},
            {"source": "root", "target": "c1", "label": None},
            {"source": "root", "target": "c1", "label": "   "},
            {"source": "root", "target": "c1", "label": "depends on"},
        ],
    }
    draft = validate_draft(dup_payload)
    _, full_edges = resolve_to_records(draft)
    assert sorted(e.label for e in full_edges) == ["depends on", "includes", "relates to"]

    selected = NodeDraft(id=uuid.uuid4(), label="Root", node_type="root")
    branch_draft = validate_branch_draft(dup_payload, selected_node=selected)
    _, branch_edges = resolve_branch_to_records(branch_draft, selected_node=selected)
    assert sorted(e.label for e in branch_edges) == ["depends on", "includes", "relates to"]
