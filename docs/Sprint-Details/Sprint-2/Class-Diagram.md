# Sprint 2 — Class Diagram

**Historical Baseline:** Repository state at end of Sprint 2 (`51434ce`, 2026-11-18).  
**Related Docs:** [Sprint 2 Overview](./Sprint-2-Overview.md) · [Sprint 2 Sequence Diagrams](./Sequence-Diagrams.md)

This diagram captures the major classes, schemas, and service relationships added or substantially expanded during Sprint 2 across editing, OCC persistence, node regeneration, conversational chat, short-term memory, snapshots, export, and structure-aware chunking.

```mermaid
classDiagram
    direction TB

    namespace Backend_Editing_Snapshots_And_Export {
        class GraphValidator {
            <<module graph_validator>>
            +validate_graph_structure(nodes, edges, map_id) list~str~
            +check_edge_creates_cycle(existing_edges, src_id, tgt_id) bool
            +find_root_node_id(nodes, edges) UUID
            +get_node_descendant_ids(edges, root_node_id) set~UUID~
        }

        class BatchGraphUpdateRequest {
            +expected_version: int
            +create_nodes: list~BatchNodeItem~
            +update_nodes: list~BatchNodeUpdateItem~
            +delete_node_ids: list~UUID~
            +create_edges: list~BatchEdgeItem~
            +update_edges: list~BatchEdgeUpdateItem~
            +delete_edge_ids: list~UUID~
            +validate_graph: bool
        }

        class OptimisticConcurrencyError {
            +expected_version: int
            +actual_version: int
        }

        class SnapshotService {
            <<module snapshots.service>>
            +get_snapshot_by_version(conn, map_id, version_number) dict
            +restore_snapshot_data_to_map(conn, map_id, snapshot_data) dict
            +restore_snapshot_by_version_or_id(pool, map_id, identifier, user_id) dict
        }

        class ExportConversionAdapter {
            +converter_url: str
            +timeout_seconds: float
            +max_retries: int
            +convert(svg_content, target_format, scale) bytes
        }
    }

    namespace Backend_ShortTerm_Memory_And_Chat {
        class MemoryService {
            +budget: TokenBudget
            +summarizer: RollingSummarizer
            +assembler: MemoryContextAssembler
            +callback_handler: MemoryCallbackHandler
            +build_context(map_id, raw_messages, existing_summary, window_size) MemoryContext
            +format_context_for_llm(context) str
            +handle_job_callback(payload) dict
        }

        class MemoryContextAssembler {
            +budget: TokenBudget
            +summarizer: RollingSummarizer
            +budget_manager: TokenBudgetManager
            +assemble(map_id, raw_messages, existing_summary, llm_provider, window_size) MemoryContext
            +format_for_llm(context) str
        }

        class RollingSummarizer {
            +needs_summary(messages) bool
            +create_rolling_summary(map_id, messages, existing_summary, llm_provider) RollingSummary
            +generate_summary(messages) str
        }

        class TokenBudgetManager {
            +budget: TokenBudget
            +get_available_for_history() int
            +trim_messages_to_budget(messages, available_tokens) tuple
            +calculate_context_tokens(messages, summary) int
        }

        class MemoryCallbackHandler {
            +handle_completion(payload) dict
            +get_cached_summary(map_id) str
        }

        class ChatCompleteCallback {
            +map_id: UUID
            +job_id: UUID
            +assistant_message: str
            +summary: str
            +action_proposal: dict
            +cited_node_ids: list~UUID~
            +source_refs: list~str~
            +status: str
        }
    }

    namespace Sprint2_Wire_Contracts {
        class BranchContext {
            +nodes: list~NodeDraft~
            +edges: list~EdgeDraft~
            +target_node_id: UUID
            +target_node_label: str
            +descendant_ids: list~str~
            +ancestor_labels: list~str~
            +parent_edges: list~dict~
        }

        class ChatTurnRequest {
            +job_id: UUID
            +map_id: UUID
            +job_type: JobType
            +message: str
            +thread_id: UUID
            +target_node_id: UUID
            +history: list~ChatMessage~
            +summary: str
            +map_snapshot: MapSnapshot
            +memory_context: dict
        }

        class ChatTurnResponse {
            +intent: ChatIntent
            +answer: str
            +action_proposal: ActionProposal
            +cited_node_ids: list~UUID~
            +source_refs: list~str~
            +needs_clarification: bool
            +clarification_question: str
        }

        class ActionProposal {
            +action_type: ChatIntent
            +target_node_ids: list~UUID~
            +target_node_id: UUID
            +parameters: GraphEditParameters
            +explanation: str
            +instruction: str
        }

        class GraphEditParameters {
            +update_nodes: list~dict~
            +create_nodes: list~CreateNodeParam~
            +delete_nodes: list~str~
            +update_edges: list~dict~
            +create_edges: list~CreateEdgeParam~
            +delete_edges: list~str~
        }
    }

    namespace LLM_Chat_Chunking_And_Expansion {
        class ChatAgent {
            <<module chat.agent>>
            +run_chat_turn(deps, request) ChatTurnResponse
        }

        class BranchExpansionResult {
            +selected_node: NodeDraft
            +nodes: list~NodeDraft~
            +edges: list~EdgeDraft~
            +draft: DraftMindMap
            +retrieved_chunks: list~RetrievedChunk~
            +status: str
            +errors: list~str~
        }

        class StructureAwareChunker {
            +root_title: str
            +chunk_size: int
            +overlap: int
            +breadcrumb_stack: list
            +chunk(text, root_title, fallback_root) list~TextChunk~
        }

        class TextChunk {
            +breadcrumb: str
            +section_path: str
            +breadcrumbs: list~str~
            +heading_level: int
            +page_number: int
            +char_length: int
        }

        class ResearchPlan {
            +mode: SeedMode
            +web_search: bool
            +arxiv_search: bool
            +reason: str
        }

        class QualityReport {
            +warnings: list~str~
            +passed: bool
        }
    }

    namespace Frontend_Workspace_Hooks {
        class EditorWorkspace {
            <<React Component>>
            +onSaveGraph()
            +onRegenerateBranch()
            +onConfirmProposal()
            +onRestoreSnapshot()
        }

        class useCanvasState {
            <<React Hook>>
            +nodes: list
            +edges: list
            +past: list
            +future: list
            +canUndo: bool
            +canRedo: bool
            +undo()
            +redo()
        }

        class useCommentsChat {
            <<React Hook>>
            +loadCommentsForNode()
            +sendChatMessage()
            +confirmAction()
            +dismissAction()
        }

        class useExportHistory {
            <<React Hook>>
            +loadSnapshots()
            +restoreSnapshot()
            +deleteSnapshot()
        }

        class useSaveStatus {
            <<React Hook>>
            +status: str
            +scheduleSave()
            +flushSave()
            +retry()
        }
    }

    MemoryService *-- MemoryContextAssembler
    MemoryService *-- RollingSummarizer
    MemoryService *-- MemoryCallbackHandler
    MemoryContextAssembler *-- TokenBudgetManager
    MemoryContextAssembler --> RollingSummarizer

    ChatTurnRequest *-- MapSnapshot
    ChatTurnResponse *-- ActionProposal
    ActionProposal *-- GraphEditParameters
    ChatAgent ..> ChatTurnRequest : consumes
    ChatAgent ..> ChatTurnResponse : produces

    StructureAwareChunker ..> TextChunk : produces
    str <|-- TextChunk

    EditorWorkspace *-- useCanvasState
    EditorWorkspace *-- useCommentsChat
    EditorWorkspace *-- useExportHistory
    EditorWorkspace *-- useSaveStatus
    BatchGraphUpdateRequest ..> GraphValidator : validated by
    BatchGraphUpdateRequest ..> OptimisticConcurrencyError : raises on stale version
```

---

## Historical Accuracy Notes

1. Classes, hooks, and module boundaries above reflect Sprint 2 (`51434ce`, 2026-11-18).
2. `TokenBudgetManager` in Sprint 2 represents the **chat-history** budget manager (`backend/app/memory/token_budget.py`), distinct from Sprint 3's **generation pipeline** `ContextBudgetManager` (`llm/mindmap_llm/orchestration/context_budget.py`).
3. Admin RBAC, `DynamicConfigManager`, long-term user memories (`MemoryClient` / `agent_memories`), and 5-tool research subgraphs did not exist yet in Sprint 2 and appear in the [Sprint 3 Class Diagram](../Sprint-3/Class-Diagram.md).

