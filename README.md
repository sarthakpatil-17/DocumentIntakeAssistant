# DocuMind AI *(evolving from Document Intake Assistant)*

> **Current Status:** **Milestone 7 (Production Readiness & Stabilization)** — M0–M6.3 implemented and stabilized.
> **Architecture Blueprint:** [docs/architecture/documind-architecture.md](docs/architecture/documind-architecture.md)

DocuMind AI is evolving from the **Document Intake Assistant** prototype into a hybrid local/cloud **legal and contract document intelligence platform** built as a modular monolith: FastAPI, Celery, PostgreSQL 16 + `pgvector`, Redis 7, SeaweedFS (S3-compatible local storage) / AWS S3, Docling + OCR, LangGraph, and React/TypeScript/`shadcn/ui`.

The currently running application preserves the original conversational Personal Wishes Document intake workflow under **`/api/legacy/chat`** while DocuMind AI `/api/v1` capabilities are implemented incrementally.

> **Disclaimer:** This project currently generates a fictional document for demonstration purposes only. Future DocuMind AI outputs will be AI-assisted review aids, not legal advice, and should not replace qualified legal counsel.

---

## Current Features (Legacy Baseline Preserved)

- Conversational multi-turn document intake (`/api/legacy/chat`)
- Natural-language extraction using an LLM (`GeminiLLMProvider` or deterministic `MockLLMProvider`)
- Explicit structured state as the source of truth (`WishesState`)
- Correction of previously supplied information
- Clarification for ambiguous or incomplete responses
- Validation of LLM output before state updates
- Live structured-information preview
- Live generated document preview
- Graceful AI/provider error handling (`400`, `404`, `502`)
- Session-based conversations
- Deterministic document generation
- Typed environment configuration (`pydantic-settings`) defaulting safely to `LLM_PROVIDER=mock`
- Structured JSON logging restricted to an explicit allowlist of non-sensitive fields
- Automated backend tests (40 original baseline tests + Milestone 0 tests)

---

## Current Architecture

```text
                    React Frontend
                         |
              -------------------------
              |           |           |
            Chat      State Panel   Document
                                      Preview
                         |
                HTTP API (/api/legacy/chat)
                         |
                         v
                  FastAPI Backend
            (Config + Structured JSON Logging)
                         |
        -------------------------------------
        |          |          |             |
    LLM Service  State     Session     Conversation
                 Manager    Manager       Engine
        |          |
        |          v
        |    Structured State
        |     (Pydantic)
        |
        v
   LLM Provider Factory
   /                  \
Mock (default)       Gemini
                         |
                         v
                 Document Generator
```

### Core Design Principle

- The LLM is responsible for understanding natural language.
- The backend is responsible for controlling application state.
- The structured Pydantic state is the source of truth.
- The document is generated from the structured state rather than directly from conversation history.

This prevents conversation history from becoming the authoritative representation of the user's information.

---

## Tech Stack

### Current (Milestone 0)
- **Frontend:** React, Vite, Tailwind CSS, JavaScript, Fetch API
- **Backend:** Python 3.12, FastAPI, Pydantic v2, pydantic-settings, Uvicorn, python-dotenv, httpx
- **AI:** `google-genai` (Gemini, configurable `LLM_MODEL` defaulting to `gemini-2.5-flash`), provider abstraction, deterministic `MockLLMProvider` (default)
- **Testing:** Pytest

### Target Stack (Approved for Subsequent Milestones)
- See [docs/architecture/documind-architecture.md](docs/architecture/documind-architecture.md) for the full approved Milestone 0–9 roadmap (PostgreSQL 16 + `pgvector`, Celery + Redis 7, Docling + OCR, LangGraph, SeaweedFS/S3, React/TypeScript/`shadcn/ui`, Playwright, Docker Compose, AWS).

### Local Infrastructure (Docker Compose)

```bash
cp .env.example .env
# Populate POSTGRES_PASSWORD, APP_DB_PASSWORD, S3_ACCESS_KEY, S3_SECRET_KEY, and JWT_SECRET_KEY
docker compose up --build
```

Local object storage uses **SeaweedFS** (`chrislusf/seaweedfs:4.58`, pinned) with its S3-compatible gateway (`http://localhost:8333`, internal `http://seaweedfs:8333`). Credentials are loaded strictly from `S3_ACCESS_KEY` / `S3_SECRET_KEY` with **no anonymous identity** (buckets and objects are private by default). The `storage-init` service reuses the backend image and `boto3` `S3CompatibleStorageService.ensure_bucket()` to create the bucket idempotently before `backend` and `worker` start.

### Database Migrations

Alembic migrations live in `backend/alembic/versions/` (`0001_m1_foundation` through `0004_m5_hybrid_search`):

```bash
# Via Docker Compose (recommended; runs automatically via the `migrate` service)
docker compose exec backend alembic current

# Or locally against a configured DATABASE_URL
cd backend
.venv/bin/alembic upgrade head
.venv/bin/alembic current
```

### Operational Health & Production Deployment Prerequisites (Milestone 8.1–8.2)

> **Status note:** M8.2 implements production hardening in the repository (`.dockerignore`, standalone `docker-compose.prod.yml`, strict startup checks, trusted-proxy IP validation, disabled prod OpenAPI docs, Celery JSON logging & prod validation). The application is **not** yet publicly deployed or staging-verified under `APP_ENV=production`.

#### Development vs. Production Setup

| Aspect | Local Development (`docker-compose.yml`) | Production (`docker-compose.prod.yml`) |
| --- | --- | --- |
| Compose file | `docker compose up --build` | `docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build` |
| `APP_ENV` / `DEBUG` | `development` / `false` | Forced `production` / `false` |
| `REFRESH_COOKIE_SECURE` | `false` (HTTP localhost) | Forced `true` (HTTPS only) |
| `ALLOW_PUBLIC_REGISTRATION` | `true` | Defaults `false` (opt in explicitly) |
| OpenAPI (`/docs`, `/redoc`, `/openapi.json`) | Enabled | Disabled |
| Database / Redis / S3 | Bundled containers on host ports for dev convenience | Managed PostgreSQL/Redis/AWS S3 recommended; optional `--profile local-infra` stays strictly on private `internal: true` network with zero public ports |
| Entry points | `0.0.0.0:8000` (API), `0.0.0.0:5173` (UI) | Loopback only (`127.0.0.1:8000`, `127.0.0.1:8080`) behind external TLS reverse proxy |
| Build hygiene | Root, `backend/`, `frontend/` `.dockerignore` exclude `.env`, VCS, venvs, tests, caches, `dist/` | Same `.dockerignore` files; JSON log rotation (`20m` × `5`) & container resource limits |

#### Recommended Production Architecture

```text
Internet (HTTPS / TLS 1.2+)
          |
          v
  Reverse Proxy / Load Balancer (TLS termination, HSTS, security headers, rate limiting)
      |                                   |
      | / (SPA)                           | /api/* & /health/*
      v                                   v
  Frontend (Nginx, static dist)     Backend (FastAPI, non-root, no /docs)
                                      |         |          |
                          [Private VPC / Internal Network Only]
                                      |         |          |
                              +-------+         |          +-------+
                              v                 v                  v
                     PostgreSQL 16           Redis 7        Private S3 Storage
                     (+ pgvector)     (auth/TLS, broker     (AWS S3 + IAM role
                     managed + PITR    + result backend      or private S3 API)
                                       + rate limits)
                                                ^
                                                |
                                      Celery Worker (Docling + OCR,
                                      non-root, JSON logs, model cache,
                                      no inbound public ports)
                                                |
                                      (outbound HTTPS only for Gemini
                                       when workspace policy allows)
```

> **Networking rule:** PostgreSQL (`5432`), Redis (`6379`), and object storage (`8333`/`8888`/`9333` for SeaweedFS) must **never** be bound to public interfaces (`0.0.0.0`) or exposed outside the private network. Single-host Docker Compose alone does **not** provide multi-AZ high availability, automated backups, or TLS termination.

#### Required Production Environment Variables

Never commit real values or `.env` files. Supply secrets via a secrets manager (AWS Secrets Manager / SSM Parameter Store / Vault) or a protected `.env.prod` outside Git:

| Category | Variable | Production Requirement |
| --- | --- | --- |
| App | `APP_ENV` | `production` (enables fail-fast validation on FastAPI **and** Celery startup) |
| App | `DEBUG` | `false` |
| App | `LOG_LEVEL` | `INFO` (allowlisted structured JSON logger on both backend & worker) |
| Auth | `JWT_SECRET_KEY` | Random secret, `>= 32` chars (`python3 -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| Auth | `REFRESH_COOKIE_SECURE` | `true` (requires HTTPS) |
| Auth | `REFRESH_COOKIE_SAMESITE` | `lax` (same-site proxy) or `strict`; `none` only with `REFRESH_COOKIE_SECURE=true` |
| Auth | `ALLOW_PUBLIC_REGISTRATION` | `false` unless public self-signup is explicitly required |
| Auth | `AUTH_RATE_LIMIT_ENABLED` | `true` (Redis-backed fixed-window limits on `/login`, `/register`, `/refresh`) |
| Auth | `AUTH_LOGIN_RATE_LIMIT`, `AUTH_REGISTER_RATE_LIMIT`, `AUTH_REFRESH_RATE_LIMIT` | Defaults `20`, `10`, `60` req/min per IP |
| Proxy | `TRUST_PROXY_HEADERS` | `true` **only** behind a trusted reverse proxy |
| Proxy | `TRUSTED_PROXY_IPS` | Comma-separated IPs/CIDRs allowed to supply `X-Forwarded-For` (**required** when `TRUST_PROXY_HEADERS=true` in production) |
| CORS | `CORS_ALLOWED_ORIGINS` | Explicit non-empty `https://` origin list (never `*`, never `http://`, never `localhost`) |
| DB | `DATABASE_URL` | `postgresql+psycopg://<app_user>:<pw>@<private-host>:5432/<db>?sslmode=require` (least-privilege runtime role) |
| DB | `DATABASE_URL_MIGRATE` | Owner/migration role URL used exclusively by the `migrate` one-shot service |
| DB | `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | Defaults `5` / `10`; size across API + worker replicas to fit DB connection limits |
| Redis | `REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND` | Private Redis with auth/TLS (e.g., `rediss://:<pw>@<private-host>:6379/0`, `/1` for results) |
| Storage | `STORAGE_BUCKET` | Private bucket (Block Public Access enabled, SSE-S3/KMS encryption) |
| Storage | `STORAGE_USE_IAM` | `true` on AWS (ECS/EKS/EC2 IAM role); when `false`, `STORAGE_ACCESS_KEY` & `STORAGE_SECRET_KEY` are required |
| Storage | `STORAGE_ENDPOINT_URL` | Leave empty for AWS S3; set private endpoint only for S3-compatible storage |
| Storage | `STORAGE_REGION`, `STORAGE_CONNECT_TIMEOUT_SECONDS`, `STORAGE_READ_TIMEOUT_SECONDS` | Region (e.g., `us-east-1`), timeouts (defaults `5` / `30`) |
| AI | `LLM_PROVIDER` / `EMBEDDING_PROVIDER` | `gemini` (cloud) or `mock` (offline only); `GEMINI_API_KEY` required when `gemini` |
| AI | `LLM_MODEL` / `EMBEDDING_MODEL` | `gemini-3.5-flash-lite` / `gemini-embedding-001` (`EMBEDDING_DIMENSION=768`) |
| AI | `GEMINI_TIMEOUT_SECONDS` | Bounded timeout (default `60`) |
| Frontend | `VITE_API_BASE_URL` | Public `https://` API origin baked at build time (or same-origin `/api` behind reverse proxy) |

#### Storage, Database & Redis Requirements

- **Managed PostgreSQL 16 + `pgvector`:**
  - Enable `vector` extension (`CREATE EXTENSION IF NOT EXISTS vector;`).
  - Separate owner/migration role (`DATABASE_URL_MIGRATE`) from least-privilege runtime role (`documind_app`, append-only `INSERT`/`SELECT` on `audit_logs`).
  - Enforce TLS (`sslmode=require`) and private subnet placement.
- **Private S3-Compatible Object Storage:**
  - Prefer AWS S3 with **Block Public Access**, versioning, default encryption (SSE-S3 or SSE-KMS), lifecycle rules for multipart cleanup, and IAM role access (`STORAGE_USE_IAM=true`).
  - Never expose presigned URLs or raw SeaweedFS ports (`8333`, `8888`, `9333`) publicly; downloads remain proxied through the authenticated API.
- **Redis 7:**
  - Enable password/ACL authentication, TLS in transit, private networking only, and persistence (`appendonly yes` or managed Multi-AZ replication) if broker durability is needed.
- **Backups & Restoration:**
  - Enable automated daily PostgreSQL snapshots + point-in-time recovery (PITR); test restores periodically into an isolated database.
  - Manual logical backup: `pg_dump -Fc -h <host> -U <owner> -d <db> -f documind-$(date +%Y%m%d).dump`
  - Restore: `pg_restore -h <host> -U <owner> -d <db> --clean --if-exists documind-YYYYMMDD.dump`
  - Enable S3 bucket versioning and replication policy for uploaded document artifacts.

#### Production Compose, Migrations, Health Checks & Rollback

```bash
# 1. Validate standalone production Compose config (managed DB/Redis/S3)
docker compose -f docker-compose.prod.yml --env-file .env.prod config --quiet

# 2. Run Alembic database migrations using owner role credentials
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm migrate
docker compose -f docker-compose.prod.yml --env-file .env.prod exec backend alembic current

# 3. Build and start production services (bound to 127.0.0.1 behind TLS reverse proxy)
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build

# Optional: include self-hosted private-network DB/Redis/SeaweedFS (no public ports)
docker compose -f docker-compose.prod.yml --env-file .env.prod --profile local-infra up -d --build

# Rebuild/restart only the Celery worker without touching stateful services or volumes
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --no-deps --build worker

# 4. Verify health endpoints (local dev uses port 5173 for frontend; prod defaults to 8080)
curl -fsS http://127.0.0.1:8000/health/live
curl -fsS http://127.0.0.1:8000/health/ready
curl -fsS http://127.0.0.1:8080/healthz
docker compose -f docker-compose.prod.yml --env-file .env.prod exec worker \
  celery -A app.worker.celery_app:celery_app inspect ping --timeout=5

# 5. Rollback (application images) — never delete volumes
git checkout <previous-known-good-tag-or-sha>
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build backend worker frontend

# Rollback database migration (ONLY when safe and after taking a verified backup)
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm migrate alembic downgrade -1
```

> **Safety rule:** Never run `docker compose down -v` in any environment with persistent data.

#### Remaining External Infrastructure & Staging Prerequisites

1. Provision managed PostgreSQL 16 + `pgvector` (Multi-AZ, PITR, TLS, separate owner vs. runtime role), managed Redis 7 (auth/TLS), and private encrypted/versioned AWS S3 bucket + IAM role.
2. Deploy TLS termination / reverse proxy (HTTPS, HSTS, CSP, `client_max_body_size >= 26m` for 25 MB uploads, and `--proxy-headers` / exact `TRUSTED_PROXY_IPS`).
3. Configure centralized log aggregation, uptime/latency/error alerting, and scheduled DB restore drills.
4. Separate Celery queues/concurrency for heavy parsing vs. lightweight indexing tasks before high-volume traffic.
5. Run a full end-to-end staging smoke test under `APP_ENV=production` (auth/cookies, upload → parse → index → search → Q&A → contract analysis → comparison, `/docs` returning `404`, CORS enforcement) before public cutover.

### Document Ingestion, Parsing & OCR (Milestone 2)

- **Upload & Download Proxy:** `POST /api/v1/workspaces/{wid}/documents/upload` enforces chunked 25 MB size limits, `.pdf`/`.docx` extension + MIME alignment, magic-byte checks, PDF encryption & 200-page limits, and DOCX ZIP-bomb/macro/path-traversal guards before storing privately in SeaweedFS. `GET .../versions/{vid}/file` streams downloads safely through the API (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`) without exposing raw SeaweedFS URLs or credentials.
- **Worker-Only Parser Dependencies:** `backend/Dockerfile` uses `ARG INSTALL_PARSER=false` so the FastAPI image stays lean; only `worker` builds with `INSTALL_PARSER=true`, installing `backend/requirements-parser.txt` (`docling==2.159.1`, `rapidocr-onnxruntime==1.4.4`) plus `tesseract-ocr`, `tesseract-ocr-eng`, `poppler-utils`, `libgl1`, and `libglib2.0-0`. Model weights cache in the `docling_models_cache` Docker volume.
- **Digital-First Parsing + OCR Fallback:** Digital PDFs are parsed with `do_ocr=False` first; OCR triggers deterministically only when average non-whitespace chars/page `< OCR_MIN_CHARS_PER_PAGE` (50) or an image page has `< 20` chars. Primary OCR is **RapidOCR**, falling back automatically to **Tesseract CLI** if RapidOCR fails or returns empty text.
- **Idempotent Celery Lifecycle:** `documind.documents.parse_version` uses atomic DB lease claiming (`processing_run_id`, `processing_lease_owner`, `processing_lease_expires_at`), transactional page/block replacement, exponential backoff auto-retries (max 2 for transient errors), and stale-job recovery (`>= 10 min`).
- **Status, Parsed & Retry APIs:** `GET .../status`, `GET .../parsed` (`409` until `completed`; supports `?page=`, `?block_type=`, `?limit=`, `?offset=`), and `POST .../retry` (`admin`/`reviewer`/`analyst`).
- **Embedding Gate:** `document_chunks` and `vector(768)` remain intentionally deferred until live `gemini-embedding-001` API verification succeeds.

---

## Repository Structure

```text
DocumentIntakeAssistant/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   └── chat.py              # Legacy intake route (/api/legacy/chat)
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   ├── config.py            # Typed pydantic-settings configuration
│   │   │   └── logging.py           # Allowlisted structured JSON logger
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   ├── chat.py
│   │   │   ├── llm.py
│   │   │   └── state.py
│   │   ├── prompts/
│   │   │   ├── __init__.py
│   │   │   └── extraction.py        # Shared extraction system prompt
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   ├── conversation.py
│   │   │   ├── document_generator.py
│   │   │   ├── llm_service.py       # LLMProvider, Gemini, Mock, factory
│   │   │   ├── session_manager.py   # Delegates updates to StateManager
│   │   │   └── state_manager.py
│   │   ├── __init__.py
│   │   └── main.py                  # FastAPI app factory & /health
│   ├── tests/
│   │   ├── test_conversation.py     # 13 tests
│   │   ├── test_document.py         # 7 tests
│   │   ├── test_llm_service.py      # 4 tests
│   │   ├── test_llm_validation.py   # 6 tests
│   │   ├── test_session_manager.py  # 10 tests
│   │   └── test_m0_baseline.py      # M0 config, logging, factory & API tests
│   ├── .env.example
│   ├── .gitignore
│   ├── pytest.ini
│   └── requirements.txt
├── frontend/
│   ├── public/
│   ├── src/
│   │   ├── components/
│   │   │   ├── Chat.jsx
│   │   │   ├── DocumentPreview.jsx
│   │   │   └── StatePanel.jsx
│   │   ├── services/
│   │   │   └── api.js               # Reads VITE_API_BASE_URL -> /api/legacy/chat
│   │   ├── App.css
│   │   ├── App.jsx
│   │   ├── index.css
│   │   └── main.jsx
│   ├── .env.example
│   ├── .gitignore
│   ├── eslint.config.js
│   ├── index.html
│   ├── package.json
│   └── vite.config.js
├── docs/
│   ├── architecture/
│   │   └── documind-architecture.md
│   └── AI_LOG.md
├── .gitignore
└── README.md
```

---

## Prerequisites

- Python 3.10+ (tested on Python 3.12)
- Node.js 18+ and npm
- Optional: a Gemini API key (only required when `LLM_PROVIDER=gemini`)

---

## Backend Setup

```bash
cd backend
python3 -m venv .venv

# macOS / Linux:
source .venv/bin/activate

# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### Environment Variables

Create `backend/.env` from `backend/.env.example`.

By default, the backend uses **`LLM_PROVIDER=mock`**, so it starts and passes all tests without a `GEMINI_API_KEY`.

To enable Gemini cloud extraction:

```env
LLM_PROVIDER=gemini
LLM_MODEL=gemini-2.5-flash
GEMINI_API_KEY=your_gemini_api_key_here
```

Never commit `.env` files or API keys to Git.

### Run the Backend

From `backend/`:

```bash
uvicorn app.main:app --reload
```

- Backend URL: `http://127.0.0.1:8000`
- Health check: `http://127.0.0.1:8000/health`
- Swagger docs: `http://127.0.0.1:8000/docs`

---

## Frontend Setup

```bash
cd frontend
cp .env.example .env
npm install
npm run dev
```

Frontend runs at `http://localhost:5173`. Set `VITE_API_BASE_URL` in `frontend/.env` if the backend runs on a different origin.

---

## Running Tests

From `backend/`:

```bash
.venv/bin/python -m pytest -v
```

### Testing Strategy

Tests use deterministic assertions and the mock LLM provider so CI and local checks never depend on external APIs:

```text
State & Session
├── Initial state & isolation
├── Field updates (including has_additional_wishes)
└── Corrections

Conversation
├── Missing fields
├── Complete state
└── Additional wishes

LLM & Validation
├── Valid response
├── Malformed response
├── Wrong field types
└── Clarification response

Document Generation
├── Partial document
├── Complete document
└── Explicitly empty sections

M0 Configuration, Logging & Legacy API
├── Default mock provider without GEMINI_API_KEY
├── Explicit Gemini requires GEMINI_API_KEY
├── Allowlisted JSON logging (drops sensitive extra fields)
├── /health response safety
└── /api/legacy/chat (new session, 400 empty, 404 missing)
```

---

## Legacy API

### `POST /api/legacy/chat`

Processes a user message and returns the updated conversation state.

**Request**
```json
{
  "session_id": null,
  "message": "My name is Sarthak Patil."
}
```

**Response**
```json
{
  "session_id": "example-session-id",
  "assistant_message": "What is your home address?",
  "state": {
    "full_name": "Sarthak Patil",
    "home_address": null,
    "covers_worldwide_assets": null,
    "has_children": null,
    "children": [],
    "executor": {
      "name": null,
      "relationship": null
    },
    "specific_gifts": null,
    "has_additional_wishes": null,
    "additional_wishes": null
  },
  "document": "..."
}
```

### `GET /health`

Returns service health, environment name, and active `llm_provider` without exposing secrets.

---

## Conversation Flow

A typical conversation looks like:

```text
User:      My name is Sarthak Patil.
Assistant: What is your home address?
User:      My address is ...
Assistant: Should this document cover your assets worldwide?
User:      Yes.
Assistant: Do you have any children?
User:      No.
Assistant: Who would you like to name as your executor?
```

Users can also supply multiple pieces of information in one message (for example, `"My name is Sarthak Patil and I don't have any children."`). The system extracts the available fields and continues asking for what is still missing.

---

## State Management

The application maintains structured state using Pydantic models:

```python
class WishesState(BaseModel):
    full_name: Optional[str] = None
    home_address: Optional[str] = None
    covers_worldwide_assets: Optional[bool] = None
    has_children: Optional[bool] = None
    children: list[str] = Field(default_factory=list)
    executor: Executor = Field(default_factory=Executor)
    specific_gifts: Optional[list[str]] = None
    has_additional_wishes: Optional[bool] = None
    additional_wishes: Optional[str] = None
```

Explicit semantics:
- `None` means unknown or unconfirmed.
- An empty list (`[]`) represents an explicitly confirmed empty collection.
- Boolean values represent confirmed yes/no answers.

Conversation history is not treated as the source of truth.

---

## LLM Provider Design & Validation

LLM interactions sit behind a provider abstraction initialized lazily through `create_llm_provider()`:

```text
LLMProvider
    ├── MockLLMProvider    (default; deterministic local/test substitute)
    └── GeminiLLMProvider  (cloud; enabled via LLM_PROVIDER=gemini)
```

LLM output is treated as untrusted external input:

```text
LLM Response -> Pydantic Validation -> (Invalid => 502 Error)
                                    -> Validated Updates -> State Manager -> Structured State
```

- **Ambiguity & Clarification:** When a response is ambiguous or contradictory, uncertain data is not applied to state; the assistant asks a clarification question instead.
- **Corrections:** Updating a previously supplied field overwrites the state value and deterministically regenerates the draft document.

---

## Document Generation

The document is generated deterministically from `WishesState` — the LLM does not directly write the final document:

```text
Natural Language -> LLM -> Validated Structured State -> Document Generator -> Draft Document
```

The generated draft is explicitly labeled as fictional and not legal advice.

---

## Error Handling

- **Empty user message:** `400 Bad Request`
- **Unknown session:** `404 Not Found`
- **LLM/provider failure or invalid LLM response:** `502 Bad Gateway` with a safe error message (raw provider details and secrets are never returned)

---

## AI-Assisted Development

AI coding tools have been used for architecture exploration, code generation, debugging, test generation, API design, UI implementation, and documentation. Usage is recorded in [docs/AI_LOG.md](docs/AI_LOG.md).

---

## Current Limitations (Addressed in Milestones 1–9)

- Legacy sessions are stored in memory (single-process, non-persistent)
- No authentication, RBAC, or workspace isolation yet
- No persistent database, object storage, or background workers yet
- No API rate limiting yet
- Legacy output is a fictional demo document, not a real legal document
- No production-grade distributed observability yet

---

## Design Decisions

- **Why structured state instead of conversation history?** History is context, not a reliable database. When users correct earlier answers, structured state guarantees one authoritative value.
- **Why validate LLM output?** Model output is probabilistic and untrusted. Pydantic provides a deterministic boundary before data reaches application state.
- **Why separate document generation from the LLM?** Deterministic rendering ensures drafts reflect confirmed state without inventing new facts.
- **Why use a provider abstraction?** It enables switching between `mock`, Gemini, and future local providers (Ollama in Release 2) without changing application logic.

---

## License

This project was created as a technical engineering project/demo.
