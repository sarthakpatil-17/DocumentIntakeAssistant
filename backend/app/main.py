from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.chat import router as chat_router


# Load environment variables from .env
load_dotenv()


app = FastAPI(
    title="Document Intake Assistant API",
    description="Conversational Personal Wishes Document intake assistant.",
    version="1.0.0",
)


# ---------------------------------------------------------
# CORS configuration
# ---------------------------------------------------------
# The React frontend runs on localhost:5173 while the
# FastAPI backend runs on 127.0.0.1:8000.
#
# The browser requires the backend to explicitly allow
# requests from the frontend origin.
# ---------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------
# API routes
# ---------------------------------------------------------
app.include_router(chat_router)


# ---------------------------------------------------------
# Basic endpoints
# ---------------------------------------------------------
@app.get("/")
def root() -> dict[str, str]:
    return {
        "message": "Document Intake Assistant API is running"
    }


@app.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "healthy"
    }