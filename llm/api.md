# api.md — Integrating the LLM Worker into the Backend

Audience: The backend engineering team (FastAPI + Supabase).  
Companion doc: [`llm.md`](./llm.md) explains how the worker functions internally.

---

## 1. Architecture Overview

The LLM module (`mindmap_llm`) is an **asynchronous ARQ background worker** decoupled from PostgreSQL and Supabase:
- **No Database Connection**: The worker does not touch PostgreSQL, has no `asyncpg` dependency, and holds no database credentials.
- **Backend Owns Persistence & Auth**: The FastAPI backend owns PostgreSQL, user authentication, and Supabase Row Level Security (RLS).
- **Communication Contract**:
  1. **Inbound**: Backend enqueues typed payloads (`GenerationRequest`, `ChatTurnRequest`, or `[map_id, ...]` for vector cleanup) over Redis/ARQ.
  2. **File Transfer**: Backend passes short-lived signed Storage URLs (`FileRef`). Worker downloads raw bytes over HTTPS.
  3. **Outbound Callbacks**: Worker invokes internal HTTP callbacks (`/internal/jobs/{id}/*`, `/internal/chat/{id}/complete`) authenticated with a per-job Bearer token (`callback_token`), plus `/internal/memory/*` and `/internal/config` authenticated with `X-Internal-Service-Key`.
- **Vector Isolation**: Per-map Pinecone namespaces (`namespace=str(map_id)`).

```text
[React Frontend Client]
       │  (1) Multipart upload / seed_url / chat / branch regen via FastAPI
       ▼
[FastAPI Backend] ── owns Postgres, enforces JWT/RLS ─────────────────────────┐
       │ (2) Generates signed URLs for files                                   │
       │ (3) Enqueues ARQ task to Redis                                        │
       ▼                                                                       │
[ARQ Worker] (this codebase)                              [HTTP Callbacks]     │
       │  Tasks: generate_mindmap, regenerate_node_task,  (Progress/Complete/  │
       │         chat_turn_task, delete_account_map_vectors Fail/Memory/Config)│
       ├─► Pulls job from Redis Queue                                          │
       ├─► Downloads file bytes from signed Storage URLs                       │
       ├─► Extracts text (PDF, DOCX, PPTX, Vision OCR, Web URL)                │
       ├─► Embeds & upserts to Pinecone (namespace = map_id)                   │
       ├─► Executes LangGraph pipeline / Research subgraph / Chat turn         │
       └─► Sends validated drafts, chat replies, or memory proposals ──────────┘
```

---

## 2. Inbound Contract: ARQ Tasks & Redis Payloads

All wire schemas are defined in [`mindmap_llm/contracts/models.py`](./mindmap_llm/contracts/models.py) and mirrored in `backend/app/contracts/models.py`.

### 2.1 Registered ARQ Worker Tasks (`WorkerSettings.functions`)

| Task Name | Payload | Triggered By |
| --- | --- | --- |
| `generate_mindmap` | `GenerationRequest` dict | `POST /api/maps/{id}/generate` (`job_type="generate"`), `POST /api/maps/{id}/regenerate` (`job_type="regenerate_full"`) |
| `regenerate_node_task` | `GenerationRequest` dict | `POST /api/maps/{id}/nodes/{node_id}/regenerate` (`job_type="regenerate_node"`) |
| `chat_turn_task` | `ChatTurnRequest` dict | `POST /api/chat/messages` (`job_type="chat_turn"`) |
| `replay_terminal_callback` | `{url, payload, token, attempt}` | Internal durable retry queue on transient callback failures |
| `delete_account_map_vectors` | `list[str]` of `map_id`s | `DELETE /api/maps/{id}` and `DELETE /api/admin/users/{user_id}` |

*`WorkerSettings.allow_abort_jobs = True` is enabled so backend cancellation (`POST /api/maps/{id}/jobs/{job_id}/cancel`) can abort running ARQ tasks.*

### 2.2 `GenerationRequest` Schema

```jsonc
{
  "user_id": "a1b2c3d4-...",
  "job_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "map_id": "c3d4e5f6-a7b8-9012-cdef-1234567890ab",
  "job_type": "generate",                           // "generate" | "regenerate_full" | "regenerate_node" | "chat_turn"

  // Fresh generation (US-03)
  "topic": "Quantum Computing",                     // string | null
  "ideas": "Qubits, Superposition, Entanglement",   // string | null
  "files": [
    {
      "file_name": "quantum_intro.pdf",
      "mime_type": "application/pdf",
      "url": "https://<project>.supabase.co/storage/v1/object/sign/seed-assets/...",
      "storage_key": "user_123/map_456/job_789/0_quantum_intro.pdf"
    }
  ],
  "seed_url": "https://example.com/article",        // SSRF-validated public HTTP(S) URL | null
  "purpose": "general",                             // "general" | "study" | "research"
  "seed_has_files": true,

  // Full regeneration (US-04) — seed reconstructed from Pinecone automatically
  "regeneration_instruction": null,

  // Node-level regeneration (US-06 / S2-BE2)
  "target_node_id": null,
  "selected_node": null,
  "comment": null,
  "instruction": null,
  "ancestor_labels": [],
  "branch_context": {
    "nodes": [],
    "branch_nodes": [],
    "edges": [],
    "branch_edges": [],
    "target_node_id": null,
    "target_node_label": null,
    "target_node_description": null,
    "descendant_ids": [],
    "preserved_descendant_ids": [],
    "ancestor_labels": [],
    "parent_edge": null,
    "parent_edges": []
  },
  "expected_map_version": null,
  "expected_node_version": null,

  // Optional detail level & short-term memory context
  "detail_level": null,                             // "overview" | "balanced" | "detailed" | null
  "memory_context": null,                           // rolling summary + recent turns

  // Per-job internal callback security
  "callback_base_url": "http://localhost:8000",
  "callback_token": "job-scoped-secret-token"
}
```

### 2.3 `ChatTurnRequest` Schema

```jsonc
{
  "job_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "map_id": "c3d4e5f6-a7b8-9012-cdef-1234567890ab",
  "job_type": "chat_turn",
  "message": "Explain the entanglement branch and add two examples",
  "thread_id": "d4e5f6a7-...",
  "target_node_id": "e0b9c51a-...",
  "selected_node": null,
  "history": [{ "role": "user", "content": "..." }],
  "summary": "Prior rolling summary...",
  "rolling_summary": "Prior rolling summary...",
  "map_snapshot": { "map_id": "...", "nodes": [], "edges": [] },
  "context_window": [],
  "memory_context": null,
  "callback_base_url": "http://localhost:8000",
  "callback_token": "job-scoped-secret-token"
}
```

---

## 3. Outbound Contract: Backend Callback & Internal Endpoints

Job callbacks authenticate with `Authorization: Bearer <callback_token>`.

### 3.1 Pre-Flight Check: `GET /internal/jobs/{job_id}`
Called by the worker before starting generation to verify the job has not already terminated or been cancelled:
```json
{
  "id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "status": "pending",
  "owner_id": "...",
  "already_terminal": false,
  "receipt_id": null
}
```
If `already_terminal` is `true`, the worker exits early without wasting LLM tokens.

### 3.2 Progress Notification: `POST /internal/jobs/{job_id}/progress`
- **Payload**: `{ "progress_percent": 40 }` (clamped to `0..99`).
- **Milestones**: `10` (Ingest), `20` (Routing), `40` (Retrieval/Research), `70` (LLM synthesis), `85` (Validation).
- **Termination Guard**: Returns `409 Conflict` if the job is already `completed`, `failed`, or `rejected`. `JobCallbackClient.progress()` raises `JobTerminatedError` on both `404` and `409` so cancelled jobs stop immediately.

### 3.3 Job Completion: `POST /internal/jobs/{job_id}/complete`
- **Payload (`GenerationResult`)**: Includes `job_id`, `map_id`, `status: "completed"`, `resolved_detail_level`, `nodes` (`NodeDraft[]`), `edges` (`EdgeDraft[]`), `seed_assets` (`SeedAssetDraft[]`), `rejected_files`, `tool_call_log`, `quality_warnings`, `research_warnings`, `expected_map_version`, and `expected_node_version`.
- **Backend Actions**: Computes deterministic Top-to-Bottom tree layout (`compute_layout` / `compute_branch_layout`), verifies OCC version constraints (`expected_map_version` / `expected_node_version`), reconciles `node_type == 'root'`, atomically persists nodes/edges/seed assets, updates `generation_jobs` to `completed` (`100%`), and appends an assistant summary message.

### 3.4 Job Failure / Rejection: `POST /internal/jobs/{job_id}/fail`
- **Payload**: `GenerationResult` with `status: "failed" | "rejected"` and `error: { stage, error_type, message, retryable }`.
- **Lifecycle Enforcement**: Backend honors `chk_generation_job_lifecycle` (`rejected` with `progress_percent = 0` only when `started_at IS NULL`; otherwise `failed` with `progress_percent <= 99`).

### 3.5 Chat Turn Completion: `POST /internal/chat/{job_id}/complete`
- **Payload (`ChatCompleteCallback`)**:
  - `map_id`, `job_id`, `assistant_message`, `summary`, `action_proposal` (`ActionProposal` dict with `action_type`, `target_node_ids`, `target_node_id`, `parameters`, `explanation`), `cited_node_ids`, `source_refs`, `status` (`completed` | `failed`), `error`.
- **Backend Actions**: Persists assistant message + metadata/proposal, updates rolling thread summary if changed, and marks `chat_turn` job terminal.

### 3.6 Long-Term Memory & Dynamic Config Endpoints
- **`GET /internal/memory?user_id=...&map_id=...&limit=50`**: Authenticated via `X-Internal-Service-Key`, `X-Internal-Job-ID`, and job `Authorization: Bearer <callback_token>`. Retrieves active user + map memories for prompt injection (`<= 10%` token budget).
- **`POST /internal/memory/propose`**: Same dual auth. Validates `MemoryProposeRequest` (`user_id`, `map_id`, `kind`, `memory_type`, `content`, `importance`), checks rate limits, runs exact + Jaccard (`>= 0.80`) deduplication, and stores up to `MEMORY_PER_USER_LIMIT` (default `500`) rows.
- **`GET /internal/config`**: Authenticated via `X-Internal-Service-Key` (`PIPELINE_CONFIG_SERVICE_KEY` or `INTERNAL_SERVICE_KEY`). Returns active non-secret `flags`, `llm` provider/model/hyperparameters, and `prompts` version/templates for `DynamicConfigManager`.
