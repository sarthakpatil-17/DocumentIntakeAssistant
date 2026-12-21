# AI Development Log

## Milestone 0 — Baseline Stabilization & Hygiene (2026-12-21)
- Inspected full repository and created approved architecture blueprint at `docs/architecture/documind-architecture.md` with 10 explicit architectural refinements.
- Stabilized Python 3.12 runtime (`backend/.venv`), fixed missing `google-genai` dependency, added `pydantic-settings`.
- Added typed configuration (`app/core/config.py`) and structured JSON logging (`app/core/logging.py`).
- Refactored LLM provider instantiation to lazy FastAPI DI (`create_llm_provider`), eliminating import-time crash when `GEMINI_API_KEY` is absent under `LLM_PROVIDER=mock`.
- Preserved legacy Personal Wishes intake route under `/api/legacy/chat` and updated `frontend/src/services/api.js` to read `VITE_API_BASE_URL`.
- Fixed duplicated `SessionManager.update_state()` logic and aligned `StatePanel.jsx` confirmation logic for `additional_wishes`.
- Updated `README.md`, `backend/pytest.ini`, `backend/.env.example`, and `frontend/.env.example`.
- Added `backend/tests/test_m0_baseline.py` and executed all 40 existing baseline tests plus new M0 tests.

### M0 Review Corrections (2026-12-22)
- Converted `backend/requirements.txt` from UTF-16 LE to UTF-8 with zero NUL bytes and verified pip install and text diff.
- Changed default `Settings.llm_provider` from `"gemini"` to `"mock"` (Gemini remains available via explicit `LLM_PROVIDER=gemini`).
- Restored original architectural, workflow, state-semantics, validation, error-handling, and design-decision documentation in `README.md` alongside the DocuMind AI overview.
- Hardened `JsonFormatter` with an explicit `ALLOWED_LOG_FIELDS` allowlist (drops arbitrary/sensitive `extra` fields) and removed redundant `configure_logging()` call in `lifespan()`.

## Milestone 1 — Foundation: Infrastructure, DB, Auth/RBAC, Audit, Storage & Frontend Shell (2026-12-22)
- Added SQLAlchemy 2.0 ORM models (`workspaces`, `users`, `workspace_memberships`, `refresh_tokens`, `documents`, `document_versions`, `audit_logs`) and Alembic migration `0001_m1_foundation` with DB-level append-only triggers on `audit_logs`.
- Kept permanent `document_chunks` / `vector(768)` migration explicitly deferred pending live `gemini-embedding-001` API verification (`GEMINI_API_KEY` unavailable in this environment); added `backend/scripts/verify_embedding_model.py`.
- Implemented Argon2id password hashing, short-lived JWT access tokens, SHA-256 hashed rotating refresh tokens with reuse-detection family revocation, 4-role RBAC (`admin`, `reviewer`, `analyst`, `viewer`), strict workspace isolation, and append-only allowlisted audit logging.
- Implemented S3-compatible storage abstraction (`S3CompatibleStorageService` for MinIO/AWS S3 + `InMemoryStorageService` for tests) enforcing workspace-scoped keys and short-lived presigned URLs.
- Added Docker Compose stack (`postgres` pgvector:pg16, `redis:7-alpine`, `minio`, `minio-init`, `migrate`, `backend`, `worker`, `frontend`), Dockerfiles, Celery skeleton, and root/backend `.env.example` templates.
- Initialized React + TypeScript + Tailwind CSS v4 + `shadcn/ui` frontend foundation (`/login`, `/register`, `/`, `/documents`, `/members`, `/audit-logs`, and preserved `/legacy`).
- Added `backend/tests/test_m1_foundation.py` and verified all 57 backend tests (49 M0 + 8 M1 test suites) plus frontend `tsc --noEmit` and `vite build`.
- Replaced unavailable `minio/minio:latest` and `minio/mc:latest` images in `docker-compose.yml` with pinned `chrislusf/seaweedfs:4.58` (S3 gateway, private IAM-only config from env vars, persistent `seaweedfs_data` volume) and a `storage-init` service reusing the backend `boto3` adapter (`ensure_bucket()`). Updated `.env.example`, comments, and `README.md`.
