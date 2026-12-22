"""
Standalone smoke-test script for verifying Gemini embedding configuration
BEFORE creating the permanent pgvector `vector(768)` migration.

Usage:
    GEMINI_API_KEY=... backend/.venv/bin/python backend/scripts/verify_embedding_model.py
"""
import math
import os
import sys

from google import genai
from google.genai import types


MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
DIMENSION = int(os.getenv("EMBEDDING_DIMENSION", "768"))
DOC_TASK = os.getenv("EMBEDDING_DOC_TASK_TYPE", "RETRIEVAL_DOCUMENT")
QUERY_TASK = os.getenv("EMBEDDING_QUERY_TASK_TYPE", "RETRIEVAL_QUERY")
UNIT_NORM_TOLERANCE = 1e-4


def _l2_norm(values: list[float]) -> float:
    return math.sqrt(sum(float(v) * float(v) for v in values))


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
        all_finite_floats = all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
            for v in values
        )
        if actual_dim != DIMENSION:
            print(f"FAIL: {label} expected {DIMENSION} dimensions, got {actual_dim}")
            return 1
        if not all_finite_floats:
            print(f"FAIL: {label} embedding contains non-finite or non-numeric values")
            return 1

        raw_norm = _l2_norm(values)
        is_unit = abs(raw_norm - 1.0) <= UNIT_NORM_TOLERANCE
        if raw_norm == 0.0:
            print(f"FAIL: {label} embedding has zero L2 norm")
            return 1
        normalized_norm = _l2_norm([float(v) / raw_norm for v in values])
        print(
            f"{label}: model={MODEL} task_type={task_type} actual_dim={actual_dim} "
            f"all_finite={all_finite_floats} raw_l2_norm={raw_norm:.6f} "
            f"is_unit_normalized={is_unit} normalized_l2_norm={normalized_norm:.6f}"
        )

    print("SUCCESS: Live embedding verification passed for both task types.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
