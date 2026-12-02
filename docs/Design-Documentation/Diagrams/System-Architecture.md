# Overall System Architecture Diagram

> **Scope:** Complete integrated **MindWeave (IT314 Group 15 Mind Map Generator)** system architecture at the completion of Sprint 3 (including post-Sprint 3 audit hardening).
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Component Diagram](./Component-Diagram.md) | [Deployment Diagram](./Deployment-Diagram.md) | [Overall Class Diagram](./Overall-Class-Diagram.md)

---

## 1. High-Level Layered & Micro-Service Architecture

MindWeave implements an **asynchronous webhook-driven client-server + worker architecture** split across three primary runtime tiers (`frontend`, `backend`, `worker`) plus managed external data/AI services (`Supabase`, `Redis`, `Pinecone`, LLM/Search APIs, and `Export Converter`).

```mermaid
flowchart TB
    subgraph ClientLayer["Client & Edge Tier (Browser + Nginx Proxy)"]
        SPA["React 18 SPA (Vite + React Router v6)"]
        Canvas["MindMapCanvas (@xyflow/react v12)"]
        ChatUI["ChatSidebar + MemoryPage + AdminConsole"]
        Nginx["Nginx Reverse Proxy (Port 80 -> 5173)\nStatic SPA + /api/* & /auth/* Proxy\nBlocks /api/internal/* & /internal/* (404)"]
        SPA --> Canvas
        SPA --> ChatUI
        SPA -->|"HTTP/HTTPS + HttpOnly Cookies"| Nginx
    end

    subgraph BackendTier["Backend Tier (FastAPI + uvicorn, Port 8000)"]
        FastAPI["FastAPI Application (backend/app/main.py)\nCORSMiddleware + OpenAPI 3.1"]
        AuthMod["Auth & Security Module\nSupabase Auth PKCE + Local JWT/JWKS Cache\nrequire_active_profile & require_admin_role"]
        RateLimit["RedisRateLimiter\nLua Sliding Window + In-Memory NFR-07 Fallback"]
        MapRouter["Maps, Nodes, Edges, Snapshots & Export Routers\nOCC ETag/Version + GraphValidator + SVG Builder"]
        ChatMemRouter["Chat & Memory Routers\n/api/chat/*, /api/memories/*, /internal/memory*"]
        AdminRouter["Admin & Pipeline Config Router\n/api/admin/* + Dynamic Config CRUD + Audit Log"]
        InternalRouter["Internal Callback Router\n/internal/jobs/*, /internal/chat/*, /internal/config\nHMAC Job Token / X-Internal-Service-Key"]
        BackendSvc["MindMapBackendService & Layout Engine\nTop-Down Hierarchical Compute Layout"]
        AsyncPG["asyncpg Connection Pool (db/connection.py)\nTransactions + Row Locks (FOR UPDATE)"]

        FastAPI --> AuthMod
        FastAPI --> RateLimit
        FastAPI --> MapRouter
        FastAPI --> ChatMemRouter
        FastAPI --> AdminRouter
        FastAPI --> InternalRouter
        MapRouter --> BackendSvc
        BackendSvc --> AsyncPG
        ChatMemRouter --> AsyncPG
        AdminRouter --> AsyncPG
        InternalRouter --> AsyncPG
    end

    subgraph QueueTier["Message Broker & Cache Tier"]
        Redis["Redis 7 Alpine (Port 6379, AOF Persistence)\nARQ Task Queues + Tool Quota/Research Cache\nSliding-Window Rate Limit Sorted Sets"]
    end

    subgraph WorkerTier["LLM & Async Worker Tier (ARQ Worker, Static IP 172.29.171.2)"]
        ArqWorker["WorkerSettings (worker/settings.py)\ngenerate_mindmap, regenerate_node_task,\nchat_turn_task, delete_account_map_vectors"]
        DynCfg["DynamicConfigManager & PromptTemplateManager\n60s Hot-Reload Polling from /internal/config"]
        Extractors["ExtractorRegistry (PDF, Image OCR/VLM, DOCX, PPTX, TXT)\nZip-Bomb Office Guard + MIME Sniffer"]
        Budget["ContextBudgetManager\nModel-Aware Token Allocation & Pruning"]
        ResearchGraph["Research Subgraph & PolicyEnforcedTool\nArXiv, Semantic Scholar, Tavily, Wikipedia, SSRF WebReader\nToolQuotaLimiter + ResearchTimeBudget"]
        RAG["StructureAwareChunker + PineconeVectorStore\nDense FastEmbed/HF/CF + Sparse BM25 Hybrid Search"]
        GenGraph["LangGraph Generation & Branch Expansion\nbuild_generation_graph & build_regenerate_node_graph\nKahn Topological & BFS Validation"]
        ChatAgent["Chat Agent (run_chat_turn)\nIntent Classifier, QA, Small Talk, ActionProposal"]
        MemClient["MemoryClient & Extractor\nRetrieve Top-K + Fire-and-Forget Propose"]
        CbClient["JobCallbackClient\nPre-Flight check_status + Progress + Terminal Callback"]

        ArqWorker --> DynCfg
        ArqWorker --> Extractors
        ArqWorker --> Budget
        ArqWorker --> ResearchGraph
        ArqWorker --> RAG
        ArqWorker --> GenGraph
        ArqWorker --> ChatAgent
        ArqWorker --> MemClient
        ArqWorker --> CbClient
    end

    subgraph DataExtTier["Data Stores & External Services"]
        SupabasePG["Supabase PostgreSQL (Port 54322)\n17 Tables + 6 Admin Views + RLS Policies"]
        SupabaseAuth["Supabase Auth (GoTrue + Google OAuth PKCE)"]
        SupabaseStorage["Supabase Storage (seed-uploads Bucket\nSigned URLs & Map/User Cleanup)"]
        PineconeDB["Pinecone Serverless Index\nPer-Map Namespaces (map_{uuid})"]
        LLMProviders["LLM & VLM APIs\nGroq / OpenAI-Compatible (OpenRouter) / Gemini Vision / JevAI"]
        ExtSearch["External Research & Conversion APIs\nArXiv, Semantic Scholar, Tavily, Wikipedia, Export Converter (:3001)"]
        LangSmith["LangSmith Observability\ntrace_span Instrumentation"]
    end

    Nginx -->|"HTTP Proxy (/api/*, /auth/*, /me)"| FastAPI
    AuthMod <-->|"Auth & JWKS"| SupabaseAuth
    BackendSvc -->|"Signed Upload & Cleanup"| SupabaseStorage
    MapRouter -->|"PNG/PDF Rasterize (Optional)"| ExtSearch
    AsyncPG <-->|"SQL / TLS"| SupabasePG
    BackendSvc -->|"Enqueue ARQ Jobs"| Redis
    RateLimit <-->|"ZSET Lua Eval"| Redis
    Redis -->|"Dequeue ARQ Jobs"| ArqWorker
    DynCfg -->|"GET /internal/config"| InternalRouter
    CbClient -->|"GET/POST /internal/jobs/*"| InternalRouter
    MemClient -->|"GET/POST /internal/memory*"| InternalRouter
    ArqWorker -->|"Fetch Uploaded Seeds via Signed URL"| SupabaseStorage
    RAG <-->|"Hybrid Vector Upsert & Query"| PineconeDB
    GenGraph -->|"Structured JSON Calls"| LLMProviders
    ChatAgent -->|"QA & Proposal Calls"| LLMProviders
    Extractors -->|"Vision OCR Fallback"| LLMProviders
    ResearchGraph -->|"HTTPS + SSRF Guard"| ExtSearch
    ArqWorker -.->|"Async Traces"| LangSmith
```

---

## 2. Architectural Communication & Trust Boundaries

| Boundary | Origin -> Target | Protocol / Mechanism | Security / Isolation Control |
| :--- | :--- | :--- | :--- |
| **Public Edge** | Browser -> Nginx -> Backend (`8000`) | HTTP(S) JSON / Multipart | Nginx blocks `/internal/*` and `/api/internal/*` (`404`); `CORSMiddleware` allowlists frontend origins. |
| **User Authentication** | Frontend -> FastAPI Dependencies | Bearer JWT or `HttpOnly` `access_token` Cookie | `_try_local_jwt_verify` validates HS256 or RS256/ES256 JWKS with strict `iss`/`aud`/`role == 'authenticated'`; `require_active_profile` rejects suspended users (`403`). |
| **Admin RBAC** | Admin UI -> `/api/admin/*` | Bearer / Cookie + `require_admin_role` | Verifies `profiles.role == 'admin'` and logs sensitive mutations to `admin_audit_log`. |
| **Queue Dispatch** | Backend -> Redis (`6379`) -> Worker | ARQ msgpack/JSON over TCP | Worker runs on isolated Docker subnet `worker_config` (`172.29.171.2`) without direct PostgreSQL credentials (`DATABASE_URL` absent on worker). |
| **Worker -> Backend Callbacks** | ARQ Worker -> `/internal/jobs/*` & `/internal/chat/*` | HTTP JSON + Bearer Token | Per-job 256-bit random token stored as SHA-256 hash (`callback_token_hash`) on `generation_jobs` and verified via constant-time compare (`hmac.compare_digest`). |
| **Worker -> Service Endpoints** | ARQ Worker -> `/internal/memory*`, `/internal/config` | HTTP JSON + `X-Internal-Service-Key` | Constant-time `INTERNAL_SERVICE_KEY` verification plus `X-Internal-Job-ID` ownership binding against `generation_jobs` on memory endpoints. |
| **Outbound Web Tools** | Worker `WebPageReaderTool` -> Arbitrary URLs | HTTP/HTTPS | `validate_url_and_resolve_ip` blocks loopback, RFC1918 private, link-local (`169.254.169.254`), and IPv6 ULA targets, re-validates on redirects (max 5), and caps response at 5 MiB. |

