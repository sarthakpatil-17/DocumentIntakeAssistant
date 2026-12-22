# DocuMind AI

**Legal & Contract Document Intelligence Platform** — a full-stack, multi-tenant document processing, hybrid semantic/keyword retrieval, evidence-grounded RAG Q&A, structured extraction, contract risk analysis, and document comparison system.

> **Disclaimer:** DocuMind AI provides AI-assisted document review and extraction outputs for informational and engineering demonstration purposes only. Its outputs do **not** constitute legal advice and should not replace qualified legal counsel.

---

## 1. Project Overview

DocuMind AI enables teams to securely ingest PDF and DOCX contracts into isolated workspaces, parse them asynchronously with OCR fallback for scanned pages, index chunks with vector embeddings and PostgreSQL full-text search, ask grounded natural-language questions with verbatim citations, extract structured contract intelligence, assess clauses and risks, and compare documents or versions side by side.

A legacy conversational intake workflow (`Personal Wishes Document`) from the repository's original prototype remains preserved at `/legacy` (frontend) and `/api/legacy/chat` (backend).

---

## 2. Problem Statement & Solution

**Problem:** Legal and contract review workflows rely heavily on unstructured PDFs and scanned DOCX files. Manual review is slow, error-prone, and lacks traceability. Generic LLM chat wrappers often hallucinate facts, mix data across tenants, leak sensitive documents to cloud providers, or skip verification against source text.

**Solution:** DocuMind AI addresses these challenges with a modular monolith built around strict engineering guarantees:

- **Tenant isolation & RBAC:** Every `/api/v1` resource is strictly scoped to an authenticated workspace with server-side role enforcement (`admin`, `reviewer`, `analyst`, `viewer`).
- **Data residency enforcement:** `local_only` workspaces hard-block cloud Gemini LLM and embedding calls before network initialization.
- **Evidence-first AI:** RAG Q&A, structured extraction, contract analysis, and document comparison verify verbatim source quotes against parsed document content and abstain when evidence is insufficient.
- **Async document pipeline:** Heavy PDF/DOCX parsing, OCR, chunking, and embedding run out-of-band in Celery workers with atomic leases, exponential-backoff retries, and stale-job recovery.
- **Append-only security auditing:** Authentication, authorization, upload, search, Q&A, extraction, and comparison events are recorded with request IDs and safe allowlisted metadata.

---

## 3. Features & Functionality

### Core Platform
- **Authentication & Session Security:** Argon2id password hashing, short-lived JWT access tokens (kept in memory in the browser), rotated opaque refresh tokens stored as SHA-256 hashes in HTTP-only cookies with reuse detection, and Redis-backed fixed-window auth rate limiting (with thread-safe in-memory fallback).
- **Workspace Management & RBAC:** Multi-workspace support, workspace creation/updates, member invitations, role changes (with last-admin protection), and per-workspace `data_residency_policy` (`local_only` vs. cloud-allowed).
- **Audit Logging:** Workspace-scoped, admin-only append-only activity log (`GET /api/v1/workspaces/{workspace_id}/audit-logs`).

### Document Processing & Intelligence
- **Secure Document Upload & Download Proxy:** Chunked 25 MB upload limit, `.pdf`/`.docx` extension & MIME alignment, magic-byte validation, encrypted PDF and 200-page guards, DOCX ZIP-bomb/macro/path-traversal checks, private S3-compatible storage (SeaweedFS locally / AWS S3 in cloud), and authenticated streaming downloads without exposing raw storage URLs or credentials.
- **Asynchronous Parsing & OCR:** Digital-first parsing via Docling (`do_ocr=False`), automatically triggering RapidOCR with Tesseract CLI fallback when pages contain sparse text or scanned images. Idempotent Celery lifecycle with atomic DB leases, automatic retries, manual retry endpoint, and smart frontend polling.
- **Parsed Content Viewer:** Inspect extracted pages, headings, paragraphs, and tables with page/block-type filtering and direct jump-to-page navigation from search, Q&A, extraction, contract analysis, and comparison views.
- **Hybrid Search (RRF):** Combines `pgvector` cosine similarity with PostgreSQL full-text search (`tsvector` / `websearch_to_tsquery` / `ts_rank_cd`, with phrase boosting and natural-language OR fallback) via Reciprocal Rank Fusion. Supports `hybrid`, `semantic`, and `keyword` modes.
- **Evidence-Grounded RAG Q&A:** Answers natural-language questions strictly from current non-deleted indexed document versions inside the workspace, attaches verified citations with page/section links, and abstains when evidence is insufficient.
- **Structured Information Extraction:** Extracts document title, type, organizations, people, dates, monetary values, topics, and section summaries with source quotes verified against parsed text.
- **Contract Intelligence & Risk Analysis:** Identifies clauses, obligations, deadlines, renewal/termination conditions, and potential risks with verbatim evidence quotes.
- **Document Comparison:** Deterministic diffing plus bounded LLM change classification comparing two documents or two versions of the same document with dual-document evidence verification.

### Legacy Prototype (Preserved)
- Conversational structured-state intake at `/legacy` backed by `POST /api/legacy/chat`.

---

## 4. Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 19, Vite 8, TypeScript, Tailwind CSS 4, `shadcn/ui` (Radix Slot, CVA, Lucide icons), React Router 7 |
| **Backend** | Python 3.12, FastAPI, Pydantic v2, `pydantic-settings`, SQLAlchemy 2, Alembic, Uvicorn |
| **Database** | PostgreSQL 16 with `pgvector` (`vector(768)` embeddings + `tsvector` full-text search) |
| **Queue & Cache** | Redis 7, Celery 5 |
| **Object Storage** | SeaweedFS (`chrislusf/seaweedfs:4.58`, S3-compatible gateway locally) / AWS S3 (production) |
| **Document Parsing & OCR** | Docling (`2.159.1`), RapidOCR (`rapidocr-onnxruntime`), Tesseract CLI (`tesseract-ocr`), `poppler-utils`, `pypdf` |
| **AI & Embeddings** | Google Gemini (`google-genai`), configurable `LLM_MODEL` (default `gemini-3.5-flash-lite`) & `EMBEDDING_MODEL` (default `gemini-embedding-001`, 768 dims), plus deterministic `mock` providers |
| **Auth & Security** | Argon2id (`argon2-cffi`), PyJWT (`HS256`/`HS384`/`HS512`), SHA-256 refresh token hashing |
| **Infrastructure** | Docker, Docker Compose (dev & standalone prod configs), Nginx |
| **Testing** | Pytest (backend, 190 tests), Node test runner + Vite SSR loader (frontend API tests, 6 tests), TypeScript (`tsc --noEmit`), ESLint |
| **Current Hosting** | Frontend deployed on Vercel; backend temporarily exposed during development via ngrok (not permanent production infrastructure) |

---

## 5. System Architecture

```text
                Browser (React + Vite + TypeScript + Tailwind)
                       |
                       | HTTPS (Bearer JWT + HttpOnly Refresh Cookie)
                       v
              FastAPI Backend (Non-root, JSON Logging, CORS, Rate Limit)
                |              |                  |
        +-------+              |                  +--------+
        v                      v                           v
  PostgreSQL 16           Redis 7                 Private S3 Storage
  + pgvector + FTS   (Celery broker,              (SeaweedFS locally /
  (users, workspaces, results, auth               AWS S3 in production,
   documents, pages,  rate limits)                no public object URLs)
   blocks, chunks,             ^
   audit_logs)                 |
                       Celery Worker
                       (Docling + RapidOCR + Tesseract,
                        chunking, embedding, non-root,
                        model cache volume)
                               |
                (Outbound HTTPS to Gemini API only when
                 provider=gemini and workspace policy allows)
```

For deeper architectural notes, see [docs/architecture/documind-architecture.md](docs/architecture/documind-architecture.md).

---

## 6. Project Directory Structure

```text
DocumentIntakeAssistant/
├── backend/
│   ├── alembic/                    # Alembic config & migrations (0001–0004)
│   │   └── versions/
│   │       ├── 0001_m1_foundation.py
│   │       ├── 0002_m2_ingestion_parsing.py
│   │       ├── 0003_m3_chunks_embeddings.py
│   │       └── 0004_m5_hybrid_search.py
│   ├── app/
│   │   ├── api/
│   │   │   ├── chat.py             # Legacy intake route (/api/legacy/chat)
│   │   │   ├── deps.py             # Auth, RBAC, workspace, storage, AI dependencies
│   │   │   └── v1/                 # auth, workspaces, documents, search, qa, audit
│   │   ├── core/                   # config, database, logging, rate_limit, security
│   │   ├── db/models.py            # SQLAlchemy ORM models
│   │   ├── models/                 # Legacy intake Pydantic models
│   │   ├── prompts/                # QA, extraction, contract, comparison prompts
│   │   ├── schemas/                # API request/response schemas
│   │   ├── services/               # Parsing (Docling/OCR), chunking, embeddings,
│   │   │                           # hybrid search, QA, extraction, contract analysis,
│   │   │                           # comparison, storage, upload validation, audit
│   │   ├── worker/celery_app.py    # Celery tasks (parse_version, index_version)
│   │   └── main.py                 # FastAPI app factory, CORS, health endpoints
│   ├── scripts/
│   │   └── verify_embedding_model.py
│   ├── tests/                      # 190 pytest unit/integration/security tests
│   ├── Dockerfile                  # Supports lean API & INSTALL_PARSER=true worker
│   ├── pytest.ini
│   ├── requirements.txt
│   └── requirements-parser.txt
├── docker/
│   └── postgres/init/01-init.sh    # pgvector extension & least-privilege runtime role
├── docs/
│   ├── AI_LOG.md
│   └── architecture/documind-architecture.md
├── frontend/
│   ├── src/
│   │   ├── components/             # UI primitives (shadcn/ui) & legacy components
│   │   ├── features/
│   │   │   ├── auth/               # AuthContext, ProtectedRoute
│   │   │   └── documents/          # Upload, badges, ParsedContentViewer, Intelligence,
│   │   │                           # ContractIntelligence, CompareDocuments modals
│   │   ├── layouts/AppLayout.tsx   # Sidebar, workspace switcher, responsive nav
│   │   ├── lib/                    # api.ts, format.ts, types.ts, utils.ts
│   │   ├── pages/                  # Dashboard, Documents, Search, QA, Members,
│   │   │                           # AuditLogs, Login, Register
│   │   ├── services/api.js         # Legacy chat API client
│   │   └── AppRouter.tsx
│   ├── tests/api.test.mjs          # Frontend API header, retry & error tests
│   ├── Dockerfile                  # Multi-stage Node build + Nginx serving SPA
│   ├── nginx.conf
│   ├── package.json
│   ├── tsconfig.json
│   └── vercel.json                 # SPA rewrite rules for Vercel
├── .env.example                    # Root Docker Compose env template
├── docker-compose.yml              # Local development stack
├── docker-compose.prod.yml         # Standalone production Compose configuration
└── README.md
```

---

## 7. Prerequisites

- **Docker & Docker Compose** (recommended for full stack with PostgreSQL 16 + `pgvector`, Redis 7, SeaweedFS, FastAPI, Celery worker, and frontend)
- **Python 3.12** (3.10+ supported) for running backend tests or local API directly
- **Node.js 22** (18+ supported) and **npm** for frontend development, checks, and builds
- Optional: a **Gemini API key** (required only when `LLM_PROVIDER=gemini` or `EMBEDDING_PROVIDER=gemini`; defaults safely to `mock`)

---

## 8. Local Installation

```bash
git clone https://github.com/sarthakpatil-17/DocumentIntakeAssistant.git
cd DocumentIntakeAssistant
```

Copy the environment templates (never commit real `.env` files):

```bash
cp .env.example .env
cp backend/.env.example backend/.env     # Optional: only when running backend outside Docker
cp frontend/.env.example frontend/.env   # Optional: only when running frontend outside Docker
```

---

## 9. Environment Variable Setup

Generate strong local secrets before starting Docker Compose:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"  # JWT_SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(24))"  # DB / S3 passwords & keys
```

Key environment variables (see [.env.example](.env.example), [backend/.env.example](backend/.env.example), and [frontend/.env.example](frontend/.env.example)):

| Category | Variable | Default / Example | Notes |
| --- | --- | --- | --- |
| Database | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | `documind`, `documind_owner`, `<secret>` | Migration owner role |
| Database | `APP_DB_USER`, `APP_DB_PASSWORD` | `documind_app`, `<secret>` | Least-privilege runtime role |
| Redis | `REDIS_PORT` | `6379` | Broker, result backend, rate limits |
| Storage | `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET` | `<secret>`, `<secret>`, `documind-artifacts` | SeaweedFS S3 credentials (no anonymous access) |
| App | `APP_ENV`, `DEBUG`, `LOG_LEVEL` | `development`, `false`, `INFO` | Set `APP_ENV=production` in prod |
| Auth | `JWT_SECRET_KEY` | `<min-32-char-secret>` | Required for issuing/verifying JWTs |
| Auth | `ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS` | `15`, `7` | Token lifetimes |
| Auth | `REFRESH_COOKIE_SECURE`, `REFRESH_COOKIE_SAMESITE` | `false`, `lax` | Must be `true` / `none` for cross-site HTTPS (e.g., Vercel → HTTPS backend); `true` / `lax` for same-site HTTPS prod |
| Auth | `ALLOW_PUBLIC_REGISTRATION` | `true` (`false` in prod) | Controls `/api/v1/auth/register` |
| Auth | `AUTH_RATE_LIMIT_ENABLED` | `true` | Limits login/register/refresh per IP |
| Proxy | `TRUST_PROXY_HEADERS`, `TRUSTED_PROXY_IPS` | `false`, `""` | Required when behind a trusted reverse proxy in prod |
| CORS | `CORS_ALLOWED_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` | Explicit origin list (HTTPS only in prod, never `*`) |
| Parsing | `STORAGE_MAX_UPLOAD_BYTES`, `MAX_PAGE_COUNT` | `26214400` (25 MB), `200` | Upload safety caps |
| OCR | `OCR_ENABLED`, `OCR_PRIMARY_ENGINE`, `OCR_FALLBACK_ENGINE` | `true`, `rapidocr`, `tesseract` | Digital-first with OCR fallback |
| AI | `LLM_PROVIDER`, `LLM_MODEL` | `mock`, `gemini-3.5-flash-lite` | `mock` (offline) or `gemini` |
| AI | `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSION` | `mock`, `gemini-embedding-001`, `768` | `mock` (offline) or `gemini` |
| AI | `GEMINI_API_KEY` | `""` | Required only when using Gemini |
| AI | `AUTO_INDEX_AFTER_PARSE` | `false` | Optional auto-indexing after parse |
| Frontend | `VITE_API_BASE_URL` | `http://localhost:8000` | Public API origin baked at build time |

> **Never commit `.env`, `.env.prod`, API keys, database credentials, JWT secrets, or tunnel tokens.**

---

## 10. Docker Startup Instructions

Start the full local stack (PostgreSQL 16 + `pgvector`, Redis 7, SeaweedFS, bucket init, Alembic migrations, FastAPI backend, Celery worker with Docling/OCR, and Nginx frontend):

```bash
docker compose up --build
```

Run detached and inspect status:

```bash
docker compose up -d --build
docker compose ps
```

Check health endpoints:

```bash
curl -fsS http://localhost:8000/health/live
curl -fsS http://localhost:8000/health/ready
curl -fsS http://localhost:5173/healthz
```

Default local ports:
- Frontend: `http://localhost:5173`
- Backend API: `http://localhost:8000`
- Swagger UI (non-production only): `http://localhost:8000/docs`
- SeaweedFS S3 gateway: `http://localhost:8333` (private creds required)

> **Data safety:** Never run `docker compose down -v` if you want to preserve PostgreSQL data, Redis state, SeaweedFS objects, or cached Docling models. Use `docker compose down` instead.

---

## 11. Running Backend & Frontend Outside Docker

### Backend (FastAPI)

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```

To run Alembic migrations against your configured `DATABASE_URL`:

```bash
cd backend
.venv/bin/alembic upgrade head
.venv/bin/alembic current
```

To run a Celery worker locally (requires parser dependencies and Redis/PostgreSQL/SeaweedFS):

```bash
cd backend
pip install -r requirements-parser.txt
.venv/bin/celery -A app.worker.celery_app:celery_app worker --loglevel=info --concurrency=1
```

### Frontend (React + Vite)

```bash
cd frontend
npm install
npm run dev
```

Frontend runs at `http://localhost:5173` (uses `VITE_API_BASE_URL`, defaulting to `http://127.0.0.1:8000` in dev mode).

---

## 12. Testing & Verification

### Backend Tests (Pytest)

Tests run deterministically with mock providers and SQLite-compatible fixtures without requiring external API keys:

```bash
cd backend
.venv/bin/pytest -v
```

Coverage spans baseline legacy intake, config/logging, auth/RBAC/workspace isolation, upload validation, Docling/OCR parsing & lifecycle, chunking/embeddings/indexing, hybrid search (RRF), RAG Q&A & accuracy, structured extraction, contract intelligence, document comparison, CORS preflight/origins, and production hardening.

### Frontend Verification

```bash
cd frontend
npx tsc --noEmit
npm run lint
npm run build
node --test tests/api.test.mjs
```

- `npx tsc --noEmit`: strict TypeScript checking across `src/`.
- `npm run lint`: ESLint check across `*.{js,jsx}`.
- `npm run build`: production Vite bundle into `frontend/dist/`.
- `node --test tests/api.test.mjs`: verifies auth/API/XHR/download headers (`ngrok-skip-browser-warning`, `Authorization`, `Content-Type`, `credentials: "include"`), 401 refresh retries, and network-error handling.

---

## 13. API Documentation & Endpoints

Interactive OpenAPI docs are enabled in development at `/docs` and `/redoc`, and automatically disabled when `APP_ENV=production`.

### Health & Status
| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/` | API name & version |
| `GET` | `/health` | Basic health, environment, and LLM provider |
| `GET` | `/health/live` | Liveness probe |
| `GET` | `/health/ready` | Readiness probe (PostgreSQL, Redis, object storage) |

### Authentication (`/api/v1/auth`)
| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/v1/auth/register` | Create user + private `local_only` workspace (Admin) |
| `POST` | `/api/v1/auth/login` | Authenticate, issue JWT + rotated refresh cookie |
| `POST` | `/api/v1/auth/refresh` | Rotate refresh token and issue new access token |
| `POST` | `/api/v1/auth/logout` | Revoke refresh token and clear cookie |
| `GET` | `/api/v1/auth/me` | Current user profile and workspace memberships |

### Workspaces & Audit (`/api/v1/workspaces`)
| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/v1/workspaces` | List user's workspaces |
| `POST` | `/api/v1/workspaces` | Create workspace |
| `GET` | `/api/v1/workspaces/{workspace_id}` | Get workspace details |
| `PATCH` | `/api/v1/workspaces/{workspace_id}` | Update name, residency policy, or default LLM (Admin) |
| `GET` | `/api/v1/workspaces/{workspace_id}/members` | List workspace members |
| `POST` | `/api/v1/workspaces/{workspace_id}/members` | Add member by email (Admin) |
| `PATCH` | `/api/v1/workspaces/{workspace_id}/members/{user_id}` | Update member role (Admin) |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/members/{user_id}` | Remove member (Admin) |
| `GET` | `/api/v1/workspaces/{workspace_id}/audit-logs` | List workspace audit events (Admin) |

### Documents, Search, Q&A & Intelligence
| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/v1/workspaces/{workspace_id}/documents` | Reserve document metadata + presigned PUT URL |
| `POST` | `/api/v1/workspaces/{workspace_id}/documents/upload` | Secure multipart upload + enqueue async parse |
| `GET` | `/api/v1/workspaces/{workspace_id}/documents` | List workspace documents (filter by status/type, paginated) |
| `GET` | `/api/v1/workspaces/{workspace_id}/documents/{doc_id}` | Get document metadata and versions |
| `DELETE` | `/api/v1/workspaces/{workspace_id}/documents/{doc_id}` | Soft-delete document (Admin) |
| `GET` | `.../versions/{ver_id}/status` | Processing & indexing status |
| `GET` | `.../versions/{ver_id}/parsed` | Parsed pages and blocks (`409` until completed) |
| `POST` | `.../versions/{ver_id}/retry` | Retry failed/stale parse job |
| `POST` | `.../versions/{ver_id}/index` | Enqueue chunking & embedding indexing job |
| `GET` | `.../versions/{ver_id}/chunks` | List paginated chunks and metadata |
| `GET` | `.../versions/{ver_id}/file` | Authenticated streaming download proxy |
| `GET` | `.../versions/{ver_id}/download-url` | Short-lived presigned GET URL |
| `POST` | `.../versions/{ver_id}/extract` | Structured document intelligence with evidence quotes |
| `POST` | `.../versions/{ver_id}/contract-analysis` | Clause, obligation, deadline & risk analysis |
| `POST` | `/api/v1/workspaces/{workspace_id}/documents/compare` | Compare two documents or versions |
| `POST` | `/api/v1/workspaces/{workspace_id}/search` | Hybrid semantic + keyword search (RRF) |
| `POST` | `/api/v1/workspaces/{workspace_id}/qa` | Evidence-grounded RAG question answering |

### Legacy Endpoint
| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/legacy/chat` | Preserved Personal Wishes conversational intake |

---

## 14. AI & RAG Workflow

1. **Ingestion & Parsing:** Uploaded PDF/DOCX files are validated and parsed asynchronously via Docling (with RapidOCR → Tesseract fallback for scanned pages) into structured `document_pages` and `document_blocks` with bounding-box/section metadata.
2. **Chunking & Embeddings:** Completed versions are chunked with overlap and source-block references, then embedded using `gemini-embedding-001` (768 dimensions, L2-normalized; task types `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`) or `MockEmbeddingProvider`.
3. **Hybrid Retrieval (RRF):** Search and Q&A fuse `pgvector` cosine similarity results with PostgreSQL full-text keyword matches (`tsvector` + `ts_rank_cd`) using Reciprocal Rank Fusion ($k = 60$), scoped strictly to the active workspace's current, non-deleted document versions.
4. **Grounded Generation & Verification:** Gemini (or Mock) generates answers, structured extractions, contract risk analyses, and comparison classifications. Verbatim quotes and citations are checked against source chunks/blocks, and the system abstains when supporting evidence is insufficient.
5. **Data Residency Guard:** Workspaces configured as `local_only` block cloud Gemini LLM and embedding calls with HTTP `409 Conflict` (`LLM_BLOCKED_LOCAL_ONLY` / `EMBEDDING_BLOCKED_LOCAL_ONLY`) prior to client initialization.

---

## 15. Database & Storage Architecture

- **PostgreSQL 16 + `pgvector`:**
  - Managed via Alembic migrations `0001_m1_foundation` through `0004_m5_hybrid_search`.
  - Uses a separate migration owner role (`POSTGRES_USER` / `DATABASE_URL_MIGRATE`) and least-privilege runtime role (`APP_DB_USER` / `DATABASE_URL`).
  - Core entities: `users`, `workspaces`, `workspace_memberships`, `refresh_tokens`, `documents`, `document_versions`, `document_pages`, `document_blocks`, `document_chunks` (`vector(768)` + generated/indexed `search_vector` `tsvector`), and append-only `audit_logs`.
- **Redis 7:** Serves as Celery broker (`/0`), Celery result backend (`/1`), and shared auth rate-limit store.
- **Object Storage (SeaweedFS / AWS S3):** Private workspace-prefixed keys (`workspaces/{workspace_id}/documents/{document_id}/v{n}/...`) with no anonymous access and API-proxied file downloads.

---

## 16. Security & Authentication

- **Password & Token Security:** Argon2id hashing, short-lived JWT access tokens stored in memory (not `localStorage`), opaque refresh tokens hashed with SHA-256 in the DB, rotation with family-wide reuse detection, and matching cookie attributes (`HttpOnly`, `Secure`, `SameSite`) on set and delete.
- **Workspace Isolation & RBAC:** Missing or unauthorized workspace IDs return `404 Not Found` to prevent ID enumeration; mutating endpoints enforce allowed workspace roles server-side.
- **Upload Hardening:** Streaming chunked size cap (ignores untrusted `Content-Length`), extension/MIME match, magic-byte inspection, encrypted PDF rejection, page cap, and DOCX ZIP-bomb/macro/path-traversal protection.
- **Production Hardening:** Fail-fast startup validation in both FastAPI and Celery when `APP_ENV=production` (blocks `DEBUG=true`, weak JWT secrets, wildcard/HTTP/localhost CORS origins, insecure cookies, and missing `TRUSTED_PROXY_IPS`), disabled OpenAPI docs in production, non-root containers, security response headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`), and strict allowlisted structured JSON logging.

---

## 17. Deployment Information

### Current Demo Setup (Temporary Tunnel)
- **Frontend:** Deployed on Vercel at `https://documind-ai-three-indol.vercel.app` (SPA rewrites configured in [frontend/vercel.json](frontend/vercel.json)).
- **Backend (temporary development exposure):** Currently running locally in Docker Compose and exposed temporarily through an ngrok tunnel. **ngrok is NOT permanent production infrastructure** — the tunnel URL requires the developer's local machine and Docker stack to remain running.
- Because ngrok's free tier returns an HTML interstitial (`ERR_NGROK_6024`) without CORS headers to browser requests lacking the bypass header, the frontend sends `ngrok-skip-browser-warning: true` and the backend explicitly allows it in `CORSMiddleware` `allow_headers`.
- For cross-site HTTPS sessions between Vercel (`vercel.app`) and a separate backend domain, set `REFRESH_COOKIE_SECURE=true` and `REFRESH_COOKIE_SAMESITE=none` on the backend.

### Production Deployment (`docker-compose.prod.yml`)
A standalone production Compose file is provided in [docker-compose.prod.yml](docker-compose.prod.yml) (intended behind a TLS reverse proxy / load balancer with managed PostgreSQL 16 + `pgvector`, Redis 7 with auth/TLS, and private AWS S3 with IAM):

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod config --quiet
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm migrate
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

For self-hosted private-network infrastructure (zero public DB/Redis/S3 ports), append `--profile local-infra`. Both `backend` and `frontend` bind strictly to `127.0.0.1` for termination by an external HTTPS reverse proxy.

---

## 18. Known Limitations & Future Improvements

- **Temporary backend hosting:** Local Docker + ngrok tunnel is only for demo/development; permanent cloud deployment of the backend, Celery worker, managed PostgreSQL, Redis, and S3 remains a future infrastructure step.
- **Cross-site refresh cookies with local tunnel:** When the Vercel frontend communicates with a different HTTPS domain (such as ngrok), `.env` must explicitly enable `REFRESH_COOKIE_SECURE=true` and `REFRESH_COOKIE_SAMESITE=none` for session refresh across page reloads.
- **Single-process legacy sessions:** `/api/legacy/chat` stores sessions in memory and is preserved solely for backward compatibility.
- **ESLint scope:** Current ESLint config targets `*.{js,jsx}`; TypeScript files are validated strictly via `npx tsc --noEmit`. Adding `typescript-eslint` would unify linting across `.ts`/`.tsx` files.
- **Worker scaling & queues:** Parsing (heavy CPU/memory) and indexing (lightweight I/O) currently share one Celery queue; separating queues is recommended before high-volume production traffic.
- **Automated E2E & observability:** Adding Playwright end-to-end browser tests, centralized log aggregation, and OpenTelemetry metrics/tracing would strengthen production operations.
- **Local LLM support:** `local_only` workspaces currently operate with `mock` providers in Release 1; integrating a self-hosted LLM/embedding runtime (e.g., Ollama) is a planned enhancement.

---

## AI-Assisted Development

AI coding tools assisted with architecture exploration, implementation, debugging, testing, and documentation. Usage is logged in [docs/AI_LOG.md](docs/AI_LOG.md).

---

## License

This project was created as a technical engineering project and portfolio demonstration.
