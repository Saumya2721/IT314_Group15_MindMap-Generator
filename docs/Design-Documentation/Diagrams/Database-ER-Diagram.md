# Database Entity-Relationship (ER) Diagram

> **Scope:** Complete PostgreSQL / Supabase relational schema across all 17 `public` tables, `auth.users`, and `storage.objects` verified in `supabase/migrations/*.sql` (extending the older [er_diagram.mmd](../../database_er_diagram/er_diagram.mmd) with Sprint 2/3 snapshots, memories, audit logs, dynamic `pipeline_config`, `account_deletion_requests`, and `pending_vector_cleanups`).
>
> **Note on Legacy Table:** Migration `20261114000100` created `public.map_comment_collaborators`, while multi-user collaboration (`FR-20`–`FR-25`) was descoped in Sprint 3 in favor of single-owner enforcement (`assert_map_owner`).
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Original ER Source](../../database_er_diagram/er_diagram.mmd)

---

## 1. Complete Integrated Database ER Diagram

```mermaid
erDiagram
    AUTH_USERS ||--o| PROFILES : "1:1 profile (PK/FK id)"
    AUTH_USERS ||--o{ MIND_MAPS : "owns"
    AUTH_USERS ||--o{ NODE_COMMENTS : "authors"
    AUTH_USERS ||--o{ AGENT_MEMORIES : "owns long-term memory"

    MIND_MAPS ||--o| CHAT_THREADS : "has 1:1 thread"
    MIND_MAPS ||--o{ GENERATION_JOBS : "runs async jobs"
    MIND_MAPS ||--o{ NODES : "contains"
    MIND_MAPS ||--o{ EDGES : "connects"
    MIND_MAPS ||--o{ EMBEDDINGS : "indexes context"
    MIND_MAPS ||--o{ NODE_COMMENTS : "holds comments"
    MIND_MAPS ||--o{ MAP_SNAPSHOTS : "records immutable versions"
    MIND_MAPS ||--o{ AGENT_MEMORIES : "optional map scope"

    CHAT_THREADS ||--o{ CHAT_MESSAGES : "contains turns"
    CHAT_MESSAGES ||--o| CHAT_THREADS : "summary_through_message_id"
    CHAT_MESSAGES ||--o{ GENERATION_JOBS : "triggered_by_message_id"

    GENERATION_JOBS ||--o{ SEED_ASSETS : "consumes uploaded/url seeds"
    GENERATION_JOBS ||--o{ EMBEDDINGS : "produces chunks"
    GENERATION_JOBS ||--o{ NODES : "source_job_id"
    GENERATION_JOBS ||--o{ MAP_SNAPSHOTS : "trigger_job_id"

    NODES ||--o{ EDGES : "source_node_id"
    NODES ||--o{ EDGES : "target_node_id"
    NODES ||--o{ NODE_COMMENTS : "annotated by"
    NODES ||--o{ GENERATION_JOBS : "target_node_id (branch regen)"
    NODES ||--o{ MAP_SNAPSHOTS : "target_node_id"

    AUTH_USERS {
        uuid id PK
        string email
    }

    PROFILES {
        uuid id PK
        string name
        string role
        timestamptz suspended_at
        timestamptz created_at
        timestamptz updated_at
    }

    MIND_MAPS {
        uuid id PK
        uuid user_id FK
        string title
        text description
        bool is_public
        int version
        float view_x
        float view_y
        float view_zoom
        timestamptz created_at
        timestamptz updated_at
    }

    CHAT_THREADS {
        uuid id PK
        uuid map_id FK
        uuid user_id FK
        text summary
        uuid summary_through_message_id FK
        timestamptz created_at
    }

    CHAT_MESSAGES {
        uuid id PK
        uuid thread_id FK
        string role
        text content
        jsonb proposed_action
        bool is_confirmed
        jsonb metadata
        timestamptz created_at
    }

    GENERATION_JOBS {
        uuid id PK
        uuid map_id FK
        uuid triggered_by_message_id FK
        string job_type
        uuid target_node_id FK
        string status
        int progress_percent
        text error_message
        text callback_token_hash
        int base_map_version
        timestamptz created_at
        timestamptz started_at
        timestamptz completed_at
    }

    SEED_ASSETS {
        uuid id PK
        uuid generation_job_id FK
        string asset_type
        string file_name
        string storage_key
        string mime_type
        text content_text
        bigint file_size_bytes
        string checksum_sha256
        timestamptz uploaded_at
    }

    NODES {
        uuid id PK
        uuid map_id FK
        string label
        text description
        float pos_x
        float pos_y
        string background_color
        string text_color
        float width
        float height
        string node_type
        uuid source_job_id FK
        jsonb node_data
        int version
        timestamptz created_at
        timestamptz updated_at
    }

    EDGES {
        uuid id PK
        uuid map_id FK
        uuid source_node_id FK
        uuid target_node_id FK
        string label
        jsonb edge_data
        timestamptz created_at
    }

    EMBEDDINGS {
        uuid id PK
        uuid generation_job_id FK
        uuid map_id FK
        text chunk_text
        string embedding_model
        string source
        string source_title
        string source_url
        timestamptz retrieved_at
        string pinecone_vector_id
        timestamptz created_at
    }

    NODE_COMMENTS {
        uuid id PK
        uuid node_id FK
        uuid map_id FK
        uuid user_id FK
        text content
        string status
        timestamptz resolved_at
        timestamptz created_at
        timestamptz updated_at
    }

    MAP_SNAPSHOTS {
        uuid id PK
        uuid map_id FK
        int version_number
        string trigger_source
        uuid trigger_job_id FK
        uuid target_node_id FK
        text reason
        string label
        jsonb nodes_snapshot
        jsonb edges_snapshot
        int nodes_count
        int edges_count
        uuid created_by
        timestamptz created_at
    }

    AGENT_MEMORIES {
        uuid id PK
        uuid user_id FK
        uuid map_id FK
        string kind
        string memory_type
        text content
        float importance
        bool is_active
        timestamptz last_accessed_at
        timestamptz disabled_at
        timestamptz created_at
        timestamptz updated_at
    }

    ADMIN_AUDIT_LOG {
        uuid id PK
        uuid actor_id
        string action
        uuid target_user_id
        jsonb metadata
        timestamptz created_at
    }

    PIPELINE_CONFIG {
        int id PK
        jsonb settings
        timestamptz updated_at
    }

    ACCOUNT_DELETION_REQUESTS {
        uuid user_id PK
        uuid actor_id
        uuid_arr map_ids
        timestamptz created_at
        timestamptz storage_cleaned_at
        int vector_attempt
        timestamptz vectors_cleaned_at
        timestamptz completed_at
    }

    PENDING_VECTOR_CLEANUPS {
        uuid map_id PK
        uuid user_id
        timestamptz created_at
    }
```

---

## 2. Analytical Views & Row-Level Security Summary

| Database Object | Type | Purpose & Security Control |
| :--- | :--- | :--- |
| **`admin_active_users`** | SQL View | Aggregates user activity metrics for `/api/admin/dashboard` & `/api/admin/stats`. |
| **`admin_generation_counts`** | SQL View | Counts total/by-type generation jobs for admin analytics. |
| **`admin_generation_failure_rates`** | SQL View | Computes job failure ratios across generation & chat turns. |
| **`admin_job_error_categories`** | SQL View | Classifies `generation_jobs.error_message` into failure buckets. |
| **`admin_performance_latencies`** | SQL View | Computes job execution duration (`completed_at - started_at`) percentiles. |
| **`agent_memories_gdpr_export`** | SQL View | Formats active/inactive `agent_memories` records for GDPR Articles 15/20 portability export. |
| **`public.pipeline_config`** | Locked Singleton | RLS + explicit privilege revocation from `anon`, `authenticated`, and `service_role`; accessible solely via the backend `asyncpg` service pool. |
| **`public.admin_audit_log`** | Immutable Audit Table | User FKs dropped in migration `20261123000000` so audit trails survive Phase 2 `auth.users` cascade deletions. |

