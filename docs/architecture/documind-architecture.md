# DocuMind AI — Approved Architecture & Migration Blueprint

**Status:** APPROVED (with 10 refinements incorporated below)
**Source Baseline Commit:** `6f6a580`
**Target Product:** DocuMind AI — Legal & Contract Document Intelligence Platform
**Deployment Model:** Hybrid (local-first Docker Compose + AWS cloud integration)

---

## Approved Architectural Refinements (Binding)

1. **Modular monolith architecture:** FastAPI, Celery worker(s), PostgreSQL 16 + `pgvector`, Redis 7, MinIO/S3, Docling, OCR, LangGraph, and React/TypeScript/`shadcn/ui`. No unnecessary microservices.
2. **Legacy compatibility:** Preserve the existing Personal Wishes intake route temporarily under `/api/legacy/chat`, retaining all 40 existing backend unit tests.
3. **LLM providers & baseline model:** Gemini is the initial cloud provider with an environment-configurable `LLM_MODEL` defaulting to `gemini-2.5-flash` (subject to model availability verification). `MockLLMProvider` remains for deterministic offline development/testing. Ollama/vLLM local inference is deferred to Release 2.
4. **Release 1 contract profiles:** Exactly **5** extraction profiles: `NDA`, `MSA`, `Employment Agreement`, `Commercial Lease`, and `Generic Contract`.
5. **Workspace roles (RBAC):** Four roles: `Admin`, `Reviewer`, `Analyst`, and `Viewer`.
6. **Local-only workspaces in Release 1:** Hard-block all cloud LLM and embedding calls for `local_only` workspaces. Until Ollama is added in Release 2, provide deterministic processing (parsing, structural metadata, rule checks) and clearly indicate that AI inference is unavailable.
7. **Refined evidence verification tiers:**
   - **Exact** and **normalized-exact** matches may be automatically verified (`evidence_verified = true`).
   - **Fuzzy matches** remain **candidates requiring human verification** (`evidence_verified = false`, `review_status = pending`).
   - **Unmatched evidence** triggers **mandatory review** (`unverified_evidence` finding).
8. **Embedding consistency:** Finalize the exact embedding model and vector dimension **before** applying the Milestone 1 database migration; keep `Settings.embedding_dimension` and the PostgreSQL `VECTOR(N)` column strictly synchronized.
9. **Earlier frontend foundation:** Introduce the React/TypeScript/`shadcn/ui` foundation and basic API integration during **M1/M2**. Keep **M6** focused on the complete document workspace, evidence highlighting viewer, and HITL review experience.
10. **Prompt-injection evaluation target:** **0% attack success rate** on the defined adversarial evaluation set.

---

## High-Level System Architecture

```text
React 19 + TypeScript + Tailwind v4 + shadcn/ui
          │
          ▼  HTTP/JSON (JWT + Workspace Scope)
FastAPI Backend (Modular Monolith — Shared Python Package)
  ├── Auth / RBAC (Admin, Reviewer, Analyst, Viewer)
  ├── REST /api/v1  (+ temporary /api/legacy/chat)
  ├── RAG Hybrid Search (pgvector + Postgres tsvector RRF)
  └── Enqueues background jobs & serves presigned MinIO/S3 URLs
          │
          ▼  Redis 7 Broker
Celery Worker (Same Codebase)
  ├── Docling Layout-Aware Parsing + OCR Fallback
  ├── LangGraph Checkpointed Pipeline + HITL interrupt()
  ├── Deterministic Rules & Evidence Verification
  └── Deterministic DOCX / PDF Report Generation
          │
          ├── PostgreSQL 16 + pgvector (Data, Vectors, Checkpoints, Append-Only Audit Log)
          └── Object Storage: MinIO (local) / AWS S3 (cloud)
```

---

## Core Design Principles

- **Structured state is authoritative** — never raw chat history or free-form LLM text.
- **Deterministic vs. probabilistic split** — file validation, hashing, evidence matching, missing-field checks, date/numeric consistency, diffing, RBAC, audit logging, and report rendering remain deterministic code.
- **Model confidence is NOT proof of correctness** — raw confidence scores are stored as uncalibrated triage signals only.
- **No unsupported legal conclusions** — all outputs are grounded observations for counsel review, with explicit abstention when evidence is absent or ambiguous.
- **Zero test loss** — all 40 baseline tests are preserved and executed on every milestone.
- **No secret leakage** — `.env` files are gitignored; secrets flow through `pydantic-settings` locally and AWS Secrets Manager in cloud.

---

## Component Classification

| Component | Release | Purpose |
|---|---|---|
| React + TypeScript + Tailwind v4 + `shadcn/ui` | R1 (foundation M1/M2, full workspace M6) | Type-safe UI, split-pane PDF viewer, evidence overlays, HITL review |
| FastAPI + Pydantic v2 | R1 | API server, OpenAPI schema, untrusted LLM output validation |
| SQLAlchemy 2.0 + Alembic | R1 | Relational persistence & repeatable schema migrations |
| PostgreSQL 16 + `pgvector` | R1 | Transactional state, hybrid FTS + vector search, LangGraph checkpoints, audit log |
| Redis 7 + Celery Worker | R1 | Async parsing, OCR, LangGraph workflows, reports, rate limiting |
| Docling + OCR fallback | R1 | Layout-aware PDF/DOCX parsing with page numbers & bounding boxes |
| LangGraph (`langgraph-checkpoint-postgres`) | R1 | Stateful, resumable document processing with `interrupt()` HITL gate |
| `LLMProvider` (`gemini` + `mock`) | R1 | Config-driven cloud + deterministic offline provider (`gemini-2.5-flash` baseline) |
| Local inference (`Ollama` / vLLM) | R2 | Air-gapped / `local_only` AI inference |
| MinIO (local) / AWS S3 (cloud) | R1 (MinIO), R3 (S3) | Immutable source documents, thumbnails, generated reports |
| Document comparison & version diff UI | R2 (schema in R1) | Clause/field/text redline across contract versions |
| Report export (`python-docx`, MD, JSON) | R1 (`WeasyPrint` PDF in R2) | Deterministic dossiers with evidence citations & disclaimers |
| Auth (Argon2id + JWT/refresh), RBAC, audit log | R1 (OIDC/RLS in R2) | 4-role workspace isolation & append-only audit trail |
| Docker Compose | R1 | Local-first reproducible dev & self-hosted stack |
| AWS Deployment (ECS Fargate, RDS, ElastiCache, S3) | R3 | Cloud half of hybrid deployment |
| Pytest + Playwright + Golden Eval Harness | R1 (`pytest` + eval), R2 (`Playwright` CI) | Automated regression, security isolation, and AI quality gates |

---

## Release 1 Contract Profiles & RBAC

**Contract Extraction Profiles (R1):**
1. `nda` (Non-Disclosure Agreement)
2. `msa` (Master Services Agreement)
3. `employment` (Employment Agreement)
4. `commercial_lease` (Commercial Lease)
5. `generic_contract` (Generic Contract fallback)

**Workspace Roles:**
| Role | View / RAG | Upload / Reports | Edit / Approve HITL | Manage Members / Audit Logs |
|---|:---:|:---:|:---:|:---:|
| `Admin` | Yes | Yes | Yes | Yes |
| `Reviewer` | Yes | Yes | Yes | No |
| `Analyst` | Yes | Yes | No | No |
| `Viewer` | Yes | No | No | No |

---

## Refined Evidence Verification Rules

1. **Exact match** (verbatim substring on cited page block) → `match_method = "exact"`, `evidence_verified = true` (auto-verified).
2. **Normalized-exact match** (whitespace/ligature/hyphenation/Unicode normalized exact match) → `match_method = "normalized_exact"`, `evidence_verified = true` (auto-verified).
3. **Fuzzy match** (high similarity on OCR/noisy text) → `match_method = "fuzzy_candidate"`, `evidence_verified = false`, `review_status = "pending"` (**requires human verification**).
4. **Unmatched evidence** → `match_method = "unverified"`, `evidence_verified = false`, creates `unverified_evidence` finding (**mandatory review**).

---

## Key Evaluation Targets (Golden Legal Dataset)

- Document classification macro-F1: **≥ 90%**
- Field extraction normalized/token-F1: **≥ 85%** (parties/dates **≥ 90%**)
- Evidence grounding verification rate: **≥ 95%** (0% silently passed unverified quotes)
- Evidence page/span precision: **≥ 90%**
- Missing-field detection F1 (deterministic): **≥ 95%**
- Contradiction detection: **≥ 80% recall / ≥ 85% precision**
- RAG citation precision: **≥ 90%**
- RAG abstention on unanswerable queries: **≥ 90%**
- Prompt-injection **attack success rate: 0%** on adversarial eval set

---

## Ordered Milestone Plan

- **M0 — Baseline Stabilization & Hygiene (R1):** Clean Python 3.12 venv, fix missing `google-genai`, typed `pydantic-settings` config & JSON logging, lazy provider factory (no crash without `GEMINI_API_KEY` when `LLM_PROVIDER=mock`), legacy route under `/api/legacy/chat`, README/`pytest.ini`/docs cleanup, execute all 40 existing tests + M0 smoke tests.
- **M1 — Infrastructure, Database, Auth/RBAC & Frontend Foundation (R1):** Finalize embedding model & vector dimension **before** migration; Docker Compose (`postgres`+`pgvector`, `redis`, `minio`, `backend`, `worker`, `frontend`); SQLAlchemy 2.0 + Alembic schema; Argon2id + JWT/refresh auth; 4-role RBAC; workspace isolation; append-only audit log; MinIO storage; initialize React/TS/`shadcn/ui` shell + auth/API integration.
- **M2 — Document Ingestion, Docling Parsing, OCR & Basic Upload UI (R1):** PDF/DOCX upload API with magic-byte/size/zip-bomb checks, Celery Docling + OCR fallback, pages/blocks/normalized bboxes, `pgvector` + `tsvector` chunks, deterministic `local_only` mode messaging, frontend document list + upload + job status view.
- **M3 — LangGraph Workflow, 5 Contract Profiles, Extraction & Verification (R1):** Checkpointed LangGraph pipeline, 5 contract schemas, refined 4-tier evidence verification, deterministic missing-field/consistency checks, dual-span-gated contradiction check, `interrupt()` HITL gate, `local_only` hard-block of cloud calls.
- **M4 — HITL Review API & Deterministic Report Export (R1):** Review queue, field edit/approve/reject, classification override, finding resolution, checkpoint resume, immutable `review_actions`, `python-docx`/MD/JSON exports with disclaimer & evidence appendix.
- **M5 — Hybrid RAG Q&A with Grounded Citations (R1):** SQL workspace-scoped `pgvector` + `tsvector` RRF search, abstention gate, strict citation validator, Q&A thread APIs.
- **M6 — Full Document Workspace & Review Experience (R1):** Split-pane PDF viewer with bbox evidence highlight overlays, structured extraction & findings panels, HITL review workflow UI, RAG drawer with jump-to-page citations, report download & admin audit log views.
- **M7 — PDF Export, Comparison, Version History & Local Ollama (R2):** WeasyPrint PDF dossier, deterministic `v1` vs `v2` diff + grounded summary, SSE progress stream, optional Ollama `local-llm` Compose profile, Postgres RLS hardening.
- **M8 — Playwright E2E, Golden Eval Harness & Observability (R2):** Adversarial prompt-injection suite (0% ASR target), golden legal dataset + CLI scorecard, Playwright CI suite, OpenTelemetry/metrics documentation.
- **M9 — AWS Cloud Deployment & Hybrid Ops (R3):** Terraform/CDK IaC for ECS Fargate, RDS Postgres 16 + `pgvector`, ElastiCache Redis, S3 SSE-KMS, Secrets Manager, CloudFront/ALB/WAF, CI/CD, teardown runbook.
