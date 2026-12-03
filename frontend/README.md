# MINDWEAVE — Cartography of Thought (Frontend)

A modern, topological visual workspace that transforms raw, unstructured thoughts into interactive knowledge graphs. Built with React, Vite, and a custom Warm Editorial Studio design system, powered by `@xyflow/react` (React Flow) and backed by FastAPI, Supabase, and ARQ queue workers.

---

## 1. Project Overview

MINDWEAVE is an intellectual atelier designed to help researchers, thinkers, and builders organize complex ideas into structured taxonomy. The frontend combines:
- **Dual-Defense Authentication & Security**: Session persistence anchored by secure `HttpOnly` cookies combined with tab-scoped in-memory tokens.
- **Curated Archive Dashboard**: Paginated listing (`limit=20` with `"Load more maps"` in `MindMapContext.jsx` / `DashboardPage.jsx`), search, sorting, and management of user-owned mind maps directly from PostgreSQL.
- **Multi-Modal Synthesis Ingestion**: Thought capture studio supporting topics, stream-of-consciousness raw notes, document/image uploads (`.pdf`, `.docx`, `.pptx`, `.png`, `.jpg`, `.webp`, `.txt`), and SSRF-validated URL seeds (`seed_url`).
- **Truthful Generation Pipeline**: Dynamic progress tracking powered by asynchronous ARQ background workers with bounded backoff polling, `latest_job_type`-aware routing (`DashboardPage`, `EditorPage`, `GeneratingPage`), and a unified **Cancel** flow + confirmation dialog (`GenerationProgressView.jsx` awaiting in-flight dispatch and resuming polling on cancel failure) alongside `"Run in background"`.
- **Topological Knowledge Graph**: Visual graph presentation powered by `@xyflow/react` rendering rooted DAGs with cross-links.

---

## 2. Authentication & Security Architecture

MINDWEAVE implements an enterprise **Dual-Defense Architecture**:

```
 ┌─────────────────────────────────────────────────────────────┐
 │                       Browser Client                        │
 │                                                             │
 │  ┌───────────────────────┐       ┌───────────────────────┐  │
 │  │      HttpOnly         │       │  In-Memory /          │  │
 │  │      Cookies          │       │  sessionStorage       │  │
 │  │  (access_token,       │       │  (active tab token,   │  │
 │  │   refresh_token)      │       │   auth user object)   │  │
 │  └──────────┬────────────┘       └───────────┬───────────┘  │
 └─────────────┼────────────────────────────────┼──────────────┘
               │ credentials: 'include'         │ Authorization: Bearer <token>
               ▼                                ▼
 ┌─────────────────────────────────────────────────────────────┐
 │                      FastAPI Backend                        │
 │                                                             │
 │  • get_current_user: verifies Bearer header or cookie       │
 │  • /auth/refresh: exchanges refresh cookie for fresh token  │
 │  • /auth/logout: clears HttpOnly cookies                    │
 └─────────────────────────────────────────────────────────────┘
```

1. **Persistent Anchor (HttpOnly Cookies)**:
   - When logging in or refreshing tokens, the backend issues secure, `HttpOnly` `access_token` and `refresh_token` cookies.
   - These cookies cannot be read or stolen by JavaScript (XSS immune).
   - If a user closes the browser tab and returns later, opening the app automatically invokes `GET /me` with `credentials: 'include'`. The cookie restores the authenticated session seamlessly.
2. **Tab-Scoped Bearer Authorization (`sessionStorage`)**:
   - The active tab retains the access token in-memory / `sessionStorage` for appending `Authorization: Bearer <token>` headers to API requests.
   - When the tab is closed, `sessionStorage` is automatically wiped by the browser.
3. **Silent Token Refresh**:
   - If an API request encounters `401 Unauthorized`, `apiClient` automatically sends a refresh request to `POST /auth/refresh` using the HttpOnly refresh token cookie. Upon receiving fresh tokens, it retries the original request seamlessly.
4. **No Permanent `localStorage` Token Retention**:
   - Raw JWT tokens are never written to `localStorage`, avoiding long-term vulnerability to script-injection attacks.

---

## 3. Sprint Scope & Studio Engine

### Sprint 3 Delivered Capabilities
- **Role-Based Admin Oversight Panel (`/admin/*`)**:
  - Protected admin routes guarded by `role === 'admin'` check with automatic redirection for standard users.
  - User management table with pagination, account suspension/unsuspension, and deletion modals with cascade confirmation.
  - Real-time aggregate telemetry widgets displaying total users, maps generated, failure rate, and generation latency.
  - Administrative audit log viewer with actor, target, timestamp, and JSON metadata inspection.
  - Pipeline runtime configuration studio (`/admin/config`) allowing live toggling of `ENABLE_TWO_PASS`, `RESEARCH_ENGINE`, `IMAGE_EXTRACTOR`, and model selection.
- **Long-Term Memory Studio (`/memory`)**:
  - Global and map-scoped memory management interface.
  - Memory cards displaying kind badges (`preference`, `decision`, `fact`), content, map links, and last accessed timestamps.
  - In-place enable/disable toggles and permanent deletion actions.
  - One-click GDPR bulk export downloading a structured JSON bundle of all user memories.
- **Enhanced Multi-Modal & Purpose Intake (`CreateMapPage.jsx`)**:
  - Purpose intake selector with three tailored workflows: **General**, **Study**, and **Research** (enabling arXiv and Scholar tools).
  - Expanded document upload support for `.docx` and `.pptx` documents alongside PDFs and images.
  - Direct URL seed input with client-side address validation, private IP / loopback blocking, and reachability error indicators.
- **Research Transparency & Source Badging (`NodeInspector.jsx`, `ResearchDegradedBanner.jsx`)**:
  - Source attribution chips in the node inspector identifying Wikipedia, Semantic Scholar, and Web Page references.
  - Wikipedia CC BY-SA attribution links opening directly to cited source sections.
  - Unobtrusive degraded research alert banner when external search tools fail, allowing uninterrupted map editing.
- **Top-to-Bottom Tree Canvas Layout (`graphAdapter.js`, `useCanvasState.js`)**:
  - Configured edge routing from parent `sourceHandle: 'source-bottom'` to child `targetHandle: 'target-top'` for natural vertical mind map trees.
  - Topological fallback layout and manual node creation (`calculateChildPosition`, `calculateSiblingPosition`) arrange cards in Top-to-Bottom tiers (`parentY + 200` for children, `+300` horizontal spacing for siblings).

### Sprint 2 Delivered Capabilities
- **Interactive Editing Canvas (`@xyflow/react` v12.4.4)**:
  - Free-form node dragging with persistent Cartesian coordinates (`PATCH /api/maps/{id}/graph`) and Optimistic Concurrency Control (`expected_version`, refusing saves when graph version is missing and syncing `mapVersion` after in-editor regeneration).
  - Serialized autosave queue (`useSaveStatus`) preventing overlapping saves from reusing stale `expected_version` values, with visual status badge (`Saving...`, `Saved`, `Save failed (Retry)`), Back-button `flushSave()` before navigation (deduplicated via `backRequestSeqRef`), and dirty-guarded window focus revalidation.
  - Custom nodes: `RootNode` (central theme), `BranchNode` (thematic groupings), `ConceptNode` (detailed insights).
- **Node & Edge CRUD**:
  - `AddNodeDialog` & `connectionGuards.js`: Structural root detection (`findStructuralRootNode`, `isRootNode`) preventing duplicate roots or incoming edges to root across both `"root"`-typed and legacy all-`"default"` graphs.
  - Unified autosave persistence for Add Node and edge edits in `EditorWorkspace.jsx`, in-place label/description editing, interactive edge drawing with cycle & root-target validation, and `EdgeInspector`.
- **Cycle-Safe Outline View (`OutlineView.jsx`)**:
  - Full-featured hierarchical outline view with collapsible branches (`▼` / `►`).
  - Small inline badges displaying relationship labels (e.g. *"formulated as"*, *"depends on"*).
  - DFS traversal preserving cross-links without collapsing DAG subtrees, with text overflow protection.
- **Node-Level Partial Regeneration**:
  - Regenerate subtrees or individual branches via the inspector without touching the rest of the mind map.
- **Version History & Rollback (`VersionHistoryPanel.jsx`)**:
  - Chronological snapshot list with node/edge counts, timestamps, and trigger reasons.
  - Interactive snapshot preview canvas with automatic topological depth layout.
  - Double-click restore guard (`isRestoring`) and OCC version synchronization.
- **Conversational Mind Map Assistant (`ChatPanel.jsx`)**:
  - Context-aware chat grounded in the mind map topology.
  - Cited concept chips (jumping to nodes on canvas) and grounding source badges.
  - Action proposals: Diff cards allowing one-click **Confirm** or **Dismiss**, executing live graph deltas with animated progress bars directly inside chat bubbles.
- **Multi-Format Export Studio (`ExportModal.jsx`, `exportService.js`)**:
  - High-resolution PNG export with transparent, light, or dark background and 1x/2x pixel density.
  - Paginated vector PDF export (A4 and US Letter, Portrait or Landscape) with contain-fit scaling.
  - Structured Markdown outline export preserving concept taxonomy.

---

## 4. Technologies Used

- **UI Framework:** React 18 (`^18.3.1`) & React DOM (`^18.3.1`)
- **Build Tool & Dev Server:** Vite 6 (`^6.2.0`) with `@vitejs/plugin-react` (`^4.3.4`)
- **Routing:** React Router DOM v6 (`^6.30.0`)
- **Canvas & Graph Engine:** `@xyflow/react` (`^12.4.4`) (React Flow)
- **Styling:** Modular CSS with CSS custom properties adhering to the Warm Editorial Studio design system
- **Typography:** Google Fonts (*Cinzel*, *Newsreader*, and *Plus Jakarta Sans*)
- **Iconography:** Google Material Symbols Outlined

---

## 5. Project Folder Structure

```text
frontend/
├── .env                              # Local environment variables
├── .env.example                      # Environment variables template
├── api.md                            # Frontend HTTP transport, proxy, services, and SPA routes
├── index.html                        # Application HTML shell
├── package.json                      # Dependencies and scripts
├── vite.config.js                    # Vite dev proxy configuration (/api, /auth, /me, /internal)
├── dist/                             # Production build output
└── src/
    ├── main.jsx                      # App entry point
    ├── App.jsx                       # Routing & ProtectedRoute boundaries
    ├── __tests__/                    # Vitest component, service, and layout unit tests
    ├── styles/
    │   └── index.css                 # Global tokens, typography, and palette
    ├── services/
    │   ├── adminService.js           # Admin analytics, user management, & runtime config APIs
    │   ├── apiClient.js              # Modular fetch client with auto-refresh & credentials
    │   ├── authService.js            # Live auth endpoints (/auth/login, /signup, /me, etc.)
    │   ├── exportService.js          # PNG, PDF, and Markdown export generation
    │   ├── memoryService.js          # Long-term agent memory CRUD & GDPR export APIs
    │   └── mindMapService.js         # Mind map CRUD, generation, polling, and graph APIs
    ├── utils/
    │   ├── connectionGuards.js       # Structural root detection, cycle checks, & edge guards
    │   ├── formatters.js             # Date/time, relative formats, avatar utilities
    │   ├── graphAdapter.js           # Backend DAG to React Flow format adapter
    │   ├── layout.js                 # Fallback topological coordinates calculator
    │   └── uploadValidation.js       # File extension/size & private-IP URL validation
    ├── context/
    │   ├── AuthContext.jsx           # Global user authentication & cookie hydration
    │   └── MindMapContext.jsx        # Map state, pagination, search, and bookmarks context
    ├── pages/
    │   ├── admin/                    # AdminPage & AdminPipelineConfigPage (`/admin/*`)
    │   ├── memory/                   # MemoryPage (`/memory`)
    │   ├── CreateMapPage.jsx         # Seed intake studio (purpose, files, URL)
    │   ├── DashboardPage.jsx         # Search, pagination, Archive, & job-type routing
    │   ├── EditorPage.jsx            # Loaded editor / active-generation resume wrapper
    │   ├── GeneratingPage.jsx        # Initial generation & full-regeneration progress page
    │   └── LoginPage.jsx / OAuthCallbackPage.jsx / ResetPasswordPage.jsx
    └── components/
        ├── layout/
        │   ├── AppHeader.jsx         # Sticky application header & profile menu
        │   └── AppFooter.jsx         # Application footer
        ├── dashboard/
        │   └── MindMapCard.jsx       # Mind map card with database metadata
        ├── generator/
        │   ├── ArchivalStepper.jsx   # Truthful 4-stage pipeline stepper
        │   └── GenerationProgressView.jsx # Polling, Cancel-mid-dispatch wait, & poll recovery
        ├── history/
        │   └── VersionHistoryPanel.jsx # Snapshot timeline, preview canvas, & restore
        └── canvas/
            ├── AddNodeDialog.jsx     # Hierarchy node creation dialog with root guard
            ├── ChatPanel.jsx         # Topological assistant & confirm/dismiss diff cards
            ├── EdgeInspector.jsx     # Relationship label & delete drawer
            ├── EditorWorkspace.jsx   # Interactive studio, serialized autosave, & Back flush
            ├── MindMapCanvas.jsx     # @xyflow/react canvas viewport
            ├── NodeInspector.jsx     # Node inspector drawer, comments, & branch regen
            ├── OutlineView.jsx       # Cycle-safe collapsible outline view
            ├── useCanvasState.js     # Graph state, undo/redo, & Top-to-Bottom helpers
            ├── useSaveStatus.js      # Serialized debounce/flush/retry save state machine
            └── nodes/
                ├── RootNode.jsx      # Central origin node
                ├── BranchNode.jsx    # Primary thematic branch node
                ├── ConceptNode.jsx   # Granular concept node
                └── nodes.css         # Node typography, borders, and handles
```

---

## 6. Running Locally

### 1. Install Dependencies
```bash
cd frontend
npm install
```

### 2. Configure Environment
Copy `.env.example` to `.env`:
```bash
VITE_API_URL=
```
*(In development, leave `VITE_API_URL` empty so requests route through the Vite proxy in `vite.config.js` (`/api`, `/auth` except `/auth/callback`, `/me`, `/memory`, `/admin`, and `/internal`) to `http://localhost:8000`. See [`frontend/api.md`](./api.md) for service contracts.)*

### 3. Start Development Server
```bash
npm run dev
```
The application will be accessible at `http://localhost:3000`.

### 4. Build for Production
```bash
npm run build
```
The output will be generated in `dist/`.
