# Sprint 3 — Sequence Diagrams

**Historical Baseline:** Final integrated Sprint 3 & audit-hardened codebase (`fix/sprint3-audit-hardening`).  
**Related Docs:** [Sprint 3 Overview](./Sprint-3-Overview.md) · [Sprint 3 Class Diagram](./Class-Diagram.md)

---

## 1. Admin Resumable Cascade User Deletion (`S3-DB1`, `S3-BE2`, Audit Hardening)

Traces `DELETE /api/admin/users/{user_id}` across its 3 short-lived, advisory-locked transactions (`account_deletion_requests`), storage cleanup, ARQ Pinecone namespace deletion polled outside DB transactions, Supabase Auth deletion, and immutable `admin_audit_log`.

```mermaid
sequenceDiagram
    actor Admin
    participant AdminUI as "AdminPage (Frontend)"
    participant AdminAPI as "FastAPI (routes/admin.py)"
    participant DB as "PostgreSQL (Supabase)"
    participant Storage as "Supabase Storage"
    participant Redis as "Redis ARQ Queue"
    participant Worker as "ARQ Worker (delete_account_map_vectors)"
    participant Pinecone as "PineconeVectorStore"
    participant GoTrue as "Supabase Auth Admin"

    Admin->>AdminUI: Confirm permanent deletion of target user
    AdminUI->>AdminAPI: DELETE /api/admin/users/{user_id}
    AdminAPI->>AdminAPI: require_admin_role() & check actor_id != user_id

    Note over AdminAPI,DB: Phase 0 — Suspend & register deletion request
    AdminAPI->>DB: BEGIN TX -> pg_advisory_xact_lock('account_delete:' + user_id)
    AdminAPI->>DB: UPDATE profiles SET suspended_at = COALESCE(suspended_at, now())
    AdminAPI->>DB: INSERT INTO account_deletion_requests (user_id, actor_id, map_ids)
    AdminAPI->>DB: INSERT INTO admin_audit_log (action='user.delete.requested')
    AdminAPI->>DB: COMMIT TX
    AdminAPI->>AdminAPI: clear_profile_cache & clear_token_cache

    Note over AdminAPI,Storage: Phase 1 — Storage cleanup
    AdminAPI->>DB: Check no pending/running generation_jobs for map_ids
    alt Active jobs running
        AdminAPI-->>AdminUI: 200 {success: false, message: "waiting for active jobs"}
    else No active jobs
        AdminAPI->>Storage: delete_user_storage_files(user_id)
        AdminAPI->>DB: UPDATE account_deletion_requests SET storage_cleaned_at = now()
    end

    Note over AdminAPI,Pinecone: Phase 2 — Vector cleanup (polled outside DB TX)
    opt map_ids present and vectors_cleaned_at IS NULL
        AdminAPI->>Redis: enqueue_job("delete_account_map_vectors", map_ids)
        Worker->>Pinecone: delete_namespace(map_id) for each map_id
        loop Poll up to 12 x 0.2s outside DB transaction
            AdminAPI->>Redis: job.result_info()
        end
        alt Still running or failed
            AdminAPI-->>AdminUI: 200 {success: false, pending: true} ("Retry deletion")
        else Succeeded
            AdminAPI->>DB: SET vectors_cleaned_at = now() & DELETE pending_vector_cleanups
        end
    end

    Note over AdminAPI,GoTrue: Phase 3 — Account removal & final audit
    AdminAPI->>DB: BEGIN TX -> SELECT ... FOR UPDATE
    AdminAPI->>GoTrue: admin.auth.admin.delete_user(user_id)
    AdminAPI->>DB: DELETE FROM public.profiles WHERE id = user_id
    AdminAPI->>DB: INSERT INTO admin_audit_log (action='user.delete')
    AdminAPI->>DB: UPDATE account_deletion_requests SET completed_at = now()
    AdminAPI->>DB: COMMIT TX
    AdminAPI-->>AdminUI: 200 {success: true}
```

---

## 2. Dynamic Pipeline Configuration Hot-Reload (`S3-BE8`, `S3-FE7`, `S3-L2`)

Traces admin updates on `/admin/config` persisting to `public.pipeline_config` and synchronizing to the running LLM worker via `GET /internal/config` without restarting containers.

```mermaid
sequenceDiagram
    actor Admin
    participant ConfigUI as "AdminPipelineConfigPage"
    participant AdminAPI as "FastAPI (/api/admin/config)"
    participant DB as "PostgreSQL (pipeline_config)"
    participant InternalAPI as "FastAPI (/internal/config)"
    participant CfgMgr as "DynamicConfigManager (Worker)"

    Admin->>ConfigUI: Toggle enable_two_pass, research_engine, model, etc.
    ConfigUI->>AdminAPI: PATCH /api/admin/config (PipelineConfigPatch)
    AdminAPI->>AdminAPI: require_admin_role() & validate PipelineConfigPatch
    AdminAPI->>DB: BEGIN TX -> UPDATE pipeline_config SET settings = settings || changes
    AdminAPI->>DB: record_audit_log(action="pipeline_config.update")
    AdminAPI->>DB: COMMIT TX
    AdminAPI-->>ConfigUI: 200 OK (effective PipelineConfig)

    loop Every refresh_interval_s (default 60s) or on_startup
        CfgMgr->>InternalAPI: GET /internal/config (Header: X-Internal-Service-Key)
        InternalAPI->>InternalAPI: internal_key_matches()
        InternalAPI->>DB: SELECT settings FROM pipeline_config WHERE singleton
        InternalAPI-->>CfgMgr: {version, flags, llm, prompts, refresh_interval_s}
        CfgMgr->>CfgMgr: DynamicPipelineConfig.model_validate()
        alt Validation succeeds
            CfgMgr->>CfgMgr: Update prompt_manager & rebuild LLMProvider
        else Invalid config
            CfgMgr->>CfgMgr: Reject atomically & retain last_known_valid_config
        end
    end
```

---

## 3. Bounded Research Subgraph, Context Budgeting & Long-Term Memory (`S3-A2`, `S3-L3`, `S3-L7`)

Traces Sprint 3's end-to-end generation enrichment: pre-flight memory retrieval, bounded 2-round research subgraph with Redis caching and DOI/URL deduplication, provider-aware `ContextBudgetManager` pruning, and fire-and-forget memory extraction.

```mermaid
sequenceDiagram
    participant Worker as "generate_mindmap (tasks.py)"
    participant MemAPI as "FastAPI (/internal/memory)"
    participant Graph as "LangGraph (nodes.py)"
    participant Subgraph as "Research Subgraph (research/subgraph.py)"
    participant Cache as "ResearchCache (Redis)"
    participant Tools as "PolicyEnforcedTool (Tavily / Wiki / Scholar)"
    participant Budget as "ContextBudgetManager"
    participant LLM as "Groq / OpenAI Provider"

    Worker->>MemAPI: GET /internal/memory?user_id=...&map_id=... (X-Internal-Service-Key + X-Internal-Job-ID)
    MemAPI-->>Worker: Active UserMemory list
    Worker->>Worker: select_top_k_relevant_memories()

    Worker->>Graph: run_generation(long_term_memories, purpose, ...)
    Graph->>Subgraph: run_research_subgraph(active_tools, max_rounds=2, budget=ResearchTimeBudget)
    loop Round 1..2 while not sufficient and not budget.is_expired()
        Subgraph->>LLM: plan_targeted_queries()
        par Parallel tool execution
            Subgraph->>Cache: cache.get(tool_name, query)
            alt Cache miss
                Subgraph->>Tools: PolicyEnforcedTool.invoke(user_id, budget)
                Tools-->>Subgraph: ToolResult[]
                Subgraph->>Cache: cache.set(ttl=3600s)
            end
        end
        Subgraph->>Subgraph: deduplicate_sources() (canonical URL & DOI)
        Subgraph->>Subgraph: evaluate_sufficiency()
    end
    Subgraph-->>Graph: (deduped_sources, research_warnings, degraded, tool_call_log)

    Graph->>Budget: allocate(system_prompt, seed, rag_chunks, memories, history, external_payloads)
    Note over Budget: Enforces memory <= 10% ceiling, then prunes: rag -> history -> external -> seed fallback
    Budget-->>Graph: BudgetedContext
    Graph->>LLM: generate(prompt, max_tokens=budgeted.max_output_tokens)
    LLM-->>Graph: Structured JSON Draft

    opt Generation completed & user_id present
        Worker->>Worker: fire_and_forget_memory_extraction()
        Worker->>MemAPI: POST /internal/memory/propose (advisory lock + Jaccard dedup + 500 cap)
        MemAPI-->>Worker: 201 Created / 200 Duplicate
    end
```

---

## 4. Server-Side Job Cancellation & Mid-Flight `409` Worker Abort (Sprint 3 Audit Hardening)

Traces unified cancellation across Frontend (`GenerationProgressView`), FastAPI (`POST /api/maps/{map_id}/jobs/{job_id}/cancel`), ARQ, and the worker's `JobCallbackClient` (`JobTerminatedError`).

```mermaid
sequenceDiagram
    actor User
    participant FE as "GenerationProgressView"
    participant API as "FastAPI (maps/routes.py)"
    participant DB as "PostgreSQL"
    participant Redis as "Redis ARQ"
    participant Worker as "ARQ Worker (tasks.py)"
    participant CB as "FastAPI (/internal/jobs)"

    User->>FE: Click Cancel Generation (confirm modal)
    FE->>API: POST /api/maps/{map_id}/jobs/{job_id}/cancel {delete_empty_draft}
    API->>DB: BEGIN TX -> SELECT ... FROM generation_jobs FOR UPDATE
    alt Job already completed / failed / rejected
        API-->>FE: 200 {cancelled: false, already_terminal: true}
    else Job pending (started_at IS NULL)
        API->>DB: UPDATE generation_jobs SET status='rejected', error_message='Generation cancelled by user.'
    else Job running (started_at IS NOT NULL)
        API->>DB: UPDATE generation_jobs SET status='failed', error_message='Generation cancelled by user.'
    end
    API->>Redis: Job(job_id).abort(timeout=0.05) (best-effort)

    opt delete_empty_draft == true and job_type == 'generate' and node_count == 0
        API->>API: delete_map_storage_files()
        API->>DB: INSERT INTO pending_vector_cleanups & DELETE FROM mind_maps
    end
    API-->>FE: 200 {cancelled: true, status, deleted_draft}

    alt Worker is just starting
        Worker->>CB: GET /internal/jobs/{job_id}
        CB-->>Worker: {already_terminal: true, status}
        Worker-->>Worker: Abort before LLM call & aclose()
    else Worker is mid-flight
        Worker->>CB: POST /internal/jobs/{job_id}/progress (percent)
        CB-->>Worker: HTTP 409 Conflict (job already terminal)
        CB--xWorker: JobCallbackClient raises JobTerminatedError
        Worker-->>Worker: Stop cleanly without overwriting backend status
    end
```

