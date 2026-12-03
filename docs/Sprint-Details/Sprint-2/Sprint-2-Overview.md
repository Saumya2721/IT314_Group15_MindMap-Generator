# Sprint 2 Details — Mind Map Editing, Persistence, Chat Refinement, and Export

**Project:** Mind Map Generator from Raw Ideas (MindWeave) — IT314 Group 15  
**Sprint Identifier:** Sprint 2 (`S2`)  
**Historical Baseline:** Repository commits `b810f74` (2026-11-09) through `51434ce` (2026-11-18), plus CI/security stabilization `b443756` and `4417cbc` (2026-11-20).  
**Related Diagrams:** [Sprint 2 Class Diagram](./Class-Diagram.md) · [Sprint 2 Sequence Diagrams](./Sequence-Diagrams.md)

---

## 1. Sprint Number and Title

**Sprint 2 — Mind Map Editing, Persistence, Conversational Refinement, and Export**

---

## 2. Sprint Objectives

Sprint 2 transformed MindWeave from a read-only generation viewer into a full-featured interactive mind map workspace with durable persistence, AI-assisted refinement, and multi-format export:

1. Build direct-manipulation graph editing on the React Flow canvas and Outline view with undo/redo, cycle/root guards, optimistic concurrency control (OCC), and debounced autosave.
2. Implement node-level comments and isolated subtree regeneration (`US-06` / `S2-BE2` / `S2-L7`) preserving unrelated branches and map history.
3. Deliver a conversational AI assistant (`ChatPanel`, `chat_turn_task`, `S2-L8`) capable of map-grounded Q&A with `[node:<uuid>]` citations and confirmation-gated `ActionProposal` diffs.
4. Establish short-term conversational memory (`S2-BE4` / `S2-L9`) with sliding context windows and rolling summaries persisted in `chat_threads`.
5. Implement point-in-time `map_snapshots` version history (`S2-DB2`) with non-destructive restore and pre-mutation safety snapshots.
6. Support full-graph export to PDF, PNG, and SVG (`US-07` / `S2-BE6`) via a server-side `ExportConversionAdapter` plus client-side `html2canvas`/`jsPDF` fallback.
7. Enable full-text and trigram map search (`US-08` / `S2-DB4`) and harden LLM chunking, token budgeting, and optional two-pass generation (`S2-L1`, `S2-L2`, `S2-L12`).

---

## 3. Problems Addressed

1. **All-or-Nothing Regeneration:** Users wanting to improve a single branch previously had to regenerate the entire map. Sprint 2 introduced `REGENERATE_NODE` jobs scoped by `BranchContext`, `ancestor_labels`, and `allowed_node_ids` so only the target subtree is replaced.
2. **Concurrent Tab Overwrites:** Editing the same map across tabs risked silent last-write-wins data loss. Sprint 2 added `mind_maps.version` (`If-Match` / `expected_version` OCC) and `OptimisticConcurrencyError` returning `HTTP 409`.
3. **LLM Context Blowup on Long PDFs (`LLM-413`) & OTPM Rate Errors:** Large raw seeds exceeded Groq/Qwen token ceilings. Sprint 2 added `StructureAwareChunker`, abstract-aware `format_seed_content`, `ContextBudget` compaction, and `TokenBudgetManager`.
4. **Unchecked AI Mutations:** Allowing a chat assistant to mutate the canvas silently could destroy user work. Sprint 2 enforced an explicit `ActionProposal` confirmation gate (`POST /api/chat/actions/{message_id}/confirm`) protected by atomic CAS (`execution_status`) and root-deletion guards.
5. **Viewport-Clipped Exports:** Standard browser screenshots clip nodes outside the visible viewport. Sprint 2 implemented full-bounding-box `build_full_graph_svg` on the backend and viewport-restoring full-graph rasterization in `exportService.js`.

---

## 4. User Stories and Requirements Addressed

### User Stories (`docs/requirements/product_user_stories.md` & `docs/requirements/sprint_Grouping.md`)

| ID | Title | Key Acceptance Scope Delivered in Sprint 2 |
|---|---|---|
| **US-05** | Direct-Manipulation Canvas Editing | Drag nodes, add/edit/delete nodes and labeled edges, client + server cycle/single-root validation, 50-step undo/redo (`useCanvasState`), hierarchical `OutlineView`, and autosave (`useSaveStatus`). |
| **US-06** | Node-Level Comment & Partial Regeneration | Attach/resolve/delete node comments (`node_comments`), trigger `POST /api/maps/{id}/nodes/{node_id}/regenerate`, replace only target subtree via `replace_node_branch`, and preserve branch on failure. |
| **US-06B** | Conversational Chat Assistant & Action Proposals *(Added Mid-Sprint)* | Interactive `ChatPanel` with intent classification (`question`, `small_talk`, `edit_proposal`, `regen_whole`, `regen_node`), cited nodes, and confirm/dismiss diff cards. |
| **US-06C** | Short-Term Conversational Memory *(Added Mid-Sprint)* | Per-map `chat_threads` rolling summaries (`RollingSummarizer`) + sliding context window (`MemoryContextAssembler`, `assemble_chat_context`). |
| **US-07** | Export a Mind Map | Backend `GET /api/maps/{id}/export` (SVG + `ExportConversionAdapter` for PDF/PNG) and frontend `ExportModal` (`html2canvas` + `jsPDF`) supporting full-graph and viewport scopes. |
| **US-08** | Save and Find Past Mind Maps | Persistent node positions/viewport (`view_x`, `view_y`, `view_zoom`), `GET /api/maps?q=...&sort=...` (`search_maps` RPC + repository `pg_trgm` / `ILIKE` search), and Dashboard search skeleton. |
| **US-08B** | Map Snapshots, Version History & Safe Restore *(Added Mid-Sprint)* | Immutable `map_snapshots` table, automatic pre-regeneration/pre-edit snapshots, `VersionHistoryPanel` with `<ReactFlow>` graph preview, and atomic `restore_snapshot_by_version_or_id`. |

### Functional, Non-Functional, and Domain Requirements

- **Functional Requirements:** `FR-11`–`FR-16` (Canvas Editing, Comments, Partial Regeneration, Undo/Redo), `FR-17`–`FR-19` (Persistence, Search, Export), `FR-36` (Scoped Regeneration), `FR-38` (External Format Conversion), `FR-42` (Conversational Chat Assistant & Proposals), `FR-43` (Short-Term Conversational Context).
- **Domain Requirements:** `DR-01`–`DR-04` reinforced across `graph_validator.py` (Kahn's algorithm cycle check, single-root, reachability) and `connectionGuards.js` (BFS cycle prevention in UI).

---

## 5. Features Implemented

### 5.1 Graph Validation, Editing APIs, and OCC
- `backend/app/maps/graph_validator.py` implementing `validate_graph_structure()` (unique IDs, color/dimension checks, same-map integrity, single root, Kahn's topological cycle detection, BFS reachability), `check_edge_creates_cycle()`, and `get_node_descendant_ids()`.
- Granular Node/Edge CRUD routes (`POST|GET|PATCH|DELETE /api/maps/{map_id}/nodes` and `.../edges`) plus atomic batch update (`POST /api/maps/{map_id}/graph/batch`, `PUT|PATCH /api/maps/{map_id}/graph`) with `expected_version` OCC bumping `mind_maps.version`.
- Frontend `EditorWorkspace` refactored out of `GeneratingPage` with `useCanvasState`, `useCanvasViewport`, `useSaveStatus`, `AddNodeDialog`, `EdgeInspector`, and `OutlineView`.

### 5.2 Node Comments, Branch Regeneration, and Two-Pass Expansion
- `node_comments` table + CRUD endpoints (`.../nodes/{node_id}/comments`) with `open`/`resolved` status tracking.
- `POST /api/maps/{map_id}/nodes/{node_id}/regenerate` extracting `BranchContext` and `ancestor_labels`, creating a pre-regeneration snapshot, and enqueuing `regenerate_node_task` (`JobType.REGENERATE_NODE`).
- `llm/mindmap_llm/orchestration/expansion.py` introducing reusable `expand_branch()`, `generate_outline()` (4–8 branches), `expand_branches_parallel()` (semaphore-bounded concurrency), and `execute_two_pass_generation()` (`S2-L12`).
- `llm/mindmap_llm/validation/schema.py` extended with `validate_branch_draft()` (branch-root & ancestor immutability), `resolve_branch_to_records()`, `run_quality_checks()`, and `score_draft()`.

### 5.3 Conversational Chat Agent & Short-Term Memory
- `POST /api/chat/messages` (`202 Accepted`) assembling current `MapSnapshot`, bounded chat history, and rolling `summary` into `ChatTurnRequest` (`chat_turn_task`).
- Linear async `run_chat_turn()` dispatching via `classify_intent()` (`ChatIntent`: `question`, `edit_proposal`, `regen_whole`, `regen_node`, `small_talk`) to `answer_question()`, `handle_small_talk()`, or `build_action_proposal()`.
- `POST /api/chat/actions/{message_id}/confirm` using atomic SQL compare-and-swap (`execution_status = 'executing'`) to execute confirmed graph edits, full regenerations, or node regenerations once while preventing root node deletion.
- `POST /internal/chat/{job_id}/complete` persisting assistant replies, `[node:<uuid>]` citations, and rolling conversation summaries (`RollingSummarizer`).

### 5.4 Snapshots, Search, and Export
- Immutable `map_snapshots` table (protected by `reject_map_snapshot_mutation()` DB trigger) with `GET/POST/DELETE /api/maps/{id}/snapshots` and non-destructive `restore_snapshot_data_to_map()` preserving existing node IDs and comments.
- Two-tier `search_maps`: PostgreSQL `public.search_maps()` RPC (`ts_vector` + `ts_headline`) and FastAPI `repository.search_maps()` (`pg_trgm`/escaped `ILIKE` + multi-sort + offset pagination).
- `ExportConversionAdapter` (`build_full_graph_svg()` -> headless converter service) + client-side `exportMindMap()` (`html2canvas`, `jspdf`).

### 5.5 Ingestion, Prompting, and Quality Evaluation
- `StructureAwareChunker` and `TextChunk` preserving Markdown/numbered heading breadcrumbs and page numbers (`S2-L1`, `S2-L2`).
- `orchestration/policy.py` (`classify_seed_mode`, `plan_research`), `tools/research_planner.py` (`plan_research_queries`, `execute_research_queries`), and `tests/evaluation/harness.py` benchmark suite (`#99`).

---

## 6. Important Modules and Files Developed or Modified

| Layer | Key Modules & Files Added / Updated in Sprint 2 (`51434ce`) |
|---|---|
| **Backend (`backend/`)** | `app/maps/{graph_validator.py,schemas.py,routes.py}`, `app/chat/{dependencies.py,routes.py,schemas.py,service.py}`, `app/snapshots/{routes.py,schemas.py,service.py}`, `app/memory/{routes.py,schemas.py,service.py,context_assembler.py,summarizer.py,token_budget.py,callback_handler.py}`, `app/services/{export_service.py,mindmap_service.py,queue.py}`, `app/routes/internal.py`, `app/contracts/models.py`, `db/repository.py` |
| **LLM Worker (`llm/`)** | `mindmap_llm/chat/{agent.py,intents.py,prompts.py,proposals.py,qa.py,context.py,memory.py,expansion.py,token_budget.py}`, `mindmap_llm/orchestration/{expansion.py,policy.py,prompts.py,graph.py,nodes.py}`, `mindmap_llm/rag/chunking.py`, `mindmap_llm/tools/research_planner.py`, `mindmap_llm/validation/schema.py`, `mindmap_llm/worker/tasks.py`, `mindmap_llm/callback/client.py`, `tests/evaluation/harness.py` |
| **Frontend (`frontend/`)** | `src/components/canvas/{EditorWorkspace.jsx,AddNodeDialog.jsx,EdgeInspector.jsx,OutlineView.jsx,ChatPanel.jsx,ExportModal.jsx,SaveStatusBadge.jsx,useCanvasState.js,useCanvasViewport.js,useCommentsChat.js,useExportHistory.js,useSaveStatus.js}`, `src/components/generator/GenerationProgressView.jsx`, `src/components/history/VersionHistoryPanel.jsx`, `src/components/dashboard/DashboardSearchSkeleton.jsx`, `src/services/exportService.js`, `src/utils/connectionGuards.js` |
| **Database (`supabase/`)** | Migrations `20261016000000` through `20261114000500` (`node_comments`, `map_snapshots`, `chat_threads.summary`, `chat_messages.proposed_action/metadata`, `agent_memories` initial table, `search_maps`, `pg_trgm`, `view_x/y/zoom`), pgTAP tests `04..08*.sql` |

---

## 7. Sprint Outcome

At the end of Sprint 2 (`51434ce` / `b443756`), MindWeave provided complete interactive editing, OCC-guarded persistence, node-level comment and branch regeneration, conversational AI Q&A with confirmation-gated action proposals, short-term memory, snapshot version rollback, search, and multi-format export.

> **Historical Accuracy Note:** At the end of Sprint 2 (`51434ce`), `backend/app/services/generator.py::compute_layout` still used the Sprint 1 radial layout; the Top-to-Bottom (TB) tree layout engine (`compute_layout` rewrite + `compute_incremental_layout` + `compute_branch_layout`), role-based Admin Panel, Long-Term Memory CRUD/GDPR UI, LangSmith tracing, and Sprint 3 research/ingestion expansions were delivered in Sprint 3.

