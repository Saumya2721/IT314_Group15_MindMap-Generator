# Sprint 2 — Sequence Diagrams

**Historical Baseline:** Repository state at end of Sprint 2 (`51434ce`, 2026-11-18).  
**Related Docs:** [Sprint 2 Overview](./Sprint-2-Overview.md) · [Sprint 2 Class Diagram](./Class-Diagram.md)

---

## 1. Direct-Manipulation Canvas Edit & OCC Autosave (`US-05`)

Traces `useCanvasState`, `connectionGuards.js`, `useSaveStatus` debouncing, `PATCH /api/maps/{map_id}/graph`, optimistic concurrency control (`expected_version`), and backend `validate_graph_structure()`.

```mermaid
sequenceDiagram
    actor User
    participant Canvas as "MindMapCanvas / EditorWorkspace"
    participant State as "useCanvasState (50-step Undo/Redo)"
    participant SaveHook as "useSaveStatus (400ms Debounce)"
    participant API as "FastAPI (maps/routes.py)"
    participant Validator as "graph_validator.py"
    participant DB as "PostgreSQL"

    User->>Canvas: Drag node / connect edge / edit label
    Canvas->>Canvas: validateConnection() (no self-loop, no duplicate, wouldCreateCycle BFS)
    alt Client guard rejects connection
        Canvas-->>User: Prevent connection & show guard feedback
    else Valid client edit
        Canvas->>State: Dispatch action (push past snapshot, clear future)
        Canvas->>SaveHook: scheduleSave(latestGraph)
        SaveHook->>API: PATCH /api/maps/{map_id}/graph {nodes, edges, expected_version}
        API->>DB: BEGIN TX -> lock_map_for_mutation(map_id)
        API->>DB: check_and_bump_map_version(map_id, expected_version)
        alt Version mismatch (stale tab)
            DB-->>API: OptimisticConcurrencyError
            API-->>SaveHook: HTTP 409 Conflict
            SaveHook-->>Canvas: Set SAVE_STATUS.ERROR & display reload warning
        else Version matched
            API->>DB: Reconcile nodes & edges -> list_map_nodes / list_map_edges
            API->>Validator: validate_graph_structure(nodes, edges, map_id)
            alt Graph invalid (cycle / >1 root / disconnected)
                Validator-->>API: validation_errors
                API->>DB: ROLLBACK TX
                API-->>SaveHook: HTTP 422 GraphValidationError
            else Graph valid
                API->>DB: COMMIT TX
                API-->>SaveHook: 200 OK {version: new_version, nodes, edges}
                SaveHook-->>Canvas: Update local version & badge = "Saved"
            end
        end
    end
```

---

## 2. Node-Level Comment & Partial Branch Regeneration (`US-06`)

Traces node comment creation and isolated subtree regeneration (`POST /api/maps/{map_id}/nodes/{node_id}/regenerate`), safety snapshot creation, `regenerate_node_task`, `validate_branch_draft`, and `replace_node_branch`.

```mermaid
sequenceDiagram
    actor User
    participant Inspector as "NodeInspector (Frontend)"
    participant API as "FastAPI (maps/routes.py)"
    participant DB as "PostgreSQL"
    participant Redis as "Redis ARQ Queue"
    participant Worker as "ARQ Worker (regenerate_node_task)"
    participant Graph as "run_regenerate_node (LangGraph)"
    participant Pinecone as "PineconeVectorStore"
    participant CB as "FastAPI (/internal/jobs)"

    User->>Inspector: Add comment on node & click Regenerate Branch
    Inspector->>API: POST /api/maps/{map_id}/nodes/{node_id}/comments {content}
    API->>DB: INSERT INTO public.node_comments
    API-->>Inspector: 201 Created (CommentResponse)

    Inspector->>API: POST /api/maps/{map_id}/nodes/{node_id}/regenerate {instruction, detail_level}
    API->>DB: Check ownership, node exists, no active map/node job
    API->>API: Compute BranchContext (descendant_ids, ancestor_labels, parent_edges)
    API->>DB: BEGIN TX -> create_generation_job(regenerate_node) + create_map_snapshot(Pre-regeneration)
    API->>Redis: enqueue_generation_job(GenerationRequest with BranchContext)
    API-->>Inspector: 202 Accepted {job_id, snapshot_id}

    Worker->>Graph: run_regenerate_node(GenerationDeps, initial_state)
    Graph->>Pinecone: retrieve_context(query=breadcrumb + instruction) + rerank_context()
    Graph->>CB: POST /internal/jobs/{job_id}/progress (40%)

    loop Up to max_retries
        Graph->>Graph: generate_branch_node (scoped prompt with ancestors read-only)
        Graph->>Graph: validate_branch_node -> validate_branch_draft(selected_node, allowed_node_ids, ancestor_labels)
    end

    alt Branch valid
        Graph->>Graph: resolve_branch_to_records() (preserves selected_node.id)
        Worker->>CB: POST /internal/jobs/{job_id}/complete (GenerationResult)
        CB->>DB: BEGIN TX -> replace_node_branch(map_id, target_node_id, new_nodes, new_edges)
        CB->>DB: UPDATE generation_jobs SET status='completed', progress_percent=100
    else Branch failed
        Worker->>CB: POST /internal/jobs/{job_id}/fail
        CB->>DB: UPDATE generation_jobs SET status='failed' (existing branch preserved)
    end

    Inspector->>API: Poll GET /api/maps/{map_id}/jobs/{job_id} -> GET /graph
    API-->>Inspector: Updated graph
```

---

## 3. Conversational Chat Turn & Action Proposal Confirmation (`US-06B`, `US-06C`)

Traces `POST /api/chat/messages`, `chat_turn_task`, intent routing, rolling summary persistence, and CAS-guarded `POST /api/chat/actions/{message_id}/confirm`.

```mermaid
sequenceDiagram
    actor User
    participant ChatUI as "ChatPanel / useCommentsChat"
    participant ChatAPI as "FastAPI (chat/routes.py)"
    participant DB as "PostgreSQL"
    participant Redis as "Redis ARQ Queue"
    participant Worker as "ARQ Worker (chat_turn_task)"
    participant Agent as "chat/agent.py (run_chat_turn)"
    participant Pinecone as "PineconeVectorStore"
    participant ChatCB as "FastAPI (/internal/chat)"

    User->>ChatUI: Send chat message
    ChatUI->>ChatAPI: POST /api/chat/messages {map_id, content, target_node_id}
    ChatAPI->>DB: save_message(role="user")
    ChatAPI->>DB: BEGIN TX -> create_generation_job(chat_turn) + load map_snapshot + thread summary + last 10 msgs
    ChatAPI->>Redis: enqueue_chat_turn_job(ChatTurnRequest)
    ChatAPI-->>ChatUI: 202 Accepted {job_id, chat_turn}

    Worker->>Agent: run_chat_turn(deps, request)
    Agent->>Agent: classify_intent(decision_model, message, map_snapshot)
    alt intent == question
        Agent->>Pinecone: retrieve_context() + rerank_context()
        Agent->>Agent: answer_question() -> extract [node:<uuid>] & source refs
    else intent == small_talk
        Agent->>Agent: handle_small_talk()
    else intent in (edit_proposal, regen_whole, regen_node)
        Agent->>Agent: build_action_proposal() -> validate target_node_ids against map_snapshot
    end

    opt Conversation length >= 6 messages
        Worker->>Worker: summarize_conversation(llm, messages, previous_summary)
    end
    Worker->>ChatCB: POST /internal/chat/{job_id}/complete (ChatCompleteCallback)
    ChatCB->>DB: BEGIN TX -> insert_chat_message(assistant, proposed_action, metadata) + update_chat_thread_summary + status='completed'

    ChatUI->>ChatAPI: Poll job -> refresh GET /api/maps/{map_id}/chat
    ChatAPI-->>ChatUI: Assistant message + ActionProposal diff card

    opt User clicks Confirm on ActionProposal card
        User->>ChatUI: Click Confirm
        ChatUI->>ChatAPI: POST /api/chat/actions/{message_id}/confirm {is_confirmed: true}
        ChatAPI->>DB: Atomic CAS UPDATE chat_messages SET execution_status='executing'
        alt CAS succeeded & action_type == edit_proposal
            ChatAPI->>DB: create_map_snapshot(Pre-edit) + check no root deletion + batch_update_graph()
            ChatAPI->>DB: UPDATE chat_messages metadata execution_status='applied'
            ChatAPI-->>ChatUI: 200 OK {status: "applied", data}
        else action_type in (regen_whole, regen_node)
            ChatAPI->>Redis: Enqueue regeneration job
            ChatAPI-->>ChatUI: 200 OK {status: "accepted", data: {job_id}}
        end
    end
```

---

## 4. Snapshot Restore and Map Export Flows (`US-07`, `US-08B`)

Traces non-destructive snapshot restoration (`POST /api/maps/{map_id}/snapshots/{identifier}/restore`) and server-side SVG/PDF/PNG export (`GET /api/maps/{map_id}/export`).

```mermaid
sequenceDiagram
    actor User
    participant FE as "Frontend (VersionHistoryPanel / ExportModal)"
    participant API as "FastAPI (snapshots / maps)"
    participant SnapSvc as "snapshots/service.py"
    participant ExportSvc as "services/export_service.py"
    participant Conv as "Export Microservice"
    participant DB as "PostgreSQL"

    alt Snapshot Restore
        User->>FE: Select snapshot & click Restore
        FE->>API: POST /api/maps/{map_id}/snapshots/{snapshot_id}/restore
        API->>SnapSvc: restore_snapshot_by_version_or_id(pool, map_id, id, uid)
        SnapSvc->>DB: BEGIN TX -> fetch snapshot -> restore_snapshot_data_to_map()
        Note over DB: Updates existing nodes/edges in place to preserve node_comments FKs
        SnapSvc->>DB: create_map_snapshot("Restored from version X") + check_and_bump_map_version()
        SnapSvc-->>API: {status: "restored", new_version, snapshot_data}
        API-->>FE: 200 OK
        FE-->>User: Render restored graph & bump version
    else Full-Graph Export
        User->>FE: Open ExportModal, choose format (PDF/PNG/SVG) & theme
        FE->>API: GET /api/maps/{map_id}/export?format=pdf&scale=2.0&theme=light
        API->>DB: list_map_nodes + list_map_edges
        API->>ExportSvc: build_full_graph_svg(nodes, edges, theme, scale)
        alt format == svg
            API-->>FE: 200 OK (image/svg+xml)
        else format in (pdf, png)
            API->>ExportSvc: ExportConversionAdapter.convert(svg, fmt, scale)
            ExportSvc->>Conv: POST EXPORT_CONVERTER_URL (timeout + retries)
            alt Converter succeeds
                Conv-->>ExportSvc: Binary PDF/PNG bytes
                API-->>FE: 200 OK (attachment download)
            else Converter unavailable (502)
                API-->>FE: 502 Export service unavailable
                FE->>FE: Fallback to client-side html2canvas + jsPDF
                FE-->>User: Download client-rendered PDF/PNG
            end
        end
    end
```

