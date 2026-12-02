# System State Diagrams

> **Scope:** Lifecycle state machines for core stateful entities verified in `backend/db/models.py`, `backend/app/maps/routes.py`, `backend/app/routes/internal.py`, `backend/app/chat/routes.py`, `backend/app/routes/admin.py`, and `supabase/migrations/*.sql`.
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Activity Diagrams](./Activity-Diagrams.md) | [Database ER Diagram](./Database-ER-Diagram.md)

---

## 1. Generation Job Lifecycle (`public.generation_jobs.status`)

Transitions follow `JobStatus` (`pending`, `running`, `completed`, `failed`, `rejected`) in `backend/db/models.py` and guards in `backend/app/routes/internal.py` and `backend/app/maps/routes.py` (`cancel_job`).

```mermaid
stateDiagram-v2
    [*] --> pending : POST generate / regenerate / chat / confirm-regen\n(status='pending', started_at=NULL)

    pending --> running : Worker starts & sends initial progress\nPOST /internal/jobs/{id}/progress\n(sets started_at = now())
    pending --> rejected : POST /jobs/{id}/cancel before start\n(started_at IS NULL -> status='rejected')\nOR seed validation rejected

    running --> running : POST /internal/jobs/{id}/progress\n(progress_percent 1..99 monotonically updated)
    running --> completed : POST /internal/jobs/{id}/complete\nAND not cancelled & OCC check passes\n(progress=100, completed_at=now())
    running --> failed : Worker error via POST /internal/jobs/{id}/fail\nOR POST /jobs/{id}/cancel after start\n(started_at IS NOT NULL -> status='failed')
    running --> rejected : Pre-flight or post-generation policy rejection

    completed --> [*]
    failed --> [*]
    rejected --> [*]
```

---

## 2. Chat ActionProposal Lifecycle (`public.chat_messages.is_confirmed`)

Represents the single-use Compare-And-Swap (`CAS`) state machine implemented in `POST /api/chat/actions/{message_id}/confirm` (`backend/app/chat/service.py`).

```mermaid
stateDiagram-v2
    [*] --> PendingReview : Worker saves assistant message\nwith proposed_action JSON\n(is_confirmed = NULL)

    PendingReview --> ConfirmedApplied : User approves & OCC matches\nCAS UPDATE sets is_confirmed = TRUE\n-> Batch graph edit or node regen runs
    PendingReview --> RejectedByUser : User rejects proposal\nCAS UPDATE sets is_confirmed = FALSE\n-> No graph mutation occurs
    PendingReview --> ConflictAborted : Stale base_map_version detected\n-> Returns HTTP 409 Conflict\n(Proposal remains unconfirmed or user refreshes)

    ConfirmedApplied --> [*] : Terminal (re-confirm returns 409)
    RejectedByUser --> [*] : Terminal (re-confirm returns 409)
```

---

## 3. User Account & Admin Deletion State Machine (`public.profiles` & `account_deletion_requests`)

Combines active/suspended RBAC status (`require_active_profile` in `backend/app/core/supabase.py`) and the 3-phase cascade deletion tracker (`backend/app/routes/admin.py`).

```mermaid
stateDiagram-v2
    [*] --> Active : User signs up / OAuth login\n(profiles.suspended_at = NULL)

    Active --> Suspended : Admin POST /users/{id}/suspend\n(suspended_at = now(), clear caches,\naudit logged)
    Suspended --> Active : Admin POST /users/{id}/unsuspend\n(suspended_at = NULL, clear caches,\naudit logged)

    Active --> DeletionRequested : Admin DELETE /users/{id}\n(insert account_deletion_requests)
    Suspended --> DeletionRequested : Admin DELETE /users/{id}\n(insert account_deletion_requests)

    DeletionRequested --> StorageCleaned : Phase 1: Supabase Storage deleted\n(storage_cleaned_at = now())
    StorageCleaned --> AuthAndDBDeleted : Phase 2: DELETE auth.users cascades DB\n+ caches cleared + admin_audit_log written
    AuthAndDBDeleted --> VectorsCleaned : Phase 3: ARQ delete_account_map_vectors\nclears Pinecone namespaces\n(vectors_cleaned_at & completed_at set)
    VectorsCleaned --> [*]
```

---

## 4. Node Comment Status (`public.node_comments.status`)

```mermaid
stateDiagram-v2
    [*] --> open : POST /maps/{id}/nodes/{node_id}/comments\n(status = 'open', resolved_at = NULL)

    open --> resolved : PATCH comment status='resolved'\nOR node regeneration auto-marks addressed comments
    resolved --> open : PATCH comment status='open'\n(resolved_at cleared)

    open --> [*] : DELETE comment OR parent node cascade deleted
    resolved --> [*] : DELETE comment OR parent node cascade deleted
```

