# System Activity Diagrams

> **Scope:** Operational step-by-step control flows (with decision branches and error paths) for MindWeave's primary end-to-end user and worker workflows.
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [State Diagrams](./State-Diagrams.md) | [Sprint 3 Sequences](../../Sprint-Details/Sprint-3/Sequence-Diagrams.md)

---

## 1. Activity Diagram: Asynchronous Mind Map Generation & Worker Pipeline

Illustrates the complete generation workflow from seed upload through ARQ execution, pre-flight cancellation check, research enrichment, LangGraph validation, layout computation, and memory extraction.

```mermaid
flowchart TD
    Start(["User clicks Generate Mind Map"]) --> RateCheck{"RedisRateLimiter\nwithin generation quota?"}
    RateCheck -->|"No (429)"| Return429(["Return HTTP 429\nRetry-After"])
    RateCheck -->|"Yes"| ValidateInput{"Valid topic/files/seed_url\nand MIME sniff passes?"}
    ValidateInput -->|"No (400/415)"| ReturnErr(["Return HTTP 400 / 415"])
    ValidateInput -->|"Yes"| UploadStorage["Upload seed files to\nSupabase Storage (seed-uploads)\n& generate signed FileRefs"]
    UploadStorage --> CreateDB["Begin DB Tx:\nCheck no active job on map\nInsert generation_jobs (pending)\nHash callback_token_sha256\nInsert seed_assets"]
    CreateDB --> EnqueueARQ["Enqueue ARQ generate_mindmap\nto Redis Queue"]
    EnqueueARQ --> Return202(["Return HTTP 202 Accepted\n+ job_id + initial graph"])

    EnqueueARQ --> WorkerDequeue["ARQ Worker picks up\ngenerate_mindmap"]
    WorkerDequeue --> PreFlight{"Pre-flight GET\n/internal/jobs/{id}?"}
    PreFlight -->|"rejected / failed / 404"| AbortEarly(["Stop early without\ninvoking LLM"])
    PreFlight -->|"pending / running"| DynCfg["Load / refresh\nDynamicConfigManager\n(Provider, Model, Prompts)"]
    DynCfg --> FetchExtract["Fetch FileRefs via Signed URL\nRun ExtractorRegistry\n(PDF, DOCX/PPTX Zip-Guard, Image OCR/VLM)"]
    FetchExtract --> AnySeed{"Any usable seed\ncontent extracted?"}
    AnySeed -->|"No"| FailCallback["POST /internal/jobs/{id}/fail"]
    AnySeed -->|"Yes"| UpsertRAG["StructureAwareChunker\n+ PineconeVectorStore Upsert\n(namespace map_{id})"]
    UpsertRAG --> PolicyPlan["classify_seed_mode +\nplan_research"]
    PolicyPlan --> NeedsResearch{"Additional external\nresearch needed?"}
    NeedsResearch -->|"Yes"| ResearchSub["Run Research Subgraph\n(ArXiv, Scholar, Tavily, Wiki, WebReader)\nbounded by ToolQuotaLimiter & TimeBudget\n+ Deduplicate + Ingest chunks"]
    NeedsResearch -->|"No"| RetrieveAll
    ResearchSub --> RetrieveAll["Hybrid Search (Dense + BM25)\nin Pinecone + Retrieve Long-Term Memories"]
    RetrieveAll --> BudgetAlloc["ContextBudgetManager.allocate\n(Prune chunks -> seed -> memories -> prompt)\nVerify > MIN_FLOOR"]
    BudgetAlloc --> GenMode{"Two-pass outline mode\nenabled and detail != overview?"}
    GenMode -->|"Yes"| TwoPass["generate_outline ->\nparallel expand_branch -> merge"]
    GenMode -->|"No"| SinglePass["LangGraph: draft -> validate\n(Kahn cycle check + BFS single-root\n+ score_draft quality repair loop)"]
    TwoPass --> ValidateDraft
    SinglePass --> ValidateDraft{"DraftMindMap valid\nwithin max_retries?"}
    ValidateDraft -->|"No"| FailCallback
    ValidateDraft -->|"Yes"| PreCallbackCheck{"Cancel check_status\nbefore terminal callback"}
    PreCallbackCheck -->|"cancelled"| AbortPreSave(["Exit without mutating DB"])
    PreCallbackCheck -->|"active"| SendComplete["POST /internal/jobs/{id}/complete\n(HMAC Bearer token)"]

    SendComplete --> LockTx["Backend Tx:\nlock_map_for_mutation\nRe-check job not cancelled & OCC version\nCreate pre-mutation Snapshot (if regen)\nRun compute_layout (TB tree coordinates)\nReplace/Persist nodes & edges\nMark job completed & bump map version"]
    LockTx --> FireMemory["Async Fire-and-Forget:\nextract_and_propose_memories_async\n-> POST /internal/memory/propose"]
    FireMemory --> Done(["Frontend polls & renders updated Canvas"])
```

---

## 2. Activity Diagram: Conversational AI Turn & ActionProposal Confirmation

```mermaid
flowchart TD
    StartChat(["User sends message in ChatSidebar"]) --> RateLimitChat{"Within chat rate limit\n(20 req / min)?"}
    RateLimitChat -->|"No"| Chat429(["HTTP 429 Too Many Requests"])
    RateLimitChat -->|"Yes"| PersistUserMsg["Tx: get_or_create_chat_thread\nInsert user chat_message\nInsert generation_job (chat_turn)\nAssemble MemoryContext\n(Rolling summary + trimmed history)"]
    PersistUserMsg --> EnqueueChat["Enqueue chat_turn_task to Redis\nReturn HTTP 202 + job_id"]
    EnqueueChat --> WorkerChat["Worker: run_chat_turn (15s budget)"]
    WorkerChat --> ClassifyIntent["classify_intent\n(small_talk | map_qa |\nedit_graph | regenerate_node)"]
    ClassifyIntent -->|"small_talk"| HandleSmall["handle_small_talk\n(no retrieval)"]
    ClassifyIntent -->|"map_qa or edit_graph or regenerate_node"| CheckResearch{"should_conduct_research\n& Guard allows?"}
    CheckResearch -->|"Yes"| RunChatResearch["invoke_chat_research\n(ResearchInvocationGuard)"]
    CheckResearch -->|"No"| RetrieveCtx["Pinecone hybrid retrieve\n+ selected node subgraph"]
    RunChatResearch --> RetrieveCtx
    RetrieveCtx --> GenChatOutput{"Intent type?"}
    GenChatOutput -->|"map_qa"| AnswerQA["answer_question -> plain text reply"]
    GenChatOutput -->|"edit_graph"| BuildProposal["build_action_proposal ->\nstructured ActionProposal\n(create/update/delete nodes & edges)"]
    GenChatOutput -->|"regenerate_node"| BuildRegenProp["build_elaboration_action_proposal ->\nActionProposal (regenerate_node)"]

    HandleSmall --> CallbackChat
    AnswerQA --> CallbackChat
    BuildProposal --> CallbackChat
    BuildRegenProp --> CallbackChat
    CallbackChat["POST /internal/chat/{job_id}/complete"] --> BackendSave["Tx: Lock map row\nInsert assistant chat_message\nTrigger RollingSummarizer if threshold met\nSchedule background memory extraction"]

    BackendSave --> UserReview{"User action on\nActionProposal card?"}
    UserReview -->|"Reject"| MarkRejected(["POST /confirm (approved=false)\nSet is_confirmed = false"])
    UserReview -->|"Confirm"| ConfirmCheck{"Atomic CAS Update:\nis_confirmed IS NULL\n& OCC version matches?"}
    ConfirmCheck -->|"Stale / Conflict (409)"| ConflictUI(["Return HTTP 409 Conflict\nPrompt map refresh"])
    ConfirmCheck -->|"Yes & type = edit_graph"| ApplyEdit["Lock map -> Save auto-snapshot\nValidate DAG & apply batch edits\nBump map version"]
    ConfirmCheck -->|"Yes & type = regenerate_node"| TriggerBranchRegen["Validate no active node job\nCreate regenerate_node job\n& enqueue to ARQ"]
```

---

## 3. Activity Diagram: Three-Phase Admin Account Deletion

```mermaid
flowchart TD
    AdminReq(["Admin triggers DELETE /api/admin/users/{id}"]) --> SelfCheck{"target_id == admin_id?"}
    SelfCheck -->|"Yes"| BlockSelf(["HTTP 400 Cannot delete self"])
    SelfCheck -->|"No"| LockTarget["DB Tx: Check user exists\nUpsert account_deletion_requests\nCollect owned map_ids\nMark completion state"]
    LockTarget --> Phase1["Phase 1: Storage Cleanup\ndelete_user_storage_files\nUpdate storage_cleaned_at"]
    Phase1 --> Phase1OK{"Storage cleanup\nsucceeded?"}
    Phase1OK -->|"No"| Return502(["HTTP 502\nDeletion tracked for retry"])
    Phase1OK -->|"Yes"| Phase2["Phase 2: DB Cascade & Auth Revocation\nDELETE auth.users (cascades profiles,\nmind_maps, nodes, edges, comments,\nsnapshots, chat, memories)\nClear JWT & profile caches\nInsert admin_audit_log entry"]
    Phase2 --> EnqueuePhase3["Phase 3: Vector Cleanup\nEnqueue delete_account_map_vectors\nwith map_ids to ARQ"]
    EnqueuePhase3 --> ReturnSuccess(["Return HTTP 200\nWorker deletes Pinecone map_{id} namespaces\n& sets vectors_cleaned_at / completed_at"])
```

