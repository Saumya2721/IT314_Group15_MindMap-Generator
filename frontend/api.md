# Mind Map Generator — Frontend API Client & Routing Reference (`frontend/api.md`)

Reference guide for all backend API integrations, proxy configuration, authentication interceptors, and SPA routes in `frontend/`.

Companion docs:
- [`README.md`](./README.md) — UI capabilities, technology stack, and local setup.
- [`AGENT.md`](./AGENT.md) — Frontend architectural invariants and quality checklist.
- [`../backend/api.md`](../backend/api.md) — Authoritative FastAPI backend endpoint specification.

---

## 1. HTTP Transport & Vite Dev Proxy

### Base Client (`src/services/apiClient.js`)
- **`VITE_API_URL`**: Optional base URL prefix (`import.meta.env.VITE_API_URL || ''`). In local Vite development, it is typically empty so relative URLs route through Vite's dev proxy.
- **Dual-Defense Auth Headers & Cookies**:
  - Every `apiRequest(endpoint, options)` call sends `credentials: 'include'` (attaching `HttpOnly` `access_token` / `refresh_token` cookies).
  - If an active tab token exists via `getStoredToken()` (stored in memory / `sessionStorage`, never `localStorage`), it attaches `Authorization: Bearer <token>`.
- **Silent Refresh Interceptor**:
  - On `401 Unauthorized` (excluding `/auth/login`, `/auth/signup`, `/auth/refresh`), `apiRequest` invokes `POST /auth/refresh` once (`isRetry` guard), updates the active tab token if returned, and retries the original request. If refresh fails, it clears stored auth state (`clearStoredAuth()`).
- **Exports**: `apiClient` (`.get`, `.post`, `.put`, `.patch`, `.delete`), `apiRequest`, `getStoredToken`, `setStoredToken`, `getStoredUser`, `setStoredUser`, `clearStoredAuth`, `formatApiError`.

### Vite Dev Server Proxy (`vite.config.js`)
The dev server runs on port `3000` and proxies the following prefixes to `http://localhost:8000`:
- `/api/*` $\to$ `http://localhost:8000`
- `/me` $\to$ `http://localhost:8000`
- `/internal/*` $\to$ `http://localhost:8000`
- `/auth/*` $\to$ `http://localhost:8000` (**bypassed** for `/auth/callback` or `Accept: text/html` browser navigations so `/index.html` handles client-side OAuth routing).

---

## 2. Frontend Service Modules

### `authService.js`
| Method | Backend Endpoint | Purpose |
| --- | --- | --- |
| `login(email, password, remember)` | `POST /auth/login` | Sign in, persist tab token/user, rely on `HttpOnly` cookies. |
| `register(name, email, password)` | `POST /auth/signup` | Create account and surface `emailConfirmationRequired`. |
| `logout()` | `POST /auth/logout` | Clear server cookies/cache and wipe local tab state. |
| `getMe()` | `GET /me` | Hydrate user profile and `role` (`user` \| `admin`). |
| `loginWithGoogle()` | `GET /auth/google` | Store PKCE `code_verifier` in `sessionStorage` and redirect to Google OAuth. |
| `exchangeGoogleCode(code)` | `POST /auth/google/callback` | Exchange OAuth code + PKCE `code_verifier` for session. |
| `forgotPassword(email)` | `POST /auth/forgot-password` | Request password reset email. |
| `resetPassword(newPassword)` | `POST /auth/reset-password` | Update password for authenticated recovery session. |

### `mindMapService.js`
| Method | Backend Endpoint | Purpose |
| --- | --- | --- |
| `getMaps({ limit, offset, sort })` | `GET /api/maps` | Paginated map listing (`limit=20` default). |
| `searchMaps(query, limit)` | `GET /api/maps?q=...` | Server-backed search by title/description. |
| `getMapById(id)` | `GET /api/maps/{id}` | Fetch map metadata, `version`, and `latest_job_*`. |
| `createMap({ title })` | `POST /api/maps` | Create blank map draft. |
| `updateMap(id, fields)` | `PATCH /api/maps/{id}` | Update `title`, `is_public`, `view_x`, `view_y`, `view_zoom`. |
| `deleteMap(id)` | `DELETE /api/maps/{id}` | Delete map and associated Storage/vector assets. |
| `generateMap(mapId, payload)` | `POST /api/maps/{id}/generate` | Multipart `FormData` submission (`topic`, `ideas`, `detail_level`, `purpose`, `seed_url`, `files`). |
| `pollJobStatus(mapId, jobId)` | `GET /api/maps/{id}/jobs/{job_id}` | Poll job progress and terminal status. |
| `cancelJob(mapId, jobId, opts)` | `POST /api/maps/{id}/jobs/{job_id}/cancel` | Cancel active job (`delete_empty_draft`). |
| `getLatestJob(mapId)` | `GET /api/maps/{id}/jobs/latest` | Fetch latest job metadata. |
| `getMapGraph(mapId)` | `GET /api/maps/{id}/graph` | Load `{version, nodes, edges}`. |
| `updateMapGraph(mapId, { nodes, edges, expected_version })` | `PATCH /api/maps/{id}/graph` | OCC-guarded graph persistence used by `useSaveStatus`. |
| `regenerateMap(mapId, { instruction, detail_level })` | `POST /api/maps/{id}/regenerate` | Trigger whole-map regeneration. |
| `regenerateBranch(mapId, nodeId, opts)` | `POST /api/maps/{id}/nodes/{node_id}/regenerate` | Trigger partial subtree regeneration. |
| `getNodeComments` / `createNodeComment` / `updateNodeComment` / `deleteNodeComment` | `/api/maps/{id}/nodes/{node_id}/comments/*` | Manage node-level comments. |
| `getChatHistory(mapId)` | `GET /api/maps/{id}/chat` | Load map chat transcript. |
| `sendChatMessage(mapId, content, proposedAction, targetNodeId)` | `POST /api/chat/messages` | Send chat message with optional selected `target_node_id`. |
| `confirmProposedAction(messageId, isConfirmed)` | `POST /api/chat/actions/{message_id}/confirm` | Confirm or dismiss proposed chat diff action. |
| `getSnapshots` / `getSnapshotDetail` / `restoreSnapshot` / `deleteSnapshot` | `/api/maps/{id}/snapshots/*` | Version history inspection and OCC-safe rollback. |
| `createNode` / `createEdge` / `updateEdge` / `deleteEdge` | `/api/maps/{id}/nodes`, `/api/maps/{id}/edges/*` | Direct node/edge REST helpers. |

### `memoryService.js`
| Method | Backend Endpoint | Purpose |
| --- | --- | --- |
| `getMemories(scope, mapId)` | `GET /api/memory` | Paginate all user memories and optionally filter by `'global'` or `'map'`. |
| `updateMemoryContent(memoryId, content)` | `PATCH /api/memory/{id}` | Edit memory text inline. |
| `toggleMemoryActive(memoryId, isActive)` | `PATCH /api/memory/{id}` | Enable/disable memory injection. |
| `deleteMemory(memoryId)` | `DELETE /api/memory/{id}` | Permanently remove memory record. |
| `exportAllMemories()` | `GET /api/memory/export` | Download GDPR Article 20 memory JSON bundle. |

### `adminService.js`
| Method | Backend Endpoint | Purpose |
| --- | --- | --- |
| `getUsers(limit, offset)` | `GET /api/admin/users` | Load paginated user directory. |
| `setUserStatus(userId, status)` | `POST /api/admin/users/{id}/suspend\|unsuspend` | Suspend or restore user account. |
| `deleteUser(userId)` | `DELETE /api/admin/users/{id}` | Trigger cascade account deletion. |
| `getAnalytics()` | `GET /api/admin/stats` | Load aggregate user, generation, failure, and latency metrics. |
| `getAuditLogs()` | `GET /api/admin/audit-log` | Load chronological `admin_audit_log` entries. |
| `getPipelineConfig()` | `GET /api/admin/config` | Read active runtime pipeline configuration. |
| `updatePipelineConfig(updates)` | `PATCH /api/admin/config` | Update runtime pipeline configuration flags/model settings. |

### `exportService.js`
Client-side export module (`exportMindMap`, `resolvePageDimensions`, `resolveRenderBackground`, `computeContainFit`, `resolveScaleMultiplier`, `buildExportFileName`, `extractPathBounds`, `prepareClonedCanvasForExport`) rendering PNG (`html2canvas`), paginated PDF (`jspdf`), SVG, and Markdown exports directly in the browser when client export or fallback is invoked.

---

## 3. Client-Side SPA Routes (`src/App.jsx`)

| Route | Guard | Page Component | Purpose |
| --- | --- | --- | --- |
| `/` | Public | Redirect | Redirects to `/dashboard`. |
| `/login` | `PublicAuthRoute` | `LoginPage` | Email/password & Google OAuth login/signup. |
| `/reset-password` | Public | `ResetPasswordPage` | Password recovery form. |
| `/auth/callback` | Public | `OAuthCallbackPage` | Handles PKCE code exchange and sanitized return-path redirect. |
| `/dashboard` | `ProtectedRoute` | `DashboardPage` | Search, pagination, map cards, and job-type routing. |
| `/create` | `ProtectedRoute` | `CreateMapPage` | Multi-modal seed capture (text, files, `seed_url`, `purpose`). |
| `/generating` | `ProtectedRoute` | `GeneratingPage` | Active generation/full-regeneration stepper & cancel view. |
| `/editor/:id` | `ProtectedRoute` | `EditorPage` | Interactive React Flow canvas, outline, chat, comments, snapshots, export. |
| `/memory` | `ProtectedRoute` | `MemoryPage` | Long-term agent memory manager & GDPR export. |
| `/admin` | `AdminRoute` | `AdminPage` | Admin user management, aggregate stats, and audit logs. |
| `/admin/config` | `AdminRoute` | `AdminPipelineConfigPage` | Runtime pipeline flag & model configuration studio. |
