# System Use Case Diagram

> **Scope:** Complete functional use cases of **MindWeave** organized across User Stories `US-01` through `US-19` (`product_user_stories.md`) / `US-01` through `US-17` (`sprint_Grouping.md`).
>
> **Note on Descoped Use Cases:** Multi-user real-time collaboration, role-based map sharing (`owner`/`editor`/`viewer`), and multi-owner comment threads (`FR-20`–`FR-25`, `US-09`/`US-10` in `product_user_stories.md`) were explicitly descoped in Sprint 3 per [sprint_Grouping.md](../../requirements/sprint_Grouping.md) to enforce a strict single-owner model (`assert_map_owner`).
>
> **Related Documents:** [System Design Document](../System-Design-Document.md) | [Sprint 1 Overview](../../Sprint-Details/Sprint-1/Sprint-1-Overview.md) | [Sprint 2 Overview](../../Sprint-Details/Sprint-2/Sprint-2-Overview.md) | [Sprint 3 Overview](../../Sprint-Details/Sprint-3/Sprint-3-Overview.md)

---

## 1. Combined System Use Case Diagram

```mermaid
flowchart LR
    Guest(["Unauthenticated User / Guest"])
    AuthUser(["Authenticated User\n(Map Owner)"])
    Admin(["System Administrator\n(role = admin)"])
    WorkerSys(["ARQ LLM Worker\n& Research Pipeline"])

    subgraph MindWeave["MindWeave Platform Use Cases"]
        subgraph AuthUC["Authentication & Session (Sprint 1 + S3 Hardening)"]
            UC_Signup("UC-01: Email/Password Signup\n(US-01)")
            UC_Login("UC-02: Login & HttpOnly Cookies\n(US-01)")
            UC_OAuth("UC-03: Google OAuth 2.0 PKCE\n(US-01)")
            UC_Reset("UC-04: Forgot & Reset Password\n(US-01)")
            UC_Refresh("UC-05: Refresh Session & Logout\n(US-01)")
        end

        subgraph MapGenUC["Map Creation & AI Generation (Sprint 1 + Sprint 3)"]
            UC_CreateMap("UC-06: Create, Search & Paginate Maps\n(US-01, US-05, US-11)")
            UC_UploadSeed("UC-07: Upload Multimodal Seeds\nPDF/DOCX/PPTX/Image/URL\n(US-02, US-14)")
            UC_Generate("UC-08: Trigger Async Map Generation\n& Track Job Progress\n(US-02)")
            UC_CancelJob("UC-09: Cancel Running Job\n& Abort Persist\n(S3 Audit Hardening)")
            UC_RegenFull("UC-10: Whole-Map Regeneration\n(US-03)")
            UC_Research("UC-11: Autonomous Web & Academic\nResearch Enrichment\n(US-13)")
        end

        subgraph EditorUC["Interactive Canvas, Comments & History (Sprint 1 & Sprint 2)"]
            UC_CanvasEdit("UC-12: Interactive Node/Edge CRUD\n& Batch OCC Persistence\n(US-04)")
            UC_UndoRedo("UC-13: Local Undo/Redo,\nViewport Save & Search Highlight\n(US-04, US-05)")
            UC_Comments("UC-14: Node Comments CRUD\n& Resolved Status Toggle\n(US-06)")
            UC_RegenNode("UC-15: Branch / Node Regeneration\nwith Custom Layout Merge\n(US-06)")
            UC_Snapshots("UC-16: Save, View & Restore\nMap Version Snapshots\n(S2 Versioning)")
            UC_Export("UC-17: Export Map\nJSON, SVG, PNG, PDF\n(US-07, US-16)")
        end

        subgraph ChatMemUC["Conversational Copilot & Long-Term Memory (Sprint 2 & Sprint 3)"]
            UC_Chat("UC-18: Context-Aware AI Chat QA\n& Rolling Summary\n(US-08)")
            UC_Propose("UC-19: Review, Confirm or Reject\nAI ActionProposal Graph Edits\n(US-08)")
            UC_MemExtract("UC-20: Extract & Deduplicate\nLong-Term User Memories\n(US-12)")
            UC_MemManage("UC-21: View, Edit, Disable, Delete\n& GDPR Export Memories\n(US-12)")
        end

        subgraph AdminUC["Administration, Observability & Config (Sprint 3)"]
            UC_Dashboard("UC-22: View System Metrics\n& Failure/Latency Analytics\n(US-11 / US-17)")
            UC_UserMgmt("UC-23: Suspend, Unsuspend\n& 3-Phase Cascade Delete User\n(US-11 / US-17)")
            UC_AuditLog("UC-24: Inspect Admin Audit Log\n(US-11 / US-17)")
            UC_DynConfig("UC-25: Hot-Reload LLM Provider,\nHyperparams & Prompt Templates\n(US-17 / S3-BE7)")
        end
    end

    Guest --> UC_Signup
    Guest --> UC_Login
    Guest --> UC_OAuth
    Guest --> UC_Reset

    AuthUser --> UC_Refresh
    AuthUser --> UC_CreateMap
    AuthUser --> UC_UploadSeed
    AuthUser --> UC_Generate
    AuthUser --> UC_CancelJob
    AuthUser --> UC_RegenFull
    AuthUser --> UC_CanvasEdit
    AuthUser --> UC_UndoRedo
    AuthUser --> UC_Comments
    AuthUser --> UC_RegenNode
    AuthUser --> UC_Snapshots
    AuthUser --> UC_Export
    AuthUser --> UC_Chat
    AuthUser --> UC_Propose
    AuthUser --> UC_MemManage

    UC_Generate -.->|"<<include>>"| UC_Research
    UC_Generate -.->|"<<include>>"| UC_MemExtract
    UC_Chat -.->|"<<extend>>"| UC_Research
    UC_Chat -.->|"<<include>>"| UC_MemExtract

    WorkerSys --> UC_UploadSeed
    WorkerSys --> UC_Research
    WorkerSys --> UC_Generate
    WorkerSys --> UC_RegenFull
    WorkerSys --> UC_RegenNode
    WorkerSys --> UC_Chat
    WorkerSys --> UC_MemExtract

    Admin --> UC_Dashboard
    Admin --> UC_UserMgmt
    Admin --> UC_AuditLog
    Admin --> UC_DynConfig
```

---

## 2. Actor & Use-Case Traceability Matrix

| Actor | Role Description | Key Use Cases | Auth / Guard Mechanism |
| :--- | :--- | :--- | :--- |
| **Unauthenticated Guest** | Prospective or logged-out visitor accessing `/login`, `/auth/callback`, or `/reset-password`. | `UC-01` to `UC-04` | Public Supabase GoTrue endpoints + PKCE cookie + strict OAuth redirect allowlist. |
| **Authenticated User** | Registered active user (`profiles.suspended_at IS NULL`) owning private mind maps, snapshots, comments, chat threads, and memories. | `UC-05` to `UC-21` | `get_current_user` + `require_active_profile` + `assert_map_owner` + Redis sliding-window rate limits. |
| **System Administrator** | Privileged user with `profiles.role = 'admin'` operating `/admin` and `/admin/config`. | `UC-22` to `UC-25` | Router-level `Depends(require_admin_role)` on `/api/admin/*`; mutations logged to `admin_audit_log`. |
| **ARQ LLM Worker** | Asynchronous background worker (`WorkerSettings`) executing extraction, research, generation, chat, and Pinecone vector cleanup. | `UC-07`, `UC-08`, `UC-10`, `UC-11`, `UC-15`, `UC-18`, `UC-20` | `verify_callback_auth` (HMAC per-job token) + `require_internal_service` (`X-Internal-Service-Key` + `X-Internal-Job-ID`). |

