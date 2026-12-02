# Sprint 3 — Class Diagram

**Historical Baseline:** Final integrated Sprint 3 & audit-hardened codebase (`fix/sprint3-audit-hardening`).  
**Related Docs:** [Sprint 3 Overview](./Sprint-3-Overview.md) · [Sprint 3 Sequence Diagrams](./Sequence-Diagrams.md)

This diagram models the new architectural subsystems introduced in Sprint 3 across Admin/RBAC, Dynamic Configuration, Long-Term Memory, Token Budgeting, Bounded Research, Tool Policies, Extensible Ingestion, Providers, and Frontend Admin/Memory views.

```mermaid
classDiagram
    direction TB

    namespace Backend_Security_Config_And_RateLimit {
        class RedisRateLimiter {
            -quotas: dict
            -local_hits: dict
            +get_quota(api) tuple
            +is_allowed(key, api, redis, max_calls, window_s) tuple
            +check(key, api, redis, max_calls, window_s) void
            +check_in_memory(key, api, max_calls, window_s) void
        }

        class PipelineConfig {
            +enable_two_pass: bool
            +research_engine: str
            +image_extractor: str
            +prompt_template_version: str
            +llm_provider: str
            +llm_model: str
            +temperature: float
            +max_output_tokens: int
            +langsmith_tracing: bool
        }

        class PipelineConfigPatch {
            +enable_two_pass: bool
            +research_engine: str
            +image_extractor: str
            +prompt_template_version: str
            +llm_provider: str
            +llm_model: str
            +temperature: float
            +max_output_tokens: int
            +langsmith_tracing: bool
            +normalize_case(data) dict
            +validate_patch() PipelineConfigPatch
        }

        class MemoryProposeRequest {
            +user_id: UUID
            +map_id: UUID
            +kind: str
            +memory_type: str
            +content: str
            +importance: float
        }

        class MemoryProposeResponse {
            +stored: bool
            +reason: str
            +id: UUID
        }

        class GDPRExportResponse {
            +user_id: UUID
            +exported_at: str
            +total_memories: int
            +memories: list~dict~
            +notice: str
        }
    }

    namespace LLM_DynamicConfig_And_Budget {
        class DynamicConfigManager {
            -current_config: DynamicPipelineConfig
            -last_known_valid_config: DynamicPipelineConfig
            -prompt_manager: PromptTemplateManager
            -current_provider: LLMProvider
            +get_config() DynamicPipelineConfig
            +get_llm_provider() LLMProvider
            +fetch_remote_config() dict
            +apply_config(raw_data) bool
            +load_initial() bool
            +refresh() bool
            +start_background_refresh() void
            +stop_background_refresh() void
        }

        class PromptTemplateManager {
            +active_version: str
            +register_version(version, templates) void
            +set_active_version(version) void
            +load_config(prompts_cfg) void
            +get_template(key) str
            +render_template(key, **vars) str
        }

        class DynamicPipelineConfig {
            +version: str
            +llm: LLMProviderConfig
            +prompts: PromptTemplatesConfig
            +flags: PipelineFlags
            +refresh_interval_s: int
        }

        class ContextBudgetManager {
            +max_output_tokens: int
            +input_limit: int
            +active_history_window: int
            +allocate(system_prompt, seed, rag_chunks, render, memories, history, external_payloads) BudgetedContext
        }

        class BudgetedContext {
            +seed: str
            +rag_chunks: list~RetrievedChunk~
            +memories: list~str~
            +history: list~str~
            +external_payloads: list~str~
            +max_output_tokens: int
            +input_limit: int
            +breakdown: dict
            +pruned: list~str~
        }

        class ProviderLimits {
            +context_window: int
            +input_ceiling: int
            +output_ceiling: int
        }
    }

    namespace LLM_LongTerm_Memory {
        class MemoryClient {
            -base_url: str
            -token: str
            -job_id: UUID
            +retrieve_user_memories(user_id, map_id, limit) list~UserMemory~
            +propose_memory(payload) MemoryProposalResponse
            +aclose() void
        }

        class UserMemory {
            +id: UUID
            +user_id: UUID
            +map_id: UUID
            +kind: str
            +memory_type: str
            +content: str
            +importance: float
            +is_active: bool
        }

        class ProposedMemory {
            +kind: str
            +content: str
            +importance: float
            +scope: str
        }
    }

    namespace LLM_Research_And_ToolPolicy {
        class PolicyEnforcedTool {
            -tool: Tool
            +policy: ToolPolicy
            -limiter: ToolQuotaLimiter
            +spec: ToolSpec
            +invoke(user_id, budget) list~ToolResult~
        }

        class ToolPolicy {
            +name: str
            +enabled: bool
            +timeout_s: float
            +quota_calls: int
            +quota_window_s: int
        }

        class ToolQuotaLimiter {
            -redis: Any
            -local_hits: dict
            +check_and_consume(user_key, tool_name, max_calls, window_s) bool
        }

        class ResearchTimeBudget {
            +budget_s: float
            +elapsed_s: float
            +remaining_s: float
            +is_expired() bool
            +check() void
        }

        class ResearchCache {
            -ttl_s: int
            +set_redis(redis) void
            +get(tool_name, query, user_id) list~ResearchSource~
            +set(tool_name, query, sources, user_id) void
        }

        class ResearchSource {
            +content: str
            +source_title: str
            +source_url: str
            +tool: str
            +doi: str
            +authors: list~str~
        }

        class ResearchInvocationGuard {
            +max_invocations: int
            +invocations: int
            +can_invoke() bool
            +record_invocation() void
        }

        class WikipediaTool {
            +invoke(query) list~ToolResult~
        }

        class ScholarTool {
            +invoke(query) list~ToolResult~
        }

        class WebPageReaderTool {
            +invoke(url) list~ToolResult~
        }
    }

    namespace LLM_Ingestion_Providers_And_Callback {
        class ExtractorRegistry {
            +register(spec) void
            +get(mime_or_ext) ExtractorSpec
            +is_supported(mime_or_ext) bool
            +extract(data, mime_type, file_name) str
            +aextract(data, mime_type, file_name) str
        }

        class ExtractorSpec {
            +mime_types: tuple
            +extensions: tuple
            +max_size_bytes: int
            +handler: Callable
            +fallback_handler: Callable
        }

        class OpenAIProvider {
            +generate(messages, system, max_tokens, temperature) LLMResponse
        }

        class MockProvider {
            +set_responses(responses) void
            +generate(messages, system, max_tokens, temperature) LLMResponse
        }

        class CloudflareEmbeddingProvider {
            +dimension: int
            +model_name: str
            +embed(texts) list~list~float~~
        }

        class JobTerminatedError {
            <<Exception>>
        }
    }

    DynamicConfigManager *-- PromptTemplateManager
    DynamicConfigManager --> DynamicPipelineConfig : validates
    DynamicConfigManager --> LLMProvider : rebuilds
    ContextBudgetManager ..> BudgetedContext : allocates
    ContextBudgetManager ..> ProviderLimits : derives from

    MemoryClient ..> UserMemory : retrieves
    MemoryClient ..> ProposedMemory : proposes

    Tool <|-- PolicyEnforcedTool
    Tool <|-- WikipediaTool
    Tool <|-- ScholarTool
    Tool <|-- WebPageReaderTool
    PolicyEnforcedTool o-- Tool : wraps
    PolicyEnforcedTool *-- ToolPolicy
    PolicyEnforcedTool --> ToolQuotaLimiter : checks quota
    PolicyEnforcedTool ..> ResearchTimeBudget : enforces
    ResearchCache ..> ResearchSource : caches

    ExtractorRegistry *-- ExtractorSpec
    LLMProvider <|-- OpenAIProvider
    LLMProvider <|-- MockProvider
    EmbeddingProvider <|-- CloudflareEmbeddingProvider
    CallbackAlreadySent <|-- JobTerminatedError
```

