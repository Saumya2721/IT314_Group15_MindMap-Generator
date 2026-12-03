"""Exercise malformed graph input and shared descendant preservation."""

from uuid import uuid4

from maps.graph_validator import (
    GraphValidationError,
    check_edge_creates_cycle,
    get_node_descendant_ids,
    get_removable_subtree_ids,
    is_root_node,
    validate_graph_structure,
)


def test_collection_reports_invalid_node_and_edge_fields_together():
    root, child = uuid4(), uuid4()
    nodes = [
        {"id": "bad", "label": "Bad"},
        {"id": root, "label": "R" * 256, "text_color": "black", "width": {}, "height": 0},
        {"id": child, "label": "Child", "height": "not a number"},
        {"id": str(root), "label": "Duplicate"},
    ]
    edges = [
        {"source": "bad", "target": child},
        {"source": root, "target": "bad"},
        {"source": root, "target": child, "label": "contains"},
        {"source": str(root), "target": str(child), "label": "contains"},
    ]
    errors = validate_graph_structure(nodes, edges)
    hints = [
        "invalid UUID",
        "maximum length",
        "invalid text_color",
        "width must be a valid number",
        "height must be greater",
        "height must be a valid number",
        "Duplicate node id",
        "invalid source node id",
        "invalid target node id",
        "Duplicate edge",
    ]
    assert len(errors) == len(hints)
    assert all(any(hint in error for error in errors) for hint in hints)
    combined = GraphValidationError(errors)
    assert combined.errors is errors
    assert str(combined) == "; ".join(errors)
    assert validate_graph_structure([], edges) == ["Cannot have edges in an empty mind map with 0 nodes"]


def test_disconnected_cycle_is_reported_before_reachability_check():
    root, a, b = uuid4(), uuid4(), uuid4()
    nodes = [{"id": id_value, "label": label} for id_value, label in [(root, "Root"), (a, "A"), (b, "B")]]
    errors = validate_graph_structure(nodes, [{"source": a, "target": b}, {"source": b, "target": a}])
    assert len(errors) == 1
    assert "Cycle detected" in errors[0]


def test_explicit_and_structural_roots_with_invalid_nodes_and_legacy_edges():
    root, a = uuid4(), uuid4()
    nodes = [{"id": root}, {"id": a}]
    edges = [{"source": str(root), "target": str(a)}]
    assert is_root_node({"id": a, "node_type": " ROOT "}, nodes, edges)
    assert is_root_node(nodes[0], nodes, edges)
    assert not is_root_node(nodes[1], nodes, edges)
    assert not is_root_node(None, nodes, edges)
    assert not is_root_node({"id": "invalid"}, nodes, edges)
    assert not is_root_node(nodes[0], nodes, [])


def test_shared_descendant_traversal_handles_duplicate_paths_and_ignores_invalid_endpoints():
    root, a, b, shared, leaf, outside, independent = (uuid4() for _ in range(7))
    edges = [
        {"source": root, "target": a},
        {"source": root, "target": b},
        {"source": a, "target": shared},
        {"source": b, "target": shared},
        {"source": shared, "target": leaf},
        {"source": outside, "target": a},
        {"source": outside, "target": b},
        {"source": "bad", "target": leaf},
    ]
    assert get_node_descendant_ids(edges, root) == {a, b, shared, leaf}
    assert not check_edge_creates_cycle(edges, independent, root)
    assert check_edge_creates_cycle(edges, leaf, root)
    deleted, preserved = get_removable_subtree_ids(edges, root, include_target=True)
    assert deleted == {root}
    assert preserved == {a, b, shared, leaf}
