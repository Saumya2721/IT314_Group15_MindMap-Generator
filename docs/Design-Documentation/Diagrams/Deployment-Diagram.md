# System Deployment Diagram

> **Scope:** Containerized runtime topology, network isolation boundaries, volume mounts, port mappings, and external managed cloud integrations defined in `compose.yaml`, `backend/Dockerfile`, `llm/Dockerfile`, `frontend/Dockerfile`, `frontend/nginx.conf`, and `.github/workflows/ci.yml`.
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Overall System Architecture](./System-Architecture.md) | [Component Diagram](./Component-Diagram.md)

---

## 1. Docker Compose & Cloud Integration Deployment Topology

```mermaid
flowchart TB
    UserBrowser["Client Web Browser\nReact 18 SPA + @xyflow/react + html2canvas/jsPDF"]

    subgraph DockerHost["Docker Host / Local or Cloud VM (docker compose up --build)"]
        subgraph PublicBridge["Default Compose Bridge Network"]
            FrontendC["Container: frontend (nginx:alpine)\nPorts: 5173:80\nStatic Vite Dist + Nginx Reverse Proxy\nclient_max_body_size 160m\nBlocks /api/internal/* & /internal/* (404)"]
            BackendC["Container: backend (python:3.12-slim)\nCommand: uvicorn app.main:app\nPorts: 127.0.0.1:8000:8000\nHost Alias: host.docker.internal -> host-gateway\nDNS/DB Access + Supabase + Redis Client"]
            RedisC["Container: redis (redis:7-alpine)\nCommand: redis-server --appendonly yes\nExpose: 6379\nVolume: redis_data:/data\nHealthcheck: redis-cli ping"]
        end

        subgraph InternalNet["Isolated Bridge Subnet: worker_config (172.29.171.0/29)"]
            WorkerC["Container: worker (python:3.12-slim)\nStatic IP: 172.29.171.2\nCommand: arq mindmap_llm.worker.settings.WorkerSettings\nSystem Deps: tesseract-ocr, poppler-utils\nEnv Omit: No DATABASE_URL / SUPABASE_SERVICE_ROLE_KEY"]
        end

        ExportC["Optional Sidecar: export-converter\nHTTP POST :3001/convert\n(EXPORT_CONVERTER_URL)"]
    end

    subgraph HostSupabase["Supabase Stack (Local CLI :54321/:54322 or Managed Supabase Cloud)"]
        SupaKong["Supabase API Gateway & GoTrue Auth (:54321)\nOAuth2 PKCE + JWKS + Signed Storage URLs"]
        SupaPG["Supabase PostgreSQL (:54322)\n17 Public Tables + 6 Admin Views + RLS"]
        SupaBucket["Supabase Storage Bucket: seed-uploads"]
    end

    subgraph ExternalSaaS["External Managed APIs & AI Providers"]
        PineconeCloud["Pinecone Serverless Vector DB\nPer-Map Namespace Isolation"]
        LLMCloud["LLM / VLM Inference APIs\nGroq / OpenRouter / Google Gemini / JevAI"]
        SearchAPIs["Research & Knowledge APIs\nArXiv, Semantic Scholar, Tavily, Wikipedia, Web Hosts"]
        LangSmithCloud["LangSmith Observability API\nAsync Span & Token Telemetry"]
    end

    UserBrowser -->|"HTTP :5173"| FrontendC
    FrontendC -->|"proxy_pass http://backend:8000\n(/api/*, /auth/*, /me)"| BackendC
    BackendC -->|"TCP :6379 (ARQ Enqueue + Lua Rate Limit)"| RedisC
    WorkerC <-->|"TCP :6379 (ARQ Dequeue + Research Cache + Quota)"| RedisC
    WorkerC -->|"HTTP http://backend:8000/internal/*\n(HMAC Callback + X-Internal-Service-Key)"| BackendC
    BackendC -->|"asyncpg PostgreSQL"| SupaPG
    BackendC -->|"HTTPS/HTTP Auth & Storage"| SupaKong
    SupaKong --> SupaBucket
    BackendC -.->|"Optional Server PNG/PDF Rasterize"| ExportC
    WorkerC -->|"Signed URL HTTPS Download Only"| SupaBucket
    WorkerC <-->|"HTTPS Vector Upsert / Query / Delete"| PineconeCloud
    WorkerC -->|"HTTPS Chat/JSON/Vision Completion"| LLMCloud
    WorkerC -->|"HTTPS + SSRF-Validated HTTP"| SearchAPIs
    WorkerC -.->|"Async Telemetry"| LangSmithCloud
```

---

## 2. Deployment & CI/CD Pipeline Summary

| Node / Environment | Build Artifact / Runtime | Exposed Ports & Volumes | CI/CD Checks (`.github/workflows/ci.yml`) |
| :--- | :--- | :--- | :--- |
| **`frontend`** | Multi-stage Node 20 -> Nginx Alpine (`frontend/Dockerfile`) | Host `5173` -> Container `80` (`proxy_read_timeout 310s`) | `prettier --check`, `eslint src`, `vitest run`, `vite build` |
| **`backend`** | Python 3.12 (`backend/Dockerfile`) running `uvicorn app.main:app` | `127.0.0.1:8000:8000` | `ruff check`, `mypy`, `pytest` (unit + integration + security regression suites) |
| **`worker`** | Python 3.12 (`llm/Dockerfile`) with `tesseract-ocr` + ARQ CLI | No public ports; static IP `172.29.171.2` on `worker_config` subnet | `ruff check`, `mypy`, `pytest` (research, validation, budget, memory, worker suites) |
| **`redis`** | Official `redis:7-alpine` image | Internal port `6379`, persistent named volume `redis_data` | Healthcheck `redis-cli ping` before dependent services start |
| **`Supabase`** | Hosted Cloud or Local Supabase CLI (`supabase start`) | `host.docker.internal:54321` (API) & `:54322` (PostgreSQL) | `supabase/migrations/*.sql` sequential schema migrations |

