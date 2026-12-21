"""
Standalone smoke-test script for verifying Gemini embedding configuration
BEFORE creating the permanent pgvector `vector(768)` migration.

Usage:
    GEMINI_API_KEY=... backend/.venv/bin/python backend/scripts/verify_embedding_model.py
"""
import os
import sys

from google import genai
from google.genai import types


MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
DIMENSION = int(os.getenv("EMBEDDING_DIMENSION", "768"))
DOC_TASK = os.getenv("EMBEDDING_DOC_TASK_TYPE", "RETRIEVAL_DOCUMENT")
QUERY_TASK = os.getenv("EMBEDDING_QUERY_TASK_TYPE", "RETRIEVAL_QUERY")


def main() -> int:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("BLOCKED: GEMINI_API_KEY is not set. Live embedding verification skipped.")
        return 2

    client = genai.Client(api_key=api_key)

    for label, task_type, sample in [
        ("document", DOC_TASK, "This Mutual Non-Disclosure Agreement is effective January 1, 2026."),
        ("query", QUERY_TASK, "What is the effective date of the agreement?"),
    ]:
        response = client.models.embed_content(
            model=MODEL,
            contents=sample,
            config=types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=DIMENSION,
            ),
        )
        values = response.embeddings[0].values
        actual_dim = len(values)
        print(f"{label}: model={MODEL} task_type={task_type} actual_dim={actual_dim}")
        if actual_dim != DIMENSION:
            print(f"FAIL: expected {DIMENSION} dimensions, got {actual_dim}")
            return 1

    print("SUCCESS: Live embedding verification passed for both task types.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
