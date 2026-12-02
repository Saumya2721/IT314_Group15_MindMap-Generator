# Sprint 1 — Class Diagram

**Historical Baseline:** Repository state at end of Sprint 1 (`a83a8c0`, 2026-11-03).  
**Related Docs:** [Sprint 1 Overview](./Sprint-1-Overview.md) · [Sprint 1 Sequence Diagrams](./Sequence-Diagrams.md)

This class diagram captures the actual domain models, wire contracts, backend services, LLM orchestration abstractions, providers, and frontend service/context units implemented by the end of Sprint 1.

> **Historical Accuracy Note:** In Sprint 1 (`a83a8c0`), `compute_layout` in `backend/app/services/generator.py` used a radial distribution around `(450, 300)`, `JobType` had no `CHAT_TURN`, `SeedAssetType` supported only `pdf`, `image`, and `text`, and `POST /api/maps/{map_id}/nodes/{node_id}/regenerate` returned `501 Not Implemented`.

```mermaid
classDiagram
    direction TB

    namespace Backend_Core_And_Services {
        class AuthService {
            +signup(email, password, name) dict
            +login(email, password) dict
            +get_google_auth_url(redirect_to) str
            +exchange_code_for_session(code) dict
            +forgot_password(email, redirect_to) dict
            +reset_password(token, new_password) dict
            +refresh_session(refresh_token) dict
        }

        class MindMapBackendService {
            -pool: asyncpg.Pool
            -generator: MindMapGenerator
            +generate(map_id, user_id, ...) dict
            +regenerate_full(map_id, user_id, ...) dict
        }

        class MindMapGenerator {
            +llm: LLMProvider
            +max_tokens: int
            +max_retries: int
            +generate(topic, ideas, detail_level, context, regeneration_instruction) dict
        }

        class RateLimiter {
            +check(user_id) void
        }
    }

    namespace Backend_DB_Models {
        class GenerationJob {
            +id: UUID
            +map_id: UUID
            +triggered_by_message_id: UUID
            +job_type: JobType
            +target_node_id: UUID
            +status: JobStatus
            +progress_percent: int
            +error_message: str
            +created_at: datetime
            +started_at: datetime
            +completed_at: datetime
            +callback_token_hash: str
        }

        class SeedAsset {
            +id: UUID
            +generation_job_id: UUID
            +asset_type: SeedAssetType
            +file_name: str
            +storage_key: str
            +mime_type: str
            +content_text: str
            +file_size_bytes: int
            +checksum_sha256: str
        }

        class NodeRecord {
            +id: UUID
            +map_id: UUID
            +label: str
            +description: str
            +pos_x: float
            +pos_y: float
            +background_color: str
            +text_color: str
            +node_type: str
            +source_job_id: UUID
            +node_data: dict
        }

        class EdgeRecord {
            +id: UUID
            +map_id: UUID
            +source_node_id: UUID
            +target_node_id: UUID
            +label: str
            +edge_data: dict
        }

        class EmbeddingRecord {
            +id: UUID
            +generation_job_id: UUID
            +map_id: UUID
            +chunk_text: str
            +embedding_model: str
            +source: EmbeddingSource
            +pinecone_vector_id: str
            +source_title: str
            +source_url: str
        }
    }

    namespace Wire_Contracts {
        class FileRef {
            +file_name: str
            +mime_type: str
            +url: str
            +storage_key: str
        }

        class GenerationRequest {
            +job_id: UUID
            +map_id: UUID
            +job_type: JobType
            +topic: str
            +ideas: str
            +files: list~FileRef~
            +regeneration_instruction: str
            +detail_level: DetailLevel
            +callback_base_url: str
            +callback_token: str
        }

        class GenerationResult {
            +job_id: UUID
            +map_id: UUID
            +status: str
            +resolved_detail_level: DetailLevel
            +nodes: list~NodeDraft~
            +edges: list~EdgeDraft~
            +seed_assets: list~SeedAssetDraft~
            +rejected_files: list~RejectedFile~
            +tool_call_log: list~ToolCallLogEntry~
            +error: GenerationError
        }

        class NodeDraft {
            +id: UUID
            +label: str
            +description: str
            +node_type: str
            +background_color: str
            +text_color: str
        }

        class EdgeDraft {
            +id: UUID
            +source_node_id: UUID
            +target_node_id: UUID
            +label: str
        }
    }

    namespace LLM_Worker_And_Orchestration {
        class GenerationDeps {
            +llm: LLMProvider
            +decision_model: DecisionModel
            +embedding_provider: EmbeddingProvider
            +vector_store: PineconeVectorStore
            +tools: dict~str, Tool~
            +settings: Settings
            +callback: JobCallbackClient
        }

        class GenerationState {
            <<TypedDict>>
            +job_id: UUID
            +map_id: UUID
            +namespace: str
            +seed_text: str
            +detail_level: DetailLevel
            +regeneration_instruction: str
            +is_regeneration: bool
            +resolved_detail_level: DetailLevel
            +routing_decision: dict
            +retrieved_chunks: list~RetrievedChunk~
            +draft_payload: dict
            +validation_errors: list~str~
            +retry_count: int
            +nodes: list~NodeDraft~
            +edges: list~EdgeDraft~
            +status: str
        }

        class JobCallbackClient {
            -job_id: UUID
            -client: httpx.AsyncClient
            -terminal_sent: bool
            +check_status() dict
            +progress(percent) void
            +complete(result) dict
            +fail(result) dict
            +aclose() void
        }

        class DraftMindMap {
            +nodes: list~_DraftNode~
            +edges: list~_DraftEdge~
            +_structure() DraftMindMap
        }

        class SeedSubmission {
            +topic: str
            +ideas: str
            +files: list~UploadedFile~
        }

        class NormalizedSeed {
            +combined_text: str
            +seed_assets: list~SeedAssetDraft~
            +rejected_files: list
        }
    }

    namespace LLM_Providers_And_Tools {
        class LLMProvider {
            <<abstract>>
            +name: str
            +generate(messages, system, max_tokens, temperature) LLMResponse
        }

        class GroqProvider {
            +generate(messages, system, max_tokens, temperature) LLMResponse
        }

        class DecisionModel {
            <<abstract>>
            +name: str
            +health_check() bool
            +classify(state, question, labels) ClassifyResult
            +score(state, question, items) ScoreResult
        }

        class JevDecisionModel {
            +classify(state, question, labels) ClassifyResult
            +score(state, question, items) ScoreResult
        }

        class SafeDecisionModel {
            -primary: DecisionModel
            -fallback: DecisionModel
            +classify(state, question, labels) ClassifyResult
            +score(state, question, items) ScoreResult
        }

        class EmbeddingProvider {
            <<abstract>>
            +dimension: int
            +model_name: str
            +embed(texts) list~list~float~~
        }

        class FastEmbedProvider {
            +embed(texts) list~list~float~~
        }

        class HuggingFaceEmbeddingProvider {
            +embed(texts) list~list~float~~
        }

        class PineconeVectorStore {
            +upsert_chunks(namespace, chunks) void
            +query(namespace, query_vector, query_text, top_k) list
            +fetch_all_for_source(namespace, source, dimension) list
        }

        class Tool {
            <<abstract>>
            +spec: ToolSpec
            +invoke(query) list~ToolResult~
        }

        class TavilyWebSearchTool {
            +invoke(query) list~ToolResult~
        }

        class ArxivTool {
            +invoke(query) list~ToolResult~
        }
    }

    MindMapBackendService o-- MindMapGenerator : optional in-process fallback
    MindMapGenerator --> LLMProvider : invokes
    GenerationRequest *-- FileRef : contains
    GenerationResult *-- NodeDraft : contains
    GenerationResult *-- EdgeDraft : contains
    GenerationJob "1" --> "0..*" SeedAsset : inputs
    GenerationJob "1" --> "0..*" NodeRecord : generates
    GenerationJob "1" --> "0..*" EmbeddingRecord : creates
    NodeRecord "1" --> "0..*" EdgeRecord : connects

    GenerationDeps --> LLMProvider : uses
    GenerationDeps --> DecisionModel : uses
    GenerationDeps --> EmbeddingProvider : uses
    GenerationDeps --> PineconeVectorStore : uses
    GenerationDeps --> Tool : uses
    GenerationDeps --> JobCallbackClient : reports via
    JobCallbackClient ..> GenerationResult : serializes

    LLMProvider <|-- GroqProvider
    DecisionModel <|-- JevDecisionModel
    DecisionModel <|-- SafeDecisionModel
    SafeDecisionModel o-- DecisionModel : wraps primary & fallback
    EmbeddingProvider <|-- FastEmbedProvider
    EmbeddingProvider <|-- HuggingFaceEmbeddingProvider
    Tool <|-- TavilyWebSearchTool
    Tool <|-- ArxivTool
    SeedSubmission ..> NormalizedSeed : normalize_seed()
```

---

## Class & Module Responsibility Summary (Sprint 1)

| Group | Key Classes | Sprint 1 Responsibility |
|---|---|---|
| **Backend Auth & Maps** | `AuthService`, `MindMapBackendService`, `MindMapGenerator`, `RateLimiter` | Supabase GoTrue auth + cookie/JWT management; map CRUD, upload validation, ARQ dispatch, and in-process fallback. |
| **Backend DB Records** | `GenerationJob`, `SeedAsset`, `NodeRecord`, `EdgeRecord`, `EmbeddingRecord` | Mirror PostgreSQL tables (`generation_jobs`, `seed_assets`, `nodes`, `edges`, `embeddings`) via `asyncpg` repository functions. |
| **Wire Contracts** | `GenerationRequest`, `FileRef`, `GenerationResult`, `NodeDraft`, `EdgeDraft` | Pydantic schemas shared across the Redis ARQ queue and `/internal/jobs/{job_id}/*` callback boundary. |
| **LLM Orchestration** | `GenerationDeps`, `GenerationState`, `JobCallbackClient`, `DraftMindMap` | LangGraph 7-node pipeline (`ingest` -> `classify_routing` -> `retrieve` -> `generate` -> `validate` -> `finalize_*`), schema validation (`DR-01`–`DR-04`), and single-shot terminal HTTP callbacks. |
| **Providers, RAG & Tools** | `GroqProvider`, `JevDecisionModel`, `SafeDecisionModel`, `FastEmbedProvider`, `HuggingFaceEmbeddingProvider`, `PineconeVectorStore`, `TavilyWebSearchTool`, `ArxivTool` | Pluggable inference, hybrid dense+sparse Pinecone RAG retrieval, and optional web/academic search enrichment. |

