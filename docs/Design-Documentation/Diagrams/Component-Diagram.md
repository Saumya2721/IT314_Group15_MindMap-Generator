# System Component Diagram

> **Scope:** Modular software components and their provided/consumed interfaces across Frontend (`frontend/src/`), Backend (`backend/app/`), Worker/LLM (`llm/mindmap_llm/`), and Infrastructure services.
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Overall System Architecture](./System-Architecture.md) | [Deployment Diagram](./Deployment-Diagram.md)

---

## 1. End-to-End Component & Dependency Topology

```mermaid
flowchart LR
    subgraph FrontendComponents["Frontend SPA Modules (frontend/src/)"]
        F_Router["App.jsx\nProtectedRoute & AdminRoute Guards"]
        F_AuthCtx["context/AuthContext.jsx\nSession Bootstrap & Refresh"]
        F_MapCtx["context/MindMapContext.jsx\nMap Graph & Selection State"]
        F_Editor["pages/EditorPage.jsx + EditorWorkspace.jsx\nHooks: useCanvasState, useCanvasViewport,\nuseCommentsChat, useExportHistory, useSaveStatus"]
        F_Canvas["components/canvas/MindMapCanvas.jsx\nRootNode, BranchNode, ConceptNode, OutlineView"]
        F_Inspect["components/canvas/NodeInspector.jsx\n& EdgeInspector.jsx (Comments + Branch Regen)"]
        F_Chat["components/canvas/ChatPanel.jsx\nChat Turns & ActionProposal Confirm"]
        F_Hist["components/history/VersionHistoryPanel.jsx\nSnapshot Save, Preview & Restore"]
        F_Export["components/canvas/ExportModal.jsx\nJSON/SVG/PNG/PDF Client & Server Export"]
        F_Mem["pages/memory/MemoryPage.jsx\nLTM CRUD & GDPR Export"]
        F_Admin["pages/admin/AdminPage.jsx\n& AdminPipelineConfigPage.jsx"]
        F_Services["services/\napiClient.js, authService.js, mindMapService.js,\nmemoryService.js, adminService.js, exportService.js"]

        F_Router --> F_AuthCtx
        F_Router --> F_MapCtx
        F_Router --> F_Editor
        F_Editor --> F_Canvas
        F_Editor --> F_Inspect
        F_Editor --> F_Chat
        F_Editor --> F_Hist
        F_Editor --> F_Export
        F_Router --> F_Mem
        F_Router --> F_Admin
        F_AuthCtx --> F_Services
        F_MapCtx --> F_Services
        F_Editor --> F_Services
        F_Mem --> F_Services
        F_Admin --> F_Services
    end

    subgraph BackendComponents["Backend API Components (backend/app/)"]
        B_Auth["auth/ + core/supabase.py\nroutes/auth.py + AuthService + JWT/JWKS"]
        B_Maps["maps/\nroutes.py + graph_validator.py + schemas.py"]
        B_Chat["chat/\nroutes.py + service.py + schemas.py"]
        B_MemLTM["memories/\nroutes.py + service.py (/api/memories + /internal/memory)"]
        B_MemCtx["memory/\ncontext_assembler.py + summarizer.py + token_budget.py"]
        B_Snap["snapshots/\nroutes.py + service.py"]
        B_Uploads["uploads/\nservice.py (MIME Sniff + Signed URL + Storage Cleanup)"]
        B_Admin["routes/admin.py\nUser Mgmt + Audit Log + PipelineConfig"]
        B_Internal["routes/internal.py\nJob/Chat Callbacks + /internal/config"]
        B_Services["services/\nMindMapBackendService + generator.py + queue.py\nrate_limiter.py + export_service.py + pipeline_config.py"]
        B_DB["db/\nconnection.py + repository.py + models.py"]

        B_Maps --> B_Uploads
        B_Maps --> B_Services
        B_Maps --> B_DB
        B_Chat --> B_Services
        B_Chat --> B_MemCtx
        B_Chat --> B_DB
        B_Snap --> B_DB
        B_MemLTM --> B_DB
        B_Admin --> B_DB
        B_Admin --> B_Uploads
        B_Admin --> B_Services
        B_Internal --> B_Services
        B_Internal --> B_MemCtx
        B_Internal --> B_DB
    end

    subgraph WorkerComponents["Worker & LLM Pipeline Components (llm/mindmap_llm/)"]
        W_Entry["worker/\nsettings.py + tasks.py + files.py"]
        W_DynCfg["dynamic_config/\nmanager.py + prompt_manager.py + schema.py"]
        W_Ingest["ingestion/ & seed/\nExtractorRegistry + OfficeSecurity + normalizer.py"]
        W_RAG["rag/\nStructureAwareChunker + PineconeVectorStore + retrieval.py"]
        W_Research["research/ & tools/\nsubgraph.py + planner.py + dedup.py + cache.py\nPolicyEnforcedTool + 5 Search/Reader Tools"]
        W_Orch["orchestration/\ngraph.py + nodes.py + expansion.py\ncontext_budget.py + context_discovery.py"]
        W_Chat["chat/\nagent.py + intents.py + qa.py + proposals.py + research.py"]
        W_Mem["memory/\nclient.py + integration.py + extraction.py + scoring.py"]
        W_Val["validation/\nschema.py (DraftMindMap + QualityReport)"]
        W_Prov["providers/ & embeddings/\nGroq/OpenAI/Mock + SafeDecisionModel + FastEmbed/CF/HF"]
        W_CB["callback/ & tracing.py\nJobCallbackClient + LangSmith trace_span"]

        W_Entry --> W_DynCfg
        W_Entry --> W_Ingest
        W_Entry --> W_Orch
        W_Entry --> W_Chat
        W_Entry --> W_Mem
        W_Entry --> W_CB
        W_Orch --> W_RAG
        W_Orch --> W_Research
        W_Orch --> W_Val
        W_Orch --> W_Prov
        W_Chat --> W_Research
        W_Chat --> W_RAG
        W_Chat --> W_Prov
        W_DynCfg --> W_Prov
    end

    F_Services -->|"REST over HTTPS/Proxy"| B_Auth
    F_Services -->|"REST over HTTPS/Proxy"| B_Maps
    F_Services -->|"REST over HTTPS/Proxy"| B_Chat
    F_Services -->|"REST over HTTPS/Proxy"| B_MemLTM
    F_Services -->|"REST over HTTPS/Proxy"| B_Snap
    F_Services -->|"REST over HTTPS/Proxy"| B_Admin

    B_Services -->|"ARQ Job Payloads via Redis"| W_Entry
    W_CB -->|"HMAC Callback HTTP"| B_Internal
    W_DynCfg -->|"X-Internal-Service-Key"| B_Internal
    W_Mem -->|"X-Internal-Service-Key + X-Internal-Job-ID"| B_MemLTM
```

---

## 2. Shared Contract Governance

Both `backend/app/contracts/models.py` and `llm/mindmap_llm/contracts/models.py` mirror strict Pydantic v2 schemas (`GenerationRequest`, `GenerationResult`, `RegenerateNodeResult`, `ChatTurnRequest`, `ChatTurnResult`, `ActionProposal`, `BranchContext`, `FileRef`, `ToolCallLogEntry`) so the Backend API and ARQ Worker remain **package-decoupled** across container boundaries while guaranteeing wire compatibility.
