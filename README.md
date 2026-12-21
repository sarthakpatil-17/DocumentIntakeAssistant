# DocuMind AI *(evolving from Document Intake Assistant)*

> **Current Status:** **Milestone 1 (Foundation — in review)** complete.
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
