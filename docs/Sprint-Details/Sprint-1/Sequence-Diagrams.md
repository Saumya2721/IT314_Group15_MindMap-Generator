# Sprint 1 — Sequence Diagrams

**Historical Baseline:** Repository state at end of Sprint 1 (`a83a8c0`, 2026-11-03).  
**Related Docs:** [Sprint 1 Overview](./Sprint-1-Overview.md) · [Sprint 1 Class Diagram](./Class-Diagram.md)

---

## 1. User Sign In and Google OAuth Callback Flow (`US-01`)

Traces dual-defense authentication (`HttpOnly` cookies + `sessionStorage` Bearer token) and silent `401` refresh as implemented in `backend/app/routes/auth.py`, `backend/app/auth/service.py`, `frontend/src/pages/OAuthCallbackPage.jsx`, and `frontend/src/services/apiClient.js`.

```mermaid
sequenceDiagram
    actor User
    participant FE as "Frontend (LoginPage / OAuthCallbackPage)"
    participant API as "FastAPI (/auth/*)"
    participant AuthSvc as "AuthService"
    participant GoTrue as "Supabase GoTrue Auth"

    alt Email & Password Login
        User->>FE: Enter email & password, submit
        FE->>API: POST /auth/login {email, password}
        API->>AuthSvc: login(email, password)
        AuthSvc->>GoTrue: sign_in_with_password(...)
        alt Invalid credentials
            GoTrue-->>AuthSvc: Auth error
            AuthSvc-->>API: HTTP 401 Invalid Email or Password
            API-->>FE: 401 Error
            FE-->>User: Display error banner
        else Valid credentials
            GoTrue-->>AuthSvc: session {access_token, refresh_token, user}
            AuthSvc-->>API: session_data
            API->>API: set_auth_cookies(HttpOnly access_token & refresh_token)
            API-->>FE: 200 OK {access_token, refresh_token, user}
            FE->>FE: Store token in memory & sessionStorage
            FE-->>User: Navigate to /dashboard
        end
    else Google OAuth Flow
        User->>FE: Click "Continue with Google"
        FE->>FE: Save return path in sessionStorage
        FE->>API: GET /auth/google
        API->>AuthSvc: get_google_auth_url(redirect_to)
        AuthSvc->>GoTrue: sign_in_with_oauth(provider="google")
        GoTrue-->>AuthSvc: Google OAuth consent URL
        API-->>FE: {google_auth_url}
        FE->>User: Redirect browser to Google OAuth
        User->>GoTrue: Approve Google consent
        GoTrue-->>FE: Redirect to /auth/callback?code=...
        FE->>API: POST /auth/google/callback {code}
        API->>AuthSvc: exchange_code_for_session(code)
        AuthSvc->>GoTrue: exchange_code_for_session({auth_code})
        GoTrue-->>AuthSvc: session + user
        API->>API: set_auth_cookies(...)
        API-->>FE: 200 OK {access_token, user}
        FE->>API: GET /me (hydrateFromOAuth)
        API-->>FE: {id, email, profile}
        FE-->>User: Navigate to sanitized return path (/dashboard)
    end
```

---

## 2. Seed Upload and Asynchronous Mind Map Generation (`US-02`, `US-03`)

Traces `POST /api/maps/{map_id}/generate` (`202 Accepted`), magic-byte upload validation, Supabase Storage upload, Redis ARQ dispatch, LangGraph 7-node orchestration, Pinecone ingestion, retry validation, and radial layout persistence on callback.

```mermaid
sequenceDiagram
    actor User
    participant FE as "Frontend (CreateMapPage / GeneratingPage)"
    participant API as "FastAPI (maps/routes.py)"
    participant UploadSvc as "uploads/service.py"
    participant Storage as "Supabase Storage (seed-assets)"
    participant DB as "PostgreSQL (Supabase)"
    participant Redis as "Redis ARQ Queue"
    participant Worker as "ARQ Worker (tasks.py)"
    participant Graph as "LangGraph (orchestration/graph.py)"
    participant Pinecone as "PineconeVectorStore"
    participant LLM as "GroqProvider & Tools"
    participant CB as "FastAPI (/internal/jobs)"

    User->>FE: Submit topic, ideas, detail_level, and files
    FE->>API: POST /api/maps (create draft map)
    API->>DB: INSERT INTO public.mind_maps
    DB-->>API: map_id
    API-->>FE: 201 Created {id: map_id}

    FE->>API: POST /api/maps/{map_id}/generate (multipart/form-data)
    API->>DB: assert_map_owner & check existing nodes / active job
    API->>API: limiter.check(uid)
    API->>DB: BEGIN TX -> get_or_create_chat_thread + insert_chat_message + create_generation_job(pending, callback_token_hash)

    opt Files attached
        API->>UploadSvc: read_uploads(files) -> sniff_mime()
        alt Unsupported/oversized/corrupt file
            UploadSvc-->>API: HTTP 413 / 415 / 422
            API->>DB: UPDATE generation_jobs SET status='rejected'
            API-->>FE: 4xx Error
        end
        API->>UploadSvc: store_files(uid, map_id, job_id, items)
        UploadSvc->>Storage: upload(<uid>/<map_id>/<job_id>/<idx>_<name>) + create_signed_url
        Storage-->>UploadSvc: signed_urls
    end

    API->>Redis: enqueue_generation_job("generate_mindmap", GenerationRequest)
    alt Redis unavailable or enqueue fails
        API->>Storage: Compensating remove(stored_keys)
        API->>DB: UPDATE generation_jobs SET status='rejected'
        API-->>FE: 503 / 502 Error
    end
    API-->>FE: 202 Accepted {job_id, poll: /api/maps/{id}/jobs/{job_id}}

    Worker->>Redis: Dequeue generate_mindmap(request_payload)
    Worker->>CB: GET /internal/jobs/{job_id} (check_status)
    CB-->>Worker: {already_terminal: false}
    Worker->>Worker: fetch_all(FileRef signed URLs) & normalize_seed()

    alt No usable seed content (NoUsableSeedContent)
        Worker->>CB: POST /internal/jobs/{job_id}/fail (status="rejected")
        CB->>DB: UPDATE generation_jobs SET status='rejected'
    else Valid normalized seed
        Worker->>Graph: run_generation(GenerationDeps, GenerationState)
        Graph->>Pinecone: ingest_seed_text(namespace=map_id)
        Graph->>CB: POST /internal/jobs/{job_id}/progress (10%)
        Graph->>LLM: classify_routing (detail_level, web_search, arxiv_search)
        Graph->>CB: POST /internal/jobs/{job_id}/progress (20%)
        opt External tools selected
            Graph->>LLM: invoke TavilyWebSearchTool / ArxivTool
            Graph->>Pinecone: ingest_tool_result(...)
        end
        Graph->>Pinecone: retrieve_context() + rerank_context()
        Graph->>CB: POST /internal/jobs/{job_id}/progress (40%)

        loop Until valid DraftMindMap or retry_count > max_retries
            Graph->>LLM: generate_node (GENERATION_SYSTEM_PROMPT + user prompt)
            Graph->>CB: POST /internal/jobs/{job_id}/progress (70%)
            Graph->>Graph: validate_node -> validate_draft(DR-01..DR-04)
        end

        alt Validation succeeded
            Graph->>Graph: resolve_to_records() -> NodeDraft[], EdgeDraft[]
            Graph->>CB: POST /internal/jobs/{job_id}/progress (85%)
            Worker->>CB: POST /internal/jobs/{job_id}/progress (100%)
            Worker->>CB: POST /internal/jobs/{job_id}/complete (GenerationResult)
            CB->>CB: verify_callback_auth() & compute_layout(radial)
            CB->>DB: BEGIN TX -> FOR UPDATE -> insert_seed_asset + persist_generated_graph + status='completed'
        else Retries exhausted or unhandled error
            Worker->>CB: POST /internal/jobs/{job_id}/fail (GenerationError)
            CB->>DB: UPDATE generation_jobs SET status='failed'
        end
    end

    loop Every 1s until terminal status
        FE->>API: GET /api/maps/{map_id}/jobs/{job_id}
        API->>DB: SELECT status, progress_percent
        API-->>FE: Job status JSON
    end
    FE->>API: GET /api/maps/{map_id}/graph
    API-->>FE: {nodes, edges}
    FE-->>User: Render mind map in MindMapCanvas
```

---

## 3. Whole-Map Regeneration Flow (`US-04`)

Traces full-map regeneration (`POST /api/maps/{map_id}/regenerate`), verifying that the original seed is reconstructed from Pinecone without re-uploading files and that the previous graph is only replaced upon successful validation.

```mermaid
sequenceDiagram
    actor User
    participant FE as "Frontend (EditorPage)"
    participant API as "FastAPI (maps/routes.py)"
    participant DB as "PostgreSQL"
    participant Redis as "Redis ARQ Queue"
    participant Worker as "ARQ Worker (tasks.py)"
    participant Pinecone as "PineconeVectorStore"
    participant CB as "FastAPI (/internal/jobs)"

    User->>FE: Enter regeneration instruction & click Regenerate
    FE->>API: POST /api/maps/{map_id}/regenerate {instruction, detail_level}
    API->>DB: Check ownership, no active job, and seed_assets exists
    alt No prior seed_assets
        API-->>FE: 409 Conflict (Run generate first)
    end
    API->>DB: create_generation_job(job_type="regenerate_full")
    API->>Redis: enqueue_generation_job(GenerationRequest with regeneration_instruction)
    API-->>FE: 202 Accepted {job_id}

    Worker->>Pinecone: reconstruct_seed_from_namespace(namespace=map_id, source="uploaded_seed")
    alt No seed chunks in Pinecone
        Worker->>CB: POST /internal/jobs/{job_id}/fail (status="rejected")
        Note over DB: Existing nodes & edges remain untouched
    else Seed reconstructed
        Worker->>Worker: run_generation(is_regeneration=True, regeneration_instruction=...)
        alt Generation valid
            Worker->>CB: POST /internal/jobs/{job_id}/complete
            CB->>DB: replace_map_graph() -> DELETE old edges/nodes + INSERT new graph
            CB->>DB: UPDATE generation_jobs SET status='completed', progress_percent=100
        else Generation failed
            Worker->>CB: POST /internal/jobs/{job_id}/fail (status="failed")
            Note over DB: Previous nodes & edges preserved
        end
    end

    FE->>API: Poll job until completed -> GET /api/maps/{map_id}/graph
    API-->>FE: Updated nodes & edges
    FE-->>User: Render regenerated mind map
```

