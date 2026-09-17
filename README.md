# Document Intake Assistant

A conversational web application that collects structured information from a user and generates a fictional Personal Wishes Document.

The application combines a React frontend, FastAPI backend, structured state management, LLM-based natural-language extraction, validation, and deterministic document generation.

> **Disclaimer:** This project generates a fictional document for demonstration purposes only. It is not legal advice and should not be used as a real legal document.

---

## Features

- Conversational multi-turn document intake
- Natural-language extraction using an LLM
- Explicit structured state as the source of truth
- Correction of previously supplied information
- Clarification for ambiguous or incomplete responses
- Validation of LLM output before state updates
- Live structured-information preview
- Live generated document preview
- Graceful AI/provider error handling
- Session-based conversations
- Deterministic document generation
- Mock LLM provider for testing/development
- Automated backend tests

---

## Architecture

```text
                    React Frontend
                         |
              -------------------------
              |           |           |
            Chat      State Panel   Document
                                      Preview
                         |
                      HTTP API
                         |
                         v
                  FastAPI Backend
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
   LLM Provider
   /        \
Gemini      Mock
                         |
                         v
                 Document Generator
Core Design Principle

The LLM is responsible for understanding natural language.

The backend is responsible for controlling application state.

The structured Pydantic state is the source of truth.

The document is generated from the structured state rather than directly from conversation history.

This prevents conversation history from becoming the authoritative representation of the user's information.

Tech Stack
Frontend
React
Vite
Tailwind CSS
JavaScript
Fetch API
Backend
Python
FastAPI
Pydantic
Uvicorn
python-dotenv
httpx
AI
Gemini LLM
Provider abstraction
Deterministic mock provider for testing
Testing
Pytest
Project Structure
DocumentIntakeAssistant/
│
├── backend/
│   ├── app/
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   └── chat.py
│   │   │
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   ├── chat.py
│   │   │   ├── llm.py
│   │   │   └── state.py
│   │   │
│   │   ├── prompts/
│   │   │   ├── __init__.py
│   │   │   └── intake_prompt.py
│   │   │
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   ├── conversation.py
│   │   │   ├── document_generator.py
│   │   │   ├── llm_service.py
│   │   │   ├── session_manager.py
│   │   │   └── state_manager.py
│   │   │
│   │   ├── __init__.py
│   │   └── main.py
│   │
│   ├── tests/
│   │   ├── fixtures/
│   │   ├── test_api.py
│   │   ├── test_conversation.py
│   │   ├── test_document.py
│   │   ├── test_llm_validation.py
│   │   ├── test_state.py
│   │   └── test_state_manager.py
│   │
│   ├── .env
│   ├── .env.example
│   ├── .gitignore
│   └── requirements.txt
│
├── frontend/
│   ├── public/
│   ├── src/
│   │   ├── components/
│   │   │   ├── Chat.jsx
│   │   │   ├── DocumentPreview.jsx
│   │   │   ├── Header.jsx
│   │   │   └── StatePanel.jsx
│   │   │
│   │   ├── services/
│   │   │   └── api.js
│   │   │
│   │   ├── App.jsx
│   │   ├── App.css
│   │   ├── index.css
│   │   └── main.jsx
│   │
│   ├── package.json
│   ├── vite.config.js
│   └── ...
│
├── docs/
│   └── AI_LOG.md
│
├── .gitignore
└── README.md
Prerequisites

Install the following:

Python 3.10+
Node.js 18+
npm
A Gemini API key
Backend Setup

Open a terminal in the backend directory:

cd backend

Create a virtual environment:

python -m venv venv

Activate it on Windows:

.\venv\Scripts\Activate.ps1

If PowerShell activation is unavailable, the virtual environment can still be used directly:

.\venv\Scripts\python.exe

Install dependencies:

.\venv\Scripts\python.exe -m pip install -r requirements.txt
Environment Variables

Create:

backend/.env

Add:

GEMINI_API_KEY=your_gemini_api_key_here

Never commit .env to Git.

An example configuration is provided in:

backend/.env.example
Run the Backend

From:

backend/

run:

.\venv\Scripts\python.exe -m uvicorn app.main:app --reload

The backend will run at:

http://127.0.0.1:8000

Health check:

http://127.0.0.1:8000/health

Swagger API documentation:

http://127.0.0.1:8000/docs
Frontend Setup

Open another terminal:

cd frontend

Install dependencies:

npm install

Start the development server:

npm run dev

The frontend will normally be available at:

http://localhost:5173
Running Tests

From the backend directory:

.\venv\Scripts\python.exe -m pytest -q

The current test suite contains automated tests covering:

State model behavior
State updates
Corrections
Conversation flow
Missing information
Document generation
LLM response validation
Ambiguous/clarification responses
API behavior
Error handling

Current result:

40 passed
API
POST /chat

Processes a user message and returns the updated conversation state.

Request
{
  "session_id": null,
  "message": "My name is Sarthak Patil."
}
Response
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
Conversation Flow

A typical conversation looks like:

User:
My name is Sarthak Patil.

Assistant:
What is your home address?

User:
My address is ...

Assistant:
Should this document cover your assets worldwide?

User:
Yes.

Assistant:
Do you have any children?

User:
No.

Assistant:
Who would you like to name as your executor?

...

The user can also provide multiple pieces of information in a single message.

For example:

My name is Sarthak Patil and I don't have any children.

The system extracts the available fields and continues with the information that is still missing.

State Management

The application maintains a structured state using Pydantic models.

Example:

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

The state has explicit semantics:

None means unknown or unconfirmed
An empty list can represent an explicitly confirmed empty collection
Boolean values represent confirmed yes/no answers

The conversation history is not treated as the source of truth.

LLM Provider Design

The LLM interaction is hidden behind a provider abstraction.

Conceptually:

LLMProvider
    |
    +---- GeminiLLMProvider
    |
    +---- MockLLMProvider

This makes the application easier to test and allows the underlying model provider to be replaced without changing the rest of the application.

The Gemini provider handles natural-language extraction.

The backend then validates the extracted response using Pydantic before applying any updates.

LLM Response Validation

LLM output is treated as untrusted external input.

The flow is:

LLM Response
     |
     v
Pydantic Validation
     |
     +---- Invalid --> Error
     |
     v
Validated Updates
     |
     v
State Manager
     |
     v
Structured State

This prevents malformed model output from directly corrupting application state.

Ambiguity and Clarification

When the model determines that a user's response is ambiguous or requires clarification, the application does not apply uncertain information to the state.

Instead, it asks a clarification question.

Example:

User:
I have children.

Assistant:
What are the names of your children?

This allows the system to distinguish between confirmed information and information that still requires clarification.

Corrections

Users can correct previously supplied information.

Example:

User:
My name is Sarthak Patil.

Assistant:
What is your home address?

User:
Actually, my full name is Sarthak Rajesh Patil.

The structured state is updated with the corrected value.

The generated document is then regenerated from the latest state.

Document Generation

The document is generated deterministically from WishesState.

The LLM does not directly generate the final document.

The flow is:

Natural Language
      |
      v
      LLM
      |
      v
Validated Structured State
      |
      v
Document Generator
      |
      v
Draft Document

The generated document is explicitly labelled as a fictional draft and not legal advice.

Error Handling

The backend handles several failure scenarios.

Empty user message

Returns:

400 Bad Request
Unknown session

Returns:

404 Not Found
LLM/provider failure

Returns:

502 Bad Gateway

The user receives a safe error message rather than raw provider details.

Invalid LLM response

The response is validated before any state update is applied.

Testing Strategy

The test suite uses deterministic tests and a mock LLM provider where possible.

Important test categories include:

State
├── Initial state
├── Field updates
└── Corrections

Conversation
├── Missing fields
├── Complete state
└── Additional wishes

LLM
├── Valid response
├── Malformed response
├── Wrong field types
└── Clarification response

Document
├── Partial document
├── Complete document
└── Explicitly empty sections

API
├── New session
├── Existing session
├── Invalid session
├── Empty message
└── Provider errors

Run all tests with:

.\venv\Scripts\python.exe -m pytest -q
AI-Assisted Development

AI coding tools were used during development for:

Architecture exploration
Code generation
Debugging
Test generation
API design
UI implementation
Documentation assistance

The development process and AI usage are documented separately in:

docs/AI_LOG.md
Current Limitations

This is an engineering assignment/demo application rather than a production system.

Current limitations include:

Sessions are stored in memory
No user authentication
No persistent database
API rate limiting is not implemented
The generated document is not a legally valid document
The application depends on an external LLM provider when Gemini is enabled
No production-grade observability
No distributed session management
Production Improvements

If this application were developed for production, possible improvements would include:

Persistence

Replace the in-memory session manager with a persistent database such as PostgreSQL.

Authentication

Add secure authentication and authorization.

Security
Secure secret management
Rate limiting
Request validation
Audit logging
Encryption where appropriate
Stronger protection of user-provided information
LLM Reliability
Structured output enforcement
Provider retries with backoff
Timeouts
Circuit breakers
Provider fallback
Better observability of extraction failures
Scalability
Stateless backend instances
Shared persistent session storage
Background processing where appropriate
Horizontal scaling
Document Generation

Add a production-grade document generation pipeline and, if required, PDF export.

Monitoring

Add:

Structured logs
Metrics
Error tracking
Request tracing
LLM latency/token monitoring
Design Decisions
Why structured state instead of conversation history?

Conversation history is useful context but is not a reliable database.

A user may correct an earlier answer, and relying on conversation history alone makes it harder to determine which value is currently confirmed.

The structured state provides one authoritative representation of the latest confirmed information.

Why validate LLM output?

LLM output is probabilistic and should be treated as untrusted input.

Pydantic validation gives the application a deterministic boundary between model output and application state.

Why separate document generation from the LLM?

The final document should accurately reflect the confirmed structured state.

Generating it deterministically avoids introducing new facts during document generation.

Why use a provider abstraction?

It allows the application to replace Gemini with another provider or a deterministic mock without changing the application logic.

License

This project was created as a technical assignment/demo project.


After saving with **Ctrl + S**, run:

```powershell
Get-Content README.md -TotalCount 10

You should see:

# Document Intake Assistant

A conversational web application...             