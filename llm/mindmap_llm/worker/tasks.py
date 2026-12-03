"""
The ARQ task function. This is the new entry point — it replaces
api/service.py::GenerationService entirely (that file has been moved to
deprecated/). One task handles both 'generate' and 'regenerate_full'
(job_type on the request decides which path runs); 'regenerate_node' is
not implemented (US-06, not yet built — see llm.md section 15, which
will need updating to reflect this restructure).

Callback discipline: progress() is best-effort (a missed tick doesn't
fail the job — see callback/client.py). complete()/fail() are called
EXACTLY ONCE, from the single try/except block below, so there is no
path where the task finishes without telling the backend something.
That one change is what eliminates the old K1 (stuck 'pending' jobs):
if anything raises, we still land in the `except` branch and still call
callback.fail() before the task returns.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
import traceback
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

_pkg_root = Path(__file__).resolve().parent.parent
if str(_pkg_root) not in sys.path:
    sys.path.insert(0, str(_pkg_root))

from callback.client import CallbackAlreadySent, JobCallbackClient, JobTerminatedError
from chat.agent import run_chat_turn
from contracts.models import (
    ChatIntent,
    ChatTurnRequest,
    GenerationError,
    GenerationRequest,
    GenerationResult,
    JobType,
    NodeDraft,
    RejectedFile,
    ToolCallLogEntry,
)
from memory.integration import fire_and_forget_memory_extraction, retrieve_and_inject_memories
from orchestration.deps import GenerationDeps
from orchestration.graph import run_generation, run_regenerate_node
from orchestration.nodes import NoPriorSeedError, reconstruct_seed_from_namespace
from seed.normalizer import NoUsableSeedContent, SeedSubmission, normalize_seed
from tracing import annotate_current_span, trace_span
from worker.files import fetch_all

logger = logging.getLogger(__name__)


async def _await_memory_extraction(mem_task: Any, *, timeout_s: float = 12.0) -> int | None:
    """Await memory extraction task with a bounded timeout without ever failing the main job."""
    if not inspect.isawaitable(mem_task):
        return None
    try:
        return await asyncio.wait_for(asyncio.shield(mem_task), timeout=timeout_s)
    except TimeoutError:
        logger.warning("Memory extraction did not finish within %.1fs; continuing in background", timeout_s)
        return None
    except Exception as exc:
        logger.warning("Memory extraction await raised: %s", exc)
        return None


@trace_span("generate_mindmap", run_type="chain")
async def generate_mindmap(ctx: dict, request_payload: dict) -> dict:
    """ARQ entry point. `ctx` carries the shared clients built once per
    worker process in worker/settings.py::on_startup. `request_payload`
    is GenerationRequest.model_dump() — ARQ serializes task args with
    its own (de)serializer, so this function takes/returns plain dicts
    rather than Pydantic models directly."""
    request = GenerationRequest.model_validate(request_payload)
    namespace = str(request.map_id)

    if request.job_type == JobType.REGENERATE_FULL:
        annotate_current_span(
            name="regenerate_mindmap",
            tags=["regenerate_full"],
            metadata={"job_type": "regenerate_full", "map_id": str(request.map_id)},
        )
    else:
        annotate_current_span(
            tags=["generate"],
            metadata={"job_type": "generate", "map_id": str(request.map_id)},
        )

    callback = ctx.get("callback") or JobCallbackClient(
        job_id=request.job_id,
        base_url=request.callback_base_url,
        token=request.callback_token,
        redis=ctx.get("redis"),
    )
    dynamic_cfg = ctx.get("dynamic_config")
    active_llm = dynamic_cfg.get_llm_provider() if dynamic_cfg else ctx["llm"]
    prompt_mgr = dynamic_cfg.prompt_manager if dynamic_cfg else ctx.get("prompt_manager")

    deps = GenerationDeps(
        llm=active_llm,
        decision_model=ctx["decision_model"],
        embedding_provider=ctx["embedding_provider"],
        vector_store=ctx["vector_store"],
        tools=ctx["tools"],
        settings=ctx["settings"],
        callback=callback,
        redis_client=ctx.get("redis"),
        prompt_manager=prompt_mgr,
        dynamic_config=dynamic_cfg,
        pipeline_flags=dynamic_cfg.get_config().flags if dynamic_cfg else None,
    )

    # S3-L3: Retrieve user memories before generation and inject into initial state.
    # Gracefully skips if user_id/callback_base_url absent or backend unreachable.
    status_info: dict = {}
    if isinstance(callback, JobCallbackClient):
        status_info = await callback.check_status()
        if status_info.get("already_terminal"):
            logger.info(
                "job %s: already finalized (%s) before worker start; aborting.",
                request.job_id,
                status_info.get("status"),
            )
            await callback.aclose()
            return {
                "job_id": str(request.job_id),
                "map_id": str(request.map_id),
                "status": str(status_info.get("status") or "cancelled"),
            }
        if request.user_id is None:
            request.user_id = status_info.get("owner_id")
    gen_query = request.topic or request.ideas or "mind map generation"
    _mem_system_prompt, retrieved_memories = await retrieve_and_inject_memories(
        system_prompt="",  # We pass memories via state's long_term_memories list instead
        query=gen_query,
        user_id=request.user_id,
        map_id=request.map_id,
        callback_base_url=request.callback_base_url,
        callback_token=request.callback_token,
        job_id=request.job_id,
        llm_provider=deps.settings.llm.provider,
        llm_model=deps.settings.llm.model,
    )
    # Format memories as strings for injection via state.long_term_memories
    long_term_memories = [f"[{m.memory_type}] {m.content}" for m in retrieved_memories if m.is_active]

    try:
        result = await _run(request, namespace, deps, long_term_memories=long_term_memories)
    except JobTerminatedError:
        logger.info("job %s: terminated on backend mid-flight (cancelled); stopping worker task.", request.job_id)
        return GenerationResult(
            job_id=request.job_id,
            map_id=request.map_id,
            status="failed",
            error=GenerationError(
                stage="cancelled",
                error_type="JobTerminatedError",
                message="Job cancelled on backend.",
                retryable=False,
            ),
        ).model_dump(mode="json")
    except (NoUsableSeedContent, NoPriorSeedError) as exc:  # "Nothing to generate from" — a clean reject, not a crash.
        # NoUsableSeedContent: every uploaded file + text was unusable (generate).
        # NoPriorSeedError: no prior seed to regenerate from (reconstruct_seed_from_namespace).
        result = GenerationResult(
            job_id=request.job_id,
            map_id=request.map_id,
            status="rejected",
            error=GenerationError(
                stage="intake",
                error_type=type(exc).__name__,
                message=str(exc),
                retryable=False,
            ),
        )
        await _send_terminal(callback, result)
    except Exception as exc:  # noqa: BLE001 - this is THE catch-all; see module docstring
        logger.exception("job %s: unhandled exception during generation", request.job_id)
        result = GenerationResult(
            job_id=request.job_id,
            map_id=request.map_id,
            status="failed",
            error=GenerationError(
                stage="unknown",
                error_type=type(exc).__name__,
                message=f"{exc}\n\n{traceback.format_exc(limit=5)}",
                retryable=True,
            ),
        )
        await _send_terminal(callback, result)
    else:
        # S3-L3: Extract and persist durable user memories before marking the job complete
        # so navigating to /memory right after completion shows newly saved items.
        if result.status == "completed" and request.user_id:
            user_inputs = [s for s in [request.topic, request.ideas, request.regeneration_instruction] if s]
            mem_task = fire_and_forget_memory_extraction(
                llm=deps.llm,
                callback_base_url=request.callback_base_url,
                callback_token=request.callback_token,
                job_id=request.job_id,
                user_id=request.user_id,
                map_id=request.map_id,
                user_inputs=user_inputs,
                interaction_summary=f"Generated mind map on: {gen_query}",
                existing_memories=retrieved_memories,
            )
            await _await_memory_extraction(mem_task)
        await _send_terminal(callback, result)
    finally:
        await callback.aclose()

    return result.model_dump(mode="json")


@trace_span("regenerate_node", run_type="chain")
async def _run_regenerate_node(
    request: GenerationRequest,
    namespace: str,
    deps: GenerationDeps,
) -> GenerationResult:
    """Core logic for node-level regeneration (S2-L7, S2-L10)."""
    selected_node = request.selected_node
    branch_nodes = request.effective_branch_nodes
    branch_edges = request.effective_branch_edges
    comment = request.effective_comment

    if not selected_node:
        target_id = request.target_node_id
        if target_id and branch_nodes:
            for n in branch_nodes:
                if n.id == target_id:
                    selected_node = n
                    break
        if not selected_node and target_id and isinstance(request.branch_context, dict):
            label = request.branch_context.get("target_node_label") or "Target Node"
            desc = request.branch_context.get("target_node_description")
            selected_node = NodeDraft(
                id=target_id,
                label=label,
                description=desc,
                node_type="default",
            )

    if not selected_node:
        raise ValueError("regenerate_node request must include selected_node")

    ancestor_labels = request.effective_ancestor_labels
    breadcrumb = " > ".join([*ancestor_labels, selected_node.label])
    preserved_ids: set[str] = set()
    if isinstance(request.branch_context, dict):
        preserved_ids = {str(p) for p in (request.branch_context.get("preserved_descendant_ids") or [])}
    elif request.branch_context is not None and hasattr(request.branch_context, "preserved_descendant_ids"):
        preserved_ids = {str(p) for p in (request.branch_context.preserved_descendant_ids or [])}
    allowed_ids = {str(selected_node.id), *(str(n.id) for n in branch_nodes), *preserved_ids}

    parent_edges: list[Any] = []
    if isinstance(request.branch_context, dict):
        parent_edges = request.branch_context.get("parent_edges") or []
        if not parent_edges and request.branch_context.get("parent_edge"):
            parent_edges = [request.branch_context["parent_edge"]]
    elif (
        request.branch_context is not None
        and hasattr(request.branch_context, "parent_edges")
        and request.branch_context.parent_edges
    ):
        parent_edges = list(request.branch_context.parent_edges)

    final_state = await run_regenerate_node(
        deps,
        initial_state={
            "job_id": request.job_id,
            "map_id": request.map_id,
            "user_id": request.user_id,
            "namespace": namespace,
            "selected_node": selected_node,
            "target_node_id": request.target_node_id or selected_node.id,
            "comment": comment,
            "ancestor_labels": ancestor_labels,
            "parent_edges": parent_edges,
            "branch_nodes": branch_nodes,
            "branch_edges": branch_edges,
            "allowed_node_ids": allowed_ids,
            "breadcrumb_path": breadcrumb,
            "is_regeneration": True,
        },
        max_retries=deps.settings.generation.max_generation_retries,
    )

    if final_state.get("status") == "completed":
        return GenerationResult(
            job_id=request.job_id,
            map_id=request.map_id,
            status="completed",
            resolved_detail_level=final_state.get("resolved_detail_level"),
            nodes=final_state.get("nodes", []),
            edges=final_state.get("edges", []),
            seed_assets=[],
            rejected_files=[],
            tool_call_log=[ToolCallLogEntry(**e) for e in final_state.get("tool_call_log", [])],
            expected_map_version=request.expected_map_version,
            expected_node_version=request.expected_node_version,
        )

    return GenerationResult(
        job_id=request.job_id,
        map_id=request.map_id,
        status="failed",
        seed_assets=[],
        rejected_files=[],
        error=GenerationError(
            stage=final_state.get("failed_stage") or "validate",
            error_type="ValidationFailure",
            message=final_state.get("error_message") or "Node regeneration failed for an unknown reason.",
            retryable=True,
        ),
    )


@trace_span("regenerate_node_task", run_type="chain")
async def regenerate_node_task(ctx: dict, request_payload: dict) -> dict:
    """ARQ entry point for node-level regeneration (S2-L7, S2-L10, US-06)."""
    request = GenerationRequest.model_validate(request_payload)
    request.job_type = JobType.REGENERATE_NODE
    namespace = str(request.map_id)

    annotate_current_span(
        tags=["regenerate_node"],
        metadata={"job_type": "regenerate_node", "map_id": str(request.map_id)},
    )

    callback = ctx.get("callback") or JobCallbackClient(
        job_id=request.job_id,
        base_url=request.callback_base_url,
        token=request.callback_token,
        redis=ctx.get("redis"),
    )
    dynamic_cfg = ctx.get("dynamic_config")
    active_llm = dynamic_cfg.get_llm_provider() if dynamic_cfg else ctx["llm"]
    prompt_mgr = dynamic_cfg.prompt_manager if dynamic_cfg else ctx.get("prompt_manager")

    deps = GenerationDeps(
        llm=active_llm,
        decision_model=ctx["decision_model"],
        embedding_provider=ctx["embedding_provider"],
        vector_store=ctx["vector_store"],
        tools=ctx["tools"],
        settings=ctx["settings"],
        callback=callback,
        redis_client=ctx.get("redis"),
        prompt_manager=prompt_mgr,
        dynamic_config=dynamic_cfg,
    )

    try:
        result = await _run_regenerate_node(request, namespace, deps)
    except Exception as exc:  # noqa: BLE001 - catch-all for terminal failure reporting
        logger.exception("job %s: unhandled exception during node regeneration", request.job_id)
        result = GenerationResult(
            job_id=request.job_id,
            map_id=request.map_id,
            status="failed",
            error=GenerationError(
                stage="unknown",
                error_type=type(exc).__name__,
                message=f"{exc}\n\n{traceback.format_exc(limit=5)}",
                retryable=True,
            ),
        )
        await _send_terminal(callback, result)
    else:
        await _send_terminal(callback, result)
    finally:
        await callback.aclose()

    return result.model_dump(mode="json")


@trace_span("chat_turn_task", run_type="chain")
async def chat_turn_task(ctx: dict, request_payload: dict) -> dict:
    """ARQ entry point for chat turns (S2-L8, S2-L9, S2-L10, US-14, US-15)."""
    request = ChatTurnRequest.model_validate(request_payload)
    job_id = request.job_id or uuid4()
    request.job_id = job_id

    annotate_current_span(
        tags=["chat_turn"],
        metadata={"job_type": "chat_turn", "map_id": str(request.map_id)},
    )

    callback = ctx.get("callback") or JobCallbackClient(
        job_id=job_id,
        base_url=request.callback_base_url,
        token=request.callback_token,
        redis=ctx.get("redis"),
    )
    dynamic_cfg = ctx.get("dynamic_config")
    active_llm = dynamic_cfg.get_llm_provider() if dynamic_cfg else ctx["llm"]
    prompt_mgr = dynamic_cfg.prompt_manager if dynamic_cfg else ctx.get("prompt_manager")

    deps = GenerationDeps(
        llm=active_llm,
        decision_model=ctx["decision_model"],
        embedding_provider=ctx["embedding_provider"],
        vector_store=ctx["vector_store"],
        tools=ctx["tools"],
        settings=ctx["settings"],
        callback=callback,
        redis_client=ctx.get("redis"),
        prompt_manager=prompt_mgr,
        dynamic_config=dynamic_cfg,
    )

    try:
        # S3-L3: Retrieve user memories from backend and inject into request's memory context.
        # Uses request.memory_context["user_id"] if present (passed by backend via ChatTurnRequest).
        chat_user_id = (request.memory_context or {}).get("user_id")
        if chat_user_id is None and isinstance(callback, JobCallbackClient):
            chat_user_id = (await callback.check_status()).get("owner_id")
            if chat_user_id:
                request.memory_context = {**(request.memory_context or {}), "user_id": chat_user_id}
        _mem_sys, chat_retrieved_memories = await retrieve_and_inject_memories(
            system_prompt="",
            query=request.message,
            user_id=chat_user_id,
            map_id=request.map_id,
            callback_base_url=request.callback_base_url,
            callback_token=request.callback_token,
            job_id=request.job_id,
            llm_provider=deps.settings.llm.provider,
            llm_model=deps.settings.llm.model,
        )
        # Inject formatted memories into request.memory_context so handlers can read them
        if chat_retrieved_memories:
            existing_ctx = dict(request.memory_context or {})
            existing_ctx["long_term_memories"] = [
                f"[{m.memory_type}] {m.content}" for m in chat_retrieved_memories if m.is_active
            ]
            request.memory_context = existing_ctx

        response = await run_chat_turn(deps, request)

        if response.answer:
            assistant_message = response.answer
        elif response.action_proposal:
            assistant_message = response.action_proposal.explanation or "Proposed an action on the map."
        elif response.needs_clarification:
            assistant_message = response.clarification_question or "Could you clarify your request?"
        elif response.intent == ChatIntent.QUESTION:
            assistant_message = "I reviewed the mind map regarding your question, but could not produce a response. Please try asking again."
        elif response.intent in (ChatIntent.REGEN_NODE, ChatIntent.REGEN_WHOLE, ChatIntent.EDIT_PROPOSAL):
            assistant_message = "I could not determine the specific changes to apply. Please specify which branch or node you would like to modify."
        else:
            assistant_message = (
                "I received your message but could not generate a response. Please try asking again or rephrasing."
            )

        action_proposal_dict = response.action_proposal.model_dump(mode="json") if response.action_proposal else None

        # U2/R4: Check if conversation warrants updating the rolling summary.
        # Include both current turn's user message and the generated assistant response
        # so that advancing the summary cursor to the assistant message never drops exchanges.
        effective_summary = request.summary
        try:
            from chat.memory import summarize_conversation
            from contracts.models import ChatMessage

            history_msgs = [
                m if isinstance(m, ChatMessage) else ChatMessage.model_validate(m) for m in (request.history or [])
            ]
            all_turn_msgs = list(history_msgs) + [
                ChatMessage(role="user", content=request.message),
                ChatMessage(role="assistant", content=assistant_message),
            ]
            if len(all_turn_msgs) >= 6:
                new_summary = await summarize_conversation(
                    llm=deps.llm,
                    messages=all_turn_msgs,
                    previous_summary=request.summary,
                )
                if new_summary and new_summary.strip() and new_summary.strip() != (request.summary or "").strip():
                    effective_summary = new_summary.strip()
        except Exception as summ_err:
            logger.warning("Conversation summarization during chat turn failed: %s", summ_err)

        # S3-L3: Extract and persist user memories before completing chat turn so /memory
        # immediately reflects explicit preferences/facts after the reply arrives.
        if chat_user_id:
            mem_task = fire_and_forget_memory_extraction(
                llm=deps.llm,
                callback_base_url=request.callback_base_url,
                callback_token=request.callback_token,
                job_id=request.job_id,
                user_id=chat_user_id,
                map_id=request.map_id,
                user_inputs=[request.message],
                interaction_summary=assistant_message[:300] if assistant_message else "",
                existing_memories=chat_retrieved_memories,
            )
            await _await_memory_extraction(mem_task)

        await callback.complete_chat(
            map_id=request.map_id,
            assistant_message=assistant_message,
            summary=effective_summary,
            action_proposal=action_proposal_dict,
            cited_node_ids=response.cited_node_ids,
            source_refs=response.source_refs,
        )
        return response.model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001 - catch-all for terminal failure reporting
        logger.exception("job %s: unhandled exception during chat turn", job_id)
        error_msg = f"{type(exc).__name__}: {exc}"
        try:
            await callback.fail_chat(
                map_id=request.map_id,
                error=error_msg,
            )
        except Exception as cb_exc:
            logger.error("job %s: fail_chat callback also failed: %s", job_id, cb_exc)
        return {
            "intent": "question",
            "needs_clarification": True,
            "clarification_question": "An error occurred while processing your request. Please try again.",
            "error": error_msg,
        }
    finally:
        await callback.aclose()


@trace_span("regenerate_full", run_type="chain")
async def _run_regenerate_full_prep(deps: GenerationDeps, namespace: str) -> str:
    return await reconstruct_seed_from_namespace(deps, namespace=namespace)


async def _run(
    request: GenerationRequest,
    namespace: str,
    deps: GenerationDeps,
    long_term_memories: list[str] | None = None,
) -> GenerationResult:
    seed_assets = []
    rejected_files: list[RejectedFile] = []

    if request.job_type == JobType.GENERATE:
        fetched_files, fetch_failures = await fetch_all(request.files)
        rejected_files += [RejectedFile(file_name=n, reason=r) for n, r in fetch_failures]

        normalized = await normalize_seed(
            submission=SeedSubmission(
                topic=request.topic, ideas=request.ideas, files=fetched_files, seed_url=request.seed_url
            ),
            decision_model=deps.decision_model,
            image_extractor=deps.pipeline_flags.image_extractor if deps.pipeline_flags else None,
        )
        seed_assets = normalized.seed_assets
        rejected_files += [RejectedFile(file_name=n, reason=r) for n, r in normalized.rejected_files]
        seed_text = normalized.combined_text
        is_regeneration = False

    elif request.job_type == JobType.REGENERATE_FULL:
        seed_text = await _run_regenerate_full_prep(deps, namespace=namespace)
        is_regeneration = True

    elif request.job_type == JobType.REGENERATE_NODE:
        return await _run_regenerate_node(request, namespace, deps)

    else:
        raise NotImplementedError(f"{request.job_type} is not implemented yet (see llm.md section 15)")

    final_state = await run_generation(
        deps,
        initial_state={
            "job_id": request.job_id,
            "map_id": request.map_id,
            "user_id": request.user_id,
            "namespace": namespace,
            "seed_text": seed_text,
            "detail_level": request.detail_level,
            "regeneration_instruction": request.regeneration_instruction,
            "is_regeneration": is_regeneration,
            "purpose": request.purpose,
            "seed_has_files": bool(request.files or request.seed_has_files),
            "long_term_memories": long_term_memories or [],
        },
        max_retries=deps.settings.generation.max_generation_retries,
    )

    if final_state.get("status") == "completed":
        return GenerationResult(
            job_id=request.job_id,
            map_id=request.map_id,
            status="completed",
            resolved_detail_level=final_state.get("resolved_detail_level"),
            nodes=final_state.get("nodes", []),
            edges=final_state.get("edges", []),
            seed_assets=seed_assets,
            rejected_files=rejected_files,
            tool_call_log=[ToolCallLogEntry(**e) for e in final_state.get("tool_call_log", [])],
            quality_warnings=final_state.get("quality_warnings", []),
            research_warnings=final_state.get("research_warnings", []),
            expected_map_version=request.expected_map_version,
            expected_node_version=request.expected_node_version,
        )

    return GenerationResult(
        job_id=request.job_id,
        map_id=request.map_id,
        status="failed",
        seed_assets=seed_assets,
        rejected_files=rejected_files,
        error=GenerationError(
            stage=final_state.get("failed_stage") or "validate",
            error_type="ValidationFailure",
            message=final_state.get("error_message") or "Generation failed for an unknown reason.",
            retryable=True,
        ),
    )


async def _send_terminal(callback: JobCallbackClient, result: GenerationResult) -> None:
    try:
        if result.status == "completed":
            await callback.progress(100)
            await callback.complete(result)
        else:
            await callback.fail(result)
    except CallbackAlreadySent:
        # Defensive only — _run() returns exactly one terminal result and
        # generate_mindmap() calls _send_terminal exactly once per branch,
        # so this should be unreachable in practice.
        logger.error("job %s: attempted a second terminal callback", result.job_id)
    except Exception as exc:
        logger.error("job %s: failed to deliver terminal callback: %s", result.job_id, exc)
        if result.status == "completed":
            try:
                fail_result = GenerationResult(
                    job_id=result.job_id,
                    map_id=result.map_id,
                    status="failed",
                    error=GenerationError(
                        stage="callback",
                        error_type="CallbackDeliveryError",
                        message=f"Generation finished but delivery failed: {exc}",
                        retryable=True,
                    ),
                )
                await callback.fail(fail_result)
            except Exception as inner_exc:
                logger.critical(
                    "job %s: both complete and fail callbacks failed to reach backend: %s", result.job_id, inner_exc
                )


async def delete_account_map_vectors(ctx: dict, map_ids: list[str]) -> None:
    """Remove immutable namespaces recorded by an account deletion operation."""
    for map_id in map_ids:
        await ctx["vector_store"].delete_namespace(str(UUID(map_id)))


def __getattr__(name: str) -> Any:
    if name == "WorkerSettings":
        from worker.settings import WorkerSettings

        return WorkerSettings
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
