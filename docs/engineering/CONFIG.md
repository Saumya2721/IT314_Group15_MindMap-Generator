# Configuration

`.env.example` files list names and safe example values only. Real keys never go in git.

## Backend (`backend/.env`)

| Variable | Secret | Purpose |
| --- | --- | --- |
| `APP_ENV` | No | Environment name, `development` by default. |
| `FRONTEND_URL` | No | Allowed frontend origin for CORS and OAuth/cookie redirects (`http://localhost:3000` in Vite dev). |
| `DATABASE_URL` | Yes | PostgreSQL connection string for asyncpg pool (`session` or `transaction` pooler). |
| `SUPABASE_URL` | No | Supabase API URL. Local value comes from `supabase status`. |
| `SUPABASE_ANON_KEY` | No | Public key, subject to Row Level Security. |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes | Bypasses Row Level Security. Server only; never in the frontend, logs, or a commit. |
| `SUPABASE_JWT_SECRET` | Yes | Optional local HS256 JWT verification secret. |
| `REDIS_URL` | No | Redis connection URL for ARQ job queue and distributed rate limiting (S3-BE5). |
| `INTERNAL_SERVICE_KEY` | Yes | Shared secret protecting `/internal/*` callback, memory, and config routes. |
| `PIPELINE_CONFIG_SERVICE_KEY` | Yes | Dedicated service key or IP allowlist (`PIPELINE_CONFIG_WORKER_IPS`) for `/internal/config`. |
| `EXPORT_CONVERTER_URL` | No | Headless export microservice endpoint (optional external converter; `EXPORT_TIMEOUT_SECONDS` configures timeout). |
| `MEMORY_PER_USER_LIMIT` | No | Per-user `agent_memories` cap (`200` by default). |
| `RATE_LIMIT_GENERATE`, `RATE_LIMIT_REGENERATE`, `RATE_LIMIT_CHAT` | No | Per-user/minute rate-limit quotas (`10`, `20`, `30` by default). |
| `COOKIE_SECURE`, `COOKIE_SAMESITE` | No | Cookie security settings for `access_token` / `refresh_token`. |

## LLM (`llm/.env`)

| Variable | Secret | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | No | Model provider (`groq`, `openai`, `openrouter`, `gemini`, or `mock`). |
| `LLM_MODEL` | No | Model name (e.g. `llama-3.3-70b-versatile`). |
| `GOOGLE_API_KEY` / `GEMINI_API_KEY` | Yes | Google Gemini API key for chat/generation and Vision image extraction (`gemini-2.5-flash` / `gemini-2.5-pro`). |
| `GROQ_API_KEY` | Yes | Groq API key for fast inference models. |
| `OPENROUTER_API_KEY` | Yes | OpenRouter API key for multi-model fallback/routing. |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` / `EMBEDDING_DIMENSION` | No | Embedding backend (`cloudflare`, `fastembed`, `huggingface`) and native vector size (e.g. `384`). |
| `CLOUDFLARE_ACCOUNT_ID` / `CLOUDFLARE_API_TOKEN` | Yes | Cloudflare Workers AI credentials when `EMBEDDING_PROVIDER=cloudflare`. |
| `TAVILY_API_KEY` | Yes | Web search API key. |
| `OPENALEX_EMAIL` / `OPENALEX_API_KEY` / `SCHOLAR_API_KEY` | Optional/Yes | Academic search tool credentials (`scholar` / OpenAlex fallback). |
| `REDIS_URL` | No | Redis connection for ARQ worker queue and research subgraph cache (S3-A2). |
| `BACKEND_BASE_URL` / `INTERNAL_SERVICE_KEY` | No / Yes | Backend callback base URL and shared secret for `/internal/*` endpoints. |
| `PIPELINE_CONFIG_SERVICE_KEY` | Yes | Service key for worker polling of `GET /internal/config`. |
| `LANGSMITH_TRACING` | No | LangSmith tracing toggle (`true`/`false`, defaults to `false` for hermetic CI). |
| `LANGSMITH_API_KEY` | Yes | LangSmith API key for pipeline observability (S3-OBS). |
| `LANGSMITH_PROJECT` | No | LangSmith project name (`mindweave-dev` or `mindweave-prod`). |
| `LANGSMITH_ENDPOINT` | No | LangSmith API endpoint URL. |
| `RESEARCH_ENGINE` | No | Research execution mode (`subgraph` or `inline`, S3-A2). |
| `RESEARCH_SUBGRAPH_TIMEOUT_S` / `RESEARCH_MAX_ROUNDS` / `RESEARCH_CACHE_TTL_S` | No | Bounds and cache TTL for the LangGraph research subgraph. |
| `IMAGE_EXTRACTOR` | No | Primary image extractor (`gemini`, `openrouter`, or `tesseract`, S3-L6). |
| `ENABLE_TWO_PASS` | No | Enables two-pass outline -> expansion synthesis when configured. |

Timeouts and retry limits have defaults in `llm/mindmap_llm/config.py` (see `llm/.env.example` for full options).

## Frontend (`frontend/.env`)

`VITE_API_URL`, `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY`. Leave `VITE_API_URL` empty in local Vite development to use the proxy in `vite.config.js`. Only public values belong here, because Vite bundles them into the page.

## CI

CI uses a local Supabase started inside the job, never a hosted project, and needs no repository secrets. Add any future deployment secrets under Settings → Secrets and variables → Actions.
