"""Shared locked transaction helpers for safe branch regeneration submission."""

from __future__ import annotations

import sys
from collections import deque
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from maps.graph_validator import get_removable_subtree_ids

from db.connection import transaction
from db.models import JobType
from db.repository import (
    ActiveJobAlreadyExists,
    create_generation_job,
    create_map_snapshot,
    get_node_by_id,
    get_or_create_chat_thread,
    has_active_job,
    has_active_node_job,
    insert_chat_message,
    list_map_edges,
    list_map_nodes,
    list_node_comments,
    lock_map_for_mutation,
)


async def prepare_locked_branch_regeneration(
    pool: Any,
    *,
    map_id: UUID,
    node_id: UUID,
    user_id: UUID,
    job_id: UUID,
    callback_token_hash: str,
    instruction_override: str | None = None,
    comment_id: UUID | None = None,
    use_comment_fallback: bool = True,
    ops: Any = None,
) -> dict[str, Any]:
    """Acquire the map lock, verify state, capture branch context, and persist the job + snapshot atomically.

    All reads of target_node, active job state, nodes, edges, and map version execute inside
    the same locked transaction so concurrent map edits cannot be lost across the read-lock gap.
    """
    m = ops or sys.modules[__name__]
    tx_fn = getattr(m, "transaction", transaction)
    lock_fn = getattr(m, "lock_map_for_mutation", lock_map_for_mutation)
    get_node_fn = getattr(m, "get_node_by_id", get_node_by_id)
    has_node_job_fn = getattr(m, "has_active_node_job", has_active_node_job)
    has_job_fn = getattr(m, "has_active_job", has_active_job)
    list_edges_fn = getattr(m, "list_map_edges", list_map_edges)
    list_nodes_fn = getattr(m, "list_map_nodes", list_map_nodes)
    list_comments_fn = getattr(m, "list_node_comments", list_node_comments)
    get_thread_fn = getattr(m, "get_or_create_chat_thread", get_or_create_chat_thread)
    insert_msg_fn = getattr(m, "insert_chat_message", insert_chat_message)
    create_job_fn = getattr(m, "create_generation_job", create_generation_job)
    create_snap_fn = getattr(m, "create_map_snapshot", create_map_snapshot)

    try:
        async with tx_fn(pool) as conn:
            expected_map_version = await lock_fn(conn, map_id)

            target_node = await get_node_fn(conn, map_id, node_id)
            if not target_node:
                raise HTTPException(404, "Node not found on this map")

            if await has_node_job_fn(conn, map_id, node_id):
                raise HTTPException(409, "Regeneration already in progress for this node.")
            if await has_job_fn(conn, map_id):
                raise HTTPException(409, "Generation already in progress for this map.")

            instruction = (instruction_override or "").strip()
            if not instruction:
                if comment_id is not None:
                    comment_row = await conn.fetchrow(
                        "SELECT id, node_id, content FROM public.node_comments WHERE id = $1 AND map_id = $2",
                        comment_id,
                        map_id,
                    )
                    if not comment_row or comment_row.get("node_id") != node_id:
                        raise HTTPException(404, "Comment not found on this node")
                    instruction = str(comment_row["content"] or "").strip()
                elif use_comment_fallback:
                    comments = await list_comments_fn(conn, map_id, node_id)
                    if comments and str(comments[-1].get("content") or "").strip():
                        instruction = str(comments[-1]["content"]).strip()
                    else:
                        instruction = f"Refine and expand the mind map branch for node '{target_node['label']}'"
                else:
                    instruction = f"Refine and expand the mind map branch for node '{target_node['label']}'"

            edges_rows = await list_edges_fn(conn, map_id)
            edges_data = [dict(e) for e in edges_rows]
            nodes_rows = await list_nodes_fn(conn, map_id)
            nodes_map = {str(n["id"]): dict(n) for n in nodes_rows}

            removable_ids, preserved_ids = get_removable_subtree_ids(
                edges_data,
                node_id,
                include_target=False,
            )
            branch_node_ids = {str(node_id)} | {str(d) for d in removable_ids}
            preserved_id_strs = {str(p) for p in preserved_ids}

            branch_nodes = [nodes_map[nid] for nid in branch_node_ids if nid in nodes_map]
            preserved_nodes = [nodes_map[pid] for pid in preserved_id_strs if pid in nodes_map]
            branch_edges = [
                e
                for e in edges_data
                if str(e.get("source_node_id") or e.get("source")) in branch_node_ids
                and str(e.get("target_node_id") or e.get("target")) in branch_node_ids
            ]

            # Multi-parent ancestor labels reverse BFS
            ancestor_labels: list[str] = []
            ancestor_queue = deque([str(node_id)])
            visited_ancestors = {str(node_id)}
            while ancestor_queue:
                curr = ancestor_queue.popleft()
                for e in edges_data:
                    tgt = str(e.get("target_node_id") or e.get("target"))
                    src = str(e.get("source_node_id") or e.get("source"))
                    if tgt == curr and src and src not in visited_ancestors:
                        visited_ancestors.add(src)
                        ancestor_queue.append(src)
                        if src in nodes_map and nodes_map[src].get("label"):
                            ancestor_labels.append(nodes_map[src]["label"])
            ancestor_labels.reverse()

            incoming_parent_edges = [
                {
                    "source_node_id": str(e.get("source_node_id") or e.get("source")),
                    "target_node_id": str(e.get("target_node_id") or e.get("target")),
                    "label": e.get("label"),
                }
                for e in edges_data
                if str(e.get("target_node_id") or e.get("target")) == str(node_id)
            ]

            branch_context = {
                "target_node_id": str(node_id),
                "target_node_label": target_node["label"],
                "target_node_description": target_node.get("description"),
                "descendant_ids": [str(d) for d in removable_ids],
                "preserved_descendant_ids": [str(p) for p in preserved_ids],
                "preserved_nodes": preserved_nodes,
                "nodes": branch_nodes,
                "branch_nodes": branch_nodes,
                "edges": branch_edges,
                "branch_edges": branch_edges,
                "ancestor_labels": ancestor_labels,
                "parent_edges": incoming_parent_edges,
                "parent_edge": incoming_parent_edges[0] if incoming_parent_edges else None,
            }

            summary_msg = f"Regenerate branch for node '{target_node['label']}': '{instruction}'"
            thread_id = await get_thread_fn(conn, map_id, user_id)
            msg_id = await insert_msg_fn(conn, thread_id, "user", summary_msg)
            await create_job_fn(
                conn,
                map_id=map_id,
                job_type=JobType.REGENERATE_NODE,
                job_id=job_id,
                target_node_id=node_id,
                triggered_by_message_id=msg_id,
                callback_token_hash=callback_token_hash,
            )
            await conn.execute(
                "UPDATE public.generation_jobs SET base_map_version = $2 WHERE id = $1",
                job_id,
                expected_map_version,
            )
            snapshot_id = await create_snap_fn(
                conn,
                map_id=map_id,
                target_node_id=node_id,
                trigger_job_id=job_id,
                reason=f"Pre-regeneration snapshot for node '{target_node['label']}' ({node_id})",
            )
    except ValueError as err:
        raise HTTPException(404, str(err)) from err
    except ActiveJobAlreadyExists as err:
        raise HTTPException(409, "Regeneration already in progress for this map.") from err

    raw_node_version = target_node.get("version")
    expected_node_version = int(raw_node_version) if raw_node_version is not None else 1

    return {
        "target_node": dict(target_node),
        "instruction": instruction,
        "ancestor_labels": ancestor_labels,
        "branch_context": branch_context,
        "expected_map_version": expected_map_version,
        "expected_node_version": expected_node_version,
        "snapshot_id": snapshot_id,
    }
