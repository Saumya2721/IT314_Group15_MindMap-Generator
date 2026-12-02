# Overall System Class Diagram

> **Scope:** Integrated object-oriented and data-contract class architecture across the **Backend API** (`backend/app/`) and **LLM & Worker Package** (`llm/mindmap_llm/`). React frontend functional components are excluded from OOP class notation and modeled in the [Component Diagram](./Component-Diagram.md).
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Sprint 1 Class Diagram](../../Sprint-Details/Sprint-1/Class-Diagram.md) | [Sprint 2 Class Diagram](../../Sprint-Details/Sprint-2/Class-Diagram.md) | [Sprint 3 Class Diagram](../../Sprint-Details/Sprint-3/Class-Diagram.md)

---

## 1. Backend Application, Contracts & Services Class Diagram

```mermaid
classDiagram
    class AppConfig {
        +str APP_NAME
        +str FRONTEND_URL
        +list~str~ ALLOWED_ORIGINS
        +str REDIS_URL
        +str BACKEND_INTERNAL_URL
        +str EXPORT_CONVERTER_URL
        +int GEN_RATE_LIMIT_PER_HOUR
        +int CHAT_RATE_LIMIT_PER_MINUTE
        +int MEMORY_PER_USER_LIMIT
        +str INTERNAL_SERVICE_KEY
    }

    class AuthService {
        +signup(email, password, name) dict
        +login(email, password) dict
        +get_google_auth_url(redirect_to) dict
        +exchange_code_for_session(code, code_verifier) dict
        +forgot_password(email, redirect_to) dict
        +reset_password(token, new_password) dict
        +refresh_session(refresh_token) dict
    }

    class MindMapBackendService {
        -Pool pool
        -MindMapGenerator generator
        -Any redis_pool
        +generate(map_id, user_id, topic, ideas, detail_level, context, existing_job_id) dict
        +regenerate_full(map_id, user_id, topic, ideas, detail_level) dict
        +regenerate_node(map_id, user_id, node_id, prompt, preserve_children) dict
        +batch_update_graph(map_id, user_id, updates, expected_version) dict
    }

    class MindMapGenerator {
        +generate(topic, ideas, detail_level, context) dict
    }

    class RedisRateLimiter {
        -Any redis
        -dict _mem_store
        +get_quota(category) tuple
        +is_allowed(key, limit, window_s) bool
        +check(key, category) void
        +check_in_memory(key, limit, window_s) bool
    }

    class ExportConversionAdapter {
        -str converter_url
        -float timeout_s
        +convert(svg_content, fmt, scale) bytes
    }

    class MemoryService {
        -Pool pool
        +build_context(map_id, user_id) MemoryContext
        +format_context_for_llm(context) str
        +handle_job_callback(payload) dict
        +get_summary(map_id) RollingSummary
    }

    class RollingSummarizer {
        +needs_summary(message_count) bool
        +build_summary_prompt(messages, previous) str
        +generate_summary(messages, previous) str
        +create_rolling_summary(conn, map_id) RollingSummary
    }

    class MemoryContextAssembler {
        +assemble(conn, map_id, user_id) MemoryContext
        +format_for_llm(context) str
    }

    class TokenBudgetManager {
        +get_available_for_history(max_tokens, summary) int
        +fits_in_budget(messages, budget) bool
        +trim_messages_to_budget(messages, budget) list
        +calculate_context_tokens(context) int
    }

    class PipelineConfig {
        +str provider
        +str model
        +dict hyperparameters
        +str prompt_version
        +dict prompt_templates
        +dict flags
        +int version
    }

    class PipelineConfigPatch {
        +str provider
        +str model
        +dict hyperparameters
        +str prompt_version
        +dict flags
        +normalize_case() PipelineConfigPatch
        +validate_patch() PipelineConfigPatch
    }

    class GenerationRequest {
        +UUID job_id
        +UUID map_id
        +UUID user_id
        +JobType job_type
        +str topic
        +str ideas
        +DetailLevel detail_level
        +MapPurpose purpose
        +list~FileRef~ files
        +str seed_url
        +BranchContext branch_context
        +int base_map_version
        +str callback_url
        +str callback_token
        +effective_branch_nodes() list
        +effective_ancestor_labels() list
    }

    class GenerationResult {
        +UUID job_id
        +UUID map_id
        +str status
        +list~NodeDraft~ nodes
        +list~EdgeDraft~ edges
        +list~SeedAssetDraft~ seed_assets
        +list~RejectedFile~ rejected_files
        +list~ToolCallLogEntry~ tool_calls
        +GenerationError error
        +int base_map_version
    }

    class ChatTurnRequest {
        +UUID job_id
        +UUID map_id
        +UUID user_id
        +str message
        +list~ChatMessage~ history
        +str summary
        +UUID selected_node_id
        +MapSnapshot map_snapshot
        +str callback_url
        +str callback_token
    }

    class ActionProposal {
        +str action_type
        +str description
        +GraphEditParameters parameters
        +UUID target_node_id
        +str prompt
    }

    class OptimisticConcurrencyError {
        +int expected_version
        +int actual_version
    }

    class GraphValidationError {
        +str detail
    }

    MindMapBackendService --> MindMapGenerator : fallback sync mode
    MindMapBackendService ..> GenerationRequest : enqueues to Redis ARQ
    MindMapBackendService ..> OptimisticConcurrencyError : raises on stale version
    MindMapBackendService ..> GraphValidationError : enforces DAG/tree rules
    MemoryService *-- MemoryContextAssembler
    MemoryService *-- TokenBudgetManager
    MemoryService *-- RollingSummarizer
    ExportConversionAdapter ..> AppConfig : reads EXPORT_CONVERTER_URL
    RedisRateLimiter ..> AppConfig : reads rate quotas
    PipelineConfigPatch ..> PipelineConfig : patches DB singleton
    ChatTurnRequest --> ActionProposal : yields via ChatTurnResult
    GenerationRequest --> GenerationResult : produces via callback
```

---

## 2. LLM, Worker, Research, Validation & Providers Class Diagram

```mermaid
classDiagram
    class WorkerSettings {
        +list functions
        +on_startup(ctx) void
        +on_shutdown(ctx) void
    }

    class DynamicConfigManager {
        -DynamicPipelineConfig _current_config
        -DynamicPipelineConfig _last_known_valid_config
        -PromptTemplateManager _prompt_manager
        +current_config() DynamicPipelineConfig
        +get_llm_provider() LLMProvider
        +load_initial() bool
        +refresh() bool
        +start_background_refresh(interval_s) void
        +stop_background_refresh() void
    }

    class PromptTemplateManager {
        -dict _versions
        -str _active_version
        +register_version(version, templates) void
        +set_active_version(version) void
        +get_template(key) str
        +render_template(key, kwargs) str
    }

    class ContextBudgetManager {
        +ProviderLimits limits
        +allocate(system_prompt, memories, seed_content, retrieved_chunks, history) BudgetedContext
    }

    class ProviderLimits {
        +int context_window
        +int max_output_tokens
        +int safety_margin
    }

    class ExtractorRegistry {
        -dict _extractors
        +register(ext, spec) void
        +get(mime_type, ext) ExtractorSpec
        +extract(data, mime_type, filename) str
        +aextract(data, mime_type, filename) str
    }

    class StructureAwareChunker {
        -int chunk_size
        -int overlap
        +chunk(text, root_title) list~TextChunk~
    }

    class PineconeVectorStore {
        +upsert_chunks(namespace, chunks, embeddings) void
        +query(namespace, query_vector, query_text, top_k) list~RetrievedChunkRecord~
        +fetch_all_for_source(namespace, source) list~RetrievedChunkRecord~
        +delete_namespace(namespace) void
    }

    class LLMProvider {
        <<abstract>>
        +name() str
        +supports_structured_output() bool
        +generate(messages, tools, response_format, temperature, max_tokens)* LLMResponse
    }

    class GroqProvider {
        +generate(messages, tools, response_format, temperature, max_tokens) LLMResponse
    }

    class OpenAIProvider {
        +generate(messages, tools, response_format, temperature, max_tokens) LLMResponse
    }

    class MockProvider {
        +set_responses(responses) void
        +generate(messages, tools, response_format, temperature, max_tokens) LLMResponse
    }

    class DecisionModel {
        <<abstract>>
        +name() str
        +health_check()* bool
        +classify(text, labels)* ClassifyResult
        +score(query, candidates)* ScoreResult
    }

    class SafeDecisionModel {
        -DecisionModel primary
        -DecisionModel fallback
        +classify(text, labels) ClassifyResult
        +score(query, candidates) ScoreResult
    }

    class EmbeddingProvider {
        <<abstract>>
        +dimension()* int
        +model_name()* str
        +embed(texts)* list~list~float~~
    }

    class Tool {
        <<abstract>>
        +spec()* ToolSpec
        +invoke(args)* ToolResult
    }

    class PolicyEnforcedTool {
        -Tool inner
        -ToolPolicy policy
        -ToolQuotaLimiter limiter
        -ResearchTimeBudget budget
        +invoke(args) ToolResult
    }

    class ResearchCache {
        +get(key) ResearchSource
        +set(key, value, ttl_s) void
    }

    class DraftMindMap {
        +list~_DraftNode~ nodes
        +list~_DraftEdge~ edges
        +_structure() DraftMindMap
    }

    class MemoryClient {
        +retrieve_user_memories(user_id, map_id, job_id) list~UserMemory~
        +propose_memory(payload, job_id) MemoryProposalResponse
        +aclose() void
    }

    class JobCallbackClient {
        +check_status(job_id) str
        +progress(job_id, percent) void
        +complete(job_id, result) void
        +fail(job_id, error) void
        +complete_chat(job_id, result) void
    }

    LLMProvider <|-- GroqProvider
    LLMProvider <|-- OpenAIProvider
    LLMProvider <|-- MockProvider

    DecisionModel <|-- JevDecisionModel
    DecisionModel <|-- SafeDecisionModel
    DecisionModel <|-- LLMBackedDecisionModel
    DecisionModel <|-- HeuristicDecisionModel

    EmbeddingProvider <|-- FastEmbedProvider
    EmbeddingProvider <|-- HuggingFaceEmbeddingProvider
    EmbeddingProvider <|-- CloudflareEmbeddingProvider

    Tool <|-- ArxivTool
    Tool <|-- ScholarTool
    Tool <|-- TavilyWebSearchTool
    Tool <|-- WebPageReaderTool
    Tool <|-- WikipediaTool
    Tool <|-- PolicyEnforcedTool
    PolicyEnforcedTool o-- Tool : wraps inner tool

    DynamicConfigManager *-- PromptTemplateManager
    DynamicConfigManager ..> LLMProvider : instantiates
    ContextBudgetManager --> ProviderLimits : sizes allocation
    WorkerSettings ..> DynamicConfigManager : initializes in on_startup
    WorkerSettings ..> ExtractorRegistry : normalizes seeds
    WorkerSettings ..> StructureAwareChunker : chunks text
    WorkerSettings ..> PineconeVectorStore : hybrid RAG
    WorkerSettings ..> PolicyEnforcedTool : bounded research
    WorkerSettings ..> ResearchCache : caches searches
    WorkerSettings ..> ContextBudgetManager : enforces token budget
    WorkerSettings ..> DraftMindMap : validates LLM output
    WorkerSettings ..> MemoryClient : retrieves & extracts LTM
    WorkerSettings ..> JobCallbackClient : reports lifecycle
```

