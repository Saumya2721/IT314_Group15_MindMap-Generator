# Frontend Agent Instructions (`frontend/AGENT.md`)

This guide outlines rules, architectural constraints, and verification protocols that any AI coding assistant must review before making modifications to `frontend/`.

---

## 1. Scope & System Boundaries

- **Client Technology**: React 18 SPA built with Vite and `@xyflow/react` (React Flow).
- **Network Boundary**: All backend communication routes through `frontend/src/services/apiClient.js` leveraging Vite proxy configuration (`/api`, `/auth`, `/me`).
- **Interactive Studio**: Supports full canvas interaction: node dragging with OCC coordinate saves, inline editing, node & edge CRUD, cycle-safe outline view, snapshot rollbacks, chat action proposals, and vector/raster exports.

---

## 2. Non-Negotiable Invariants

### A. Dual-Defense Token Protocol & PKCE OAuth Hygiene
- **Never Store JWTs in `localStorage`**:
  - `localStorage` is vulnerable to persistent XSS attacks. Access tokens are held in-memory and in active tab `sessionStorage` only.
  - Session longevity across tab restarts is anchored strictly by backend-managed `HttpOnly` cookies.
- **Silent Refresh Interceptor**: `apiClient.js` automatically captures `401 Unauthorized` responses and attempts a silent token refresh via `POST /auth/refresh` before failing.
- **PKCE Verifier Persistence**: `loginWithGoogle` must store `res.data.code_verifier` in `sessionStorage.setItem('mindweave_oauth_code_verifier', ...)` before redirecting, and `exchangeGoogleCode` must send it in the `POST /auth/google/callback` body.
- **Vite Proxy SPA Bypass**: `vite.config.js` proxy must bypass `/auth/callback` and serve `/index.html` to avoid 404 errors during OAuth redirects.

### B. OAuth Return-Path Sanitization (Open Redirect Defense)
- Before redirecting to Google OAuth, `LoginPage.jsx` records the originating location in `sessionStorage.setItem('mindweave_oauth_return_to', path)`.
- Upon callback in `OAuthCallbackPage.jsx`, the return path **must** be validated:
  - Must begin with a single `/`.
  - Must reject protocol-relative URLs (`//evil.com`) and absolute schemes (`https://`).
  - Fall back safely to `/dashboard`.

### C. Regeneration Safety & Unified Server-Side Cancellation (P0 Invariant)
- **Never Delete Existing Graphs on Regeneration or Cancel**:
  - `cancel_job` retains empty drafts server-side (`deleted_draft: false`) so concurrent edits and uploaded files can never be wiped by an unlocked race, while `DashboardPage.jsx` filters out empty inactive drafts.
  - Full map regeneration or branch regeneration (`isRegeneration === true` or existing nodes count > 0) **must never** delete the mind map. On failure or cancellation (`delete_empty_draft: false`), the existing graph must remain intact and the view restored to the editor.
- **Unified Cancel Flow, Mid-Dispatch Wait & Poll Recovery (`GenerationProgressView.jsx`)**:
  - Present a single Cancel action (`"Cancel generation"` / `"Cancel regeneration"`) that opens an accessible confirmation dialog (`"Keep generating"` / `"Confirm cancel"`) backed by `mindMapService.cancelJob(mapId, jobId, { delete_empty_draft })`, alongside `"Run in background"`.
  - If Cancel is confirmed while initial `generateMap` dispatch is still pending (`dispatchPromiseRef` / `cancelRequestedRef`), await dispatch completion (with `getMapById` fallback) and cancel the server job before calling `onCancel`. If `cancelJob` fails, increment `pollResumeTick` so status polling resumes automatically.
- **Job-Type-Aware Routing (`DashboardPage.jsx`, `EditorPage.jsx`, `GeneratingPage.jsx`)**:
  - Only route active `generate` or `regenerate_full` jobs (checking `latest_job_type`) to `/generating` or full-page `GenerationProgressView`; open `chat_turn` and `regenerate_node` jobs directly in `/editor/:id`.
- **Polled Job Ref Guard**:
  - In `GeneratingPage.jsx`, any job dispatched via `location.state.jobId` must be guarded by `polledJobIdRef` to prevent state transitions from triggering an infinite polling loop.
- **Explicit Editor Navigation on Completion**:
  - When `job.status === 'completed'`, `GeneratingPage` must navigate to `/editor/${targetMapId}` with `{ replace: true, state: { mode: 'editor' } }` to ensure URL and view state are synchronized.

### D. Topological Graph Fidelity, Structural Root Guards & View Modes
- React Flow adapters (`src/utils/graphAdapter.js`) must preserve Directed Acyclic Graph (DAG) cross-links without collapsing nodes into single-parent strict trees.
- Root node must render using `RootNode`, intermediate topics using `BranchNode`, and leaf insights using `ConceptNode`.
- `src/utils/connectionGuards.js` (`findStructuralRootNode`, `isRootNode`, `isInvalidRootTarget`), `AddNodeDialog.jsx`, `useCanvasState.js`, `EditorWorkspace.jsx`, and `OutlineView.jsx` must identify a unique zero-in-degree structural root even on legacy all-`'default'` maps, hide `"Root"` whenever `availableNodes.length > 0`, default parent selection cleanly, and reject root deletion or incoming edges to root.
- Visual Canvas mode and Outline mode (`OutlineView.jsx`) must stay in sync. Outline traversal must be cycle-safe and handle secondary roots for disconnected components.

### E. Serialized Autosave Queue, Concurrency Control & Navigation Flush
- `useSaveStatus.js` must serialize overlapping `scheduleSave` / `flushSave` / `retry` calls via `activeSavePromiseRef` + `rerunRequestedRef` so subsequent edits wait for any in-flight save and send the latest acknowledged `expected_version`.
- `EditorWorkspace.jsx` must route Add Node (`handleAddNodeConfirm`) and edge edits (`handleSaveEdge`, `handleDeleteEdge`, `handleNodeSelect`) through the unified autosave queue rather than firing competing direct `createNode`/`createEdge` HTTP mutations, blocking graph saves when version is unavailable (`mapVersionRef.current === null`).
- Completing in-editor regeneration (`EditorPage.handleRegenerationComplete`) or restoring a snapshot (`POST /api/maps/{id}/snapshots/{id}/restore`) must synchronize `mapVersion` / `mapVersionRef.current` with the server version to avoid 409 conflicts on subsequent edits.
- `EditorWorkspace.handleBack` must await `autosave.flushSave()` when `hasUserEditedRef.current || autosave.hasPendingSave()` is true (deduplicated via `backRequestSeqRef`) and block navigation with an error toast if saving fails; `EditorPage` window focus revalidation must skip destructive overwrites when local edits are dirty (`onDirtyChange`).
- Dashboard pagination (`MindMapContext.loadMoreMaps` + `"Load more maps"`) appends deduplicated `limit=20` pages by offset.
- Failed edits must surface error feedback and retain/recover local state cleanly without silent corruption.

### F. Layout & Flyout Positioning
- Floating inspector cards (`.node-inspector-flyout`, `.edge-inspector-flyout`) must be positioned at `top: 72px` or below with `max-height: calc(100vh - 96px)` to avoid being clipped behind the 56px editor navigation bar (`CanvasTopBar`).

### G. Admin Route Protection & Privacy Invariants (S3-FE1, S3-FE7)
- All `/admin/*` routes must be wrapped with an admin check (`user?.role === 'admin'`). Standard users attempting to access `/admin` must be redirected safely to `/dashboard` with an access-denied toast.
- The Admin UI must render aggregate telemetry and user accounts only, never displaying user mind map titles, node labels, or chat queries.

### H. Long-Term Memory Sovereignty & Export (S3-FE2)
- The `/memory` interface must allow users to view, toggle disabled state, delete, and export their own memories as a GDPR JSON bundle via `memoryService.exportAllMemories()`.
- Keep frontend service contracts aligned with [`frontend/api.md`](./api.md) and [`backend/api.md`](../backend/api.md).
- No user can access or view another user's memory records.

### I. Multi-Modal Intake & SSRF Validation (S3-FE4, S3-FE5)
- `CreateMapPage.jsx` must support file uploads for DOCX, PPTX, PDF, and images, as well as `seed_url`.
- URL inputs must validate against private IP patterns (`127.0.0.1`, `10.*`, `192.168.*`, `172.16-31.*`, `localhost`) on the client side, displaying clear error messaging without submitting invalid targets.

### J. Top-to-Bottom Handle Alignment & React Flow Geometry
- Edge adapters in `src/utils/graphAdapter.js` must specify `sourceHandle: 'source-bottom'` and `targetHandle: 'target-top'`.
- All custom node components (`RootNode`, `BranchNode`, `ConceptNode`) must expose `<Handle id="source-bottom" position={Position.Bottom} />` and `<Handle id="target-top" position={Position.Top} />`.
- Fallback layouts must group nodes by depth level along $Y$ ($y = 80 + \text{depth} \times 200$) and space sibling nodes horizontally along $X$.
- Manual child/sibling placement in `src/components/canvas/useCanvasState.js` (`calculateChildPosition`, `calculateSiblingPosition`) must preserve Top-to-Bottom alignment (`parentY + 200` for new child nodes, `+300` horizontal spacing along $X$ for sibling nodes).

---

## 3. Environment & Execution Specifics

- **Working Directory**: Always set location to `frontend/`:
  ```powershell
  Set-Location "frontend"
  ```
- **Port Convention**: Vite dev server runs on `http://localhost:3000` (or `5173`) proxying requests to `http://localhost:8000`.

---

## 4. Verification Quality Checklist

Before finalizing any changes to `frontend/`, execute all four quality gates:

```powershell
# 1. Formatting check (Prettier)
npm run format:check

# 2. Linter check (ESLint - must report 0 errors)
npm run lint

# 3. Test suite (Vitest - must report 100% passed across all tests)
npm run test

# 4. Production build check (Vite build - must compile with zero errors)
npm run build
```

