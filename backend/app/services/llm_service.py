import os
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
import time
from typing import Any, Optional

from dotenv import load_dotenv
from google import genai
from google.genai import types

from app.core.config import Settings, get_settings
from app.models.llm import LLMExtractionResponse, WishesUpdates
from app.models.state import Executor
from app.prompts.contract_analysis import CONTRACT_ANALYSIS_SYSTEM_PROMPT
from app.prompts.document_comparison import DOCUMENT_COMPARISON_SYSTEM_PROMPT
from app.prompts.document_extraction import DOCUMENT_EXTRACTION_SYSTEM_PROMPT
from app.prompts.extraction import EXTRACTION_SYSTEM_PROMPT
from app.prompts.qa import INSUFFICIENT_EVIDENCE_MESSAGE, QA_SYSTEM_PROMPT
from app.schemas.comparison import (
    DiffPromptItem,
    LLMClassifiedChange,
    LLMDocumentComparisonOutput,
)
from app.schemas.contract import (
    LLMContractAnalysisOutput,
    LLMContractClause,
    LLMContractRisk,
    LLMContractTextField,
)
from app.schemas.extraction import (
    ExtractionSourceUnit,
    LLMDocumentExtractionOutput,
    LLMEvidenceRef,
    LLMExtractedDate,
    LLMExtractedField,
    LLMExtractedMoney,
    LLMExtractedSectionSummary,
    LLMExtractedTopic,
)
from app.schemas.qa import EvidenceItem, LLMGeneratedCitation, LLMQuestionAnswerOutput


load_dotenv()


TRANSIENT_LLM_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
PERMANENT_LLM_AUTH_STATUS_CODES = frozenset({401, 403})
PERMANENT_LLM_CLIENT_STATUS_CODES = frozenset({400, 404, 422})

_QA_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
        "what", "when", "where", "who", "whom", "which", "why", "how",
        "do", "does", "did", "can", "could", "will", "would", "shall", "should",
        "may", "might", "must", "in", "on", "at", "by", "for", "with", "about",
        "against", "between", "into", "through", "during", "before", "after",
        "to", "from", "of", "and", "or", "but", "if", "this", "that", "these",
        "those", "there", "their", "they", "it", "its", "any", "some", "have",
        "has", "had", "under", "within", "per", "according", "tell", "me",
        "please", "explain", "describe", "state", "mention", "document",
        "documents", "contract", "agreement",
    }
)


class LLMError(Exception):
    """Base typed, sanitized exception for LLM operations."""

    def __init__(
        self,
        error_code: str,
        detail_safe: str,
        *,
        retryable: bool = False,
    ) -> None:
        super().__init__(detail_safe)
        self.error_code = error_code
        self.detail_safe = detail_safe[:500]
        self.retryable = retryable


class LLMUnavailableError(LLMError):
    """Raised when the LLM cannot be called due to policy, auth, or configuration."""


def assert_cloud_llm_allowed(
    workspace_or_policy: Any,
    *,
    provider_name: str,
) -> None:
    """
    Hard-block cloud Gemini LLM calls for `local_only` workspaces.
    Never silently falls back to the mock provider.
    """
    policy = str(getattr(workspace_or_policy, "data_residency_policy", workspace_or_policy)).strip().lower()
    if policy == "local_only" and provider_name == "gemini":
        raise LLMUnavailableError(
            "LLM_BLOCKED_LOCAL_ONLY",
            "Cloud LLM processing is disabled for local-only workspaces.",
            retryable=False,
        )


def _extract_llm_http_status(exc: Exception) -> Optional[int]:
    for attr in ("code", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    return None


def _is_transient_llm_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return _extract_llm_http_status(exc) in TRANSIENT_LLM_HTTP_STATUS_CODES


def _extract_llm_retry_delay_seconds(exc: Exception, *, max_delay_seconds: float = 30.0) -> Optional[float]:
    """Parse provider retry delay hints (e.g. Gemini 429 retryDelay/retry in Ns), bounded safely."""
    match = re.search(
        r"(?:retryDelay['\"]?\s*[:=]\s*['\"]?|retry in\s+)(\d+(?:\.\d+)?)s",
        str(exc),
        re.IGNORECASE,
    )
    if not match:
        return None
    try:
        delay = float(match.group(1))
    except ValueError:
        return None
    if delay <= 0:
        return None
    return min(delay, max_delay_seconds)


def _format_evidence_for_prompt(evidence: Sequence[EvidenceItem]) -> str:
    """Render ONLY retrieved evidence items with stable citation labels and source metadata."""
    parts: list[str] = []
    for item in evidence:
        if item.page_start is not None and item.page_end is not None:
            page_label = (
                f"{item.page_start}"
                if item.page_start == item.page_end
                else f"{item.page_start}-{item.page_end}"
            )
        elif item.page_start is not None:
            page_label = str(item.page_start)
        else:
            page_label = "unknown"
        section_label = item.section_path or "unspecified"
        parts.append(
            f"[{item.source_id}]\n"
            f"Document: {item.document_title} (v{item.version_number})\n"
            f"Page: {page_label} | Section: {section_label}\n"
            f"Chunk ID: {item.chunk_id}\n"
            f"Text:\n{item.text}"
        )
    return "\n\n---\n\n".join(parts)


def _format_extraction_sources_for_prompt(evidence: Sequence[ExtractionSourceUnit]) -> str:
    """Render parsed source units with stable labels and authoritative metadata."""
    parts: list[str] = []
    for item in evidence:
        if item.page_start is not None and item.page_end is not None:
            page_label = (
                f"{item.page_start}"
                if item.page_start == item.page_end
                else f"{item.page_start}-{item.page_end}"
            )
        elif item.page_start is not None:
            page_label = str(item.page_start)
        else:
            page_label = "unknown"
        section_label = item.section_path or "unspecified"
        parts.append(
            f"[{item.source_id}]\n"
            f"Page: {page_label} | Section: {section_label}\n"
            f"Text:\n{item.text}"
        )
    return "\n\n---\n\n".join(parts)


def _format_diffs_for_prompt(diffs: Sequence[DiffPromptItem]) -> str:
    parts: list[str] = []
    for d in diffs:
        lines = [f"[{d.diff_id}] change_type={d.change_type}"]
        if d.source_text is not None:
            lines.append(
                f"Document A (page={d.source_page or 'unknown'} | section={d.source_section or 'unspecified'}):\n{d.source_text}"
            )
        if d.target_text is not None:
            lines.append(
                f"Document B (page={d.target_page or 'unknown'} | section={d.target_section or 'unspecified'}):\n{d.target_text}"
            )
        parts.append("\n".join(lines))
    return "\n\n---\n\n".join(parts)


class LLMProvider(ABC):
    """Interface for LLM providers."""

    provider_name: str = "unknown"
    model_name: str = "unknown"

    @abstractmethod
    def extract(self, user_message: str) -> LLMExtractionResponse:
        """Extract structured information from a user message."""
        raise NotImplementedError

    @abstractmethod
    def generate_grounded_answer(
        self,
        *,
        question: str,
        evidence: Sequence[EvidenceItem],
    ) -> LLMQuestionAnswerOutput:
        """Generate an answer strictly grounded in the supplied evidence items."""
        raise NotImplementedError

    def extract_document_intelligence(
        self,
        *,
        evidence: Sequence[ExtractionSourceUnit],
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMDocumentExtractionOutput:
        """Extract structured document facts strictly from supplied parsed excerpts."""
        raise NotImplementedError("Document extraction is not implemented for this provider.")

    def analyze_contract(
        self,
        *,
        evidence: Sequence[ExtractionSourceUnit],
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMContractAnalysisOutput:
        """Analyze contract clauses, obligations, deadlines, and risks from parsed excerpts."""
        raise NotImplementedError("Contract analysis is not implemented for this provider.")

    def compare_document_diffs(
        self,
        *,
        diffs: Sequence[DiffPromptItem],
        source_title: str,
        target_title: str,
    ) -> LLMDocumentComparisonOutput:
        """Classify and explain deterministic diff items between two documents."""
        raise NotImplementedError("Document comparison is not implemented for this provider.")

    @staticmethod
    def validate_response(data: Any) -> LLMExtractionResponse:
        """
        Validate raw LLM output before it reaches application state.

        Invalid model output is rejected before StateManager can
        apply any updates.
        """
        try:
            return LLMExtractionResponse.model_validate(data)
        except Exception as exc:
            raise ValueError(
                "Invalid LLM response format."
            ) from exc


class GeminiLLMProvider(LLMProvider):
    """
    Gemini-backed LLM provider.

    Gemini is responsible for understanding the user's natural-language
    response and returning structured extraction data.

    The returned data is validated against LLMExtractionResponse before
    it is allowed to reach the application state.
    """

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        client: Any = None,
        max_retries: int = 2,
        base_backoff_seconds: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        settings = get_settings()
        self.model = model or settings.llm_model
        self.model_name = self.model
        self.max_retries = max(0, max_retries)
        self.base_backoff_seconds = max(0.0, base_backoff_seconds)
        self._sleep = sleep_fn

        if client is not None:
            self.api_key = api_key or settings.gemini_api_key
            self.client = client
            return

        self.api_key = api_key or settings.gemini_api_key or os.getenv("GEMINI_API_KEY")

        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is not configured.")

        self.client = genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(timeout=int(settings.gemini_timeout_seconds * 1000)),
        )

    def extract(self, user_message: str) -> LLMExtractionResponse:
        """Extract structured information from a user message using Gemini."""

        prompt = f"""{EXTRACTION_SYSTEM_PROMPT}

You are the information-extraction component of a fictional
Personal Wishes Document intake application.

Your job is ONLY to understand the user's latest message and extract
facts that the user explicitly provided.

IMPORTANT RULES:

1. Never invent information.
2. Never assume information that the user did not provide.
3. Only extract facts explicitly stated or clearly implied by the
   user's latest message.
4. If the user's answer is ambiguous, contradictory, or cannot be
   confidently mapped to a field, set needs_clarification to true.
5. When clarification is needed, provide one concise clarification
   question.
6. The user may provide multiple fields in one message.
7. The user may correct information previously supplied.
8. A correction should replace the previous value for that field.
9. If the user explicitly says they have no children, set
   has_children to false and children to an empty list.
10. If the user explicitly says they have no specific gifts, set
    specific_gifts to an empty list.
11. If the user explicitly says they have no additional wishes,
    set has_additional_wishes to false and additional_wishes to null.
12. Do not fill fields merely because they are logically related.
13. Fields that were not addressed in this message must remain null.
14. The response must follow the provided structured schema.

The application collects:

- full_name
- home_address
- covers_worldwide_assets
- has_children
- children
- executor.name
- executor.relationship
- specific_gifts
- has_additional_wishes
- additional_wishes

Latest user message:

{user_message}
"""

        return self._generate_json_with_retries(
            prompt=prompt,
            response_schema=LLMExtractionResponse,
            invalid_response_message="Gemini returned an invalid structured response.",
        )

    def _generate_json_with_retries(
        self,
        *,
        prompt: str,
        response_schema: type[Any],
        invalid_response_message: str,
    ) -> Any:
        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0,
                    ),
                )
                break
            except Exception as exc:
                last_exc = exc
                status = _extract_llm_http_status(exc)
                if status in PERMANENT_LLM_AUTH_STATUS_CODES:
                    raise LLMUnavailableError(
                        "LLM_AUTH_ERROR",
                        "Gemini LLM authentication failed. Verify API credentials.",
                        retryable=False,
                    ) from exc
                if status in PERMANENT_LLM_CLIENT_STATUS_CODES:
                    raise LLMError(
                        "LLM_REQUEST_INVALID",
                        "Gemini LLM request was rejected as invalid.",
                        retryable=False,
                    ) from exc
                if _is_transient_llm_error(exc) and attempt < self.max_retries:
                    delay = self.base_backoff_seconds * (2 ** attempt)
                    hinted = _extract_llm_retry_delay_seconds(exc) if status == 429 else None
                    self._sleep(max(delay, hinted) if hinted is not None else delay)
                    continue
                if _is_transient_llm_error(exc):
                    raise LLMError(
                        "LLM_TRANSIENT_FAILURE",
                        "Gemini LLM service is temporarily unavailable. Please retry.",
                        retryable=True,
                    ) from exc
                raise LLMError(
                    "LLM_API_ERROR",
                    "Gemini LLM request failed.",
                    retryable=False,
                ) from exc
        else:
            raise LLMError(
                "LLM_TRANSIENT_FAILURE",
                "Gemini LLM service is temporarily unavailable. Please retry.",
                retryable=True,
            ) from last_exc

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise LLMError(
                "LLM_INVALID_RESPONSE",
                "Gemini returned an empty response.",
                retryable=False,
            )

        try:
            return response_schema.model_validate_json(raw_text)
        except Exception as exc:
            raise LLMError(
                "LLM_INVALID_RESPONSE",
                invalid_response_message,
                retryable=False,
            ) from exc

    def generate_grounded_answer(
        self,
        *,
        question: str,
        evidence: Sequence[EvidenceItem],
    ) -> LLMQuestionAnswerOutput:
        """Generate a grounded, cited answer from retrieved evidence using Gemini."""
        if not evidence:
            return LLMQuestionAnswerOutput(
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                sufficient_evidence=False,
                citations=[],
            )

        evidence_block = _format_evidence_for_prompt(evidence)
        prompt = (
            f"{QA_SYSTEM_PROMPT}\n\n"
            f"Question:\n{question}\n\n"
            f"Evidence:\n{evidence_block}\n"
        )
        return self._generate_json_with_retries(
            prompt=prompt,
            response_schema=LLMQuestionAnswerOutput,
            invalid_response_message="Gemini returned an invalid structured Q&A response.",
        )

    def extract_document_intelligence(
        self,
        *,
        evidence: Sequence[ExtractionSourceUnit],
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMDocumentExtractionOutput:
        """Extract structured document facts with verbatim quotes using Gemini."""
        if not evidence:
            return LLMDocumentExtractionOutput()

        sources_block = _format_extraction_sources_for_prompt(evidence)
        prompt = (
            f"{DOCUMENT_EXTRACTION_SYSTEM_PROMPT}\n\n"
            f"Document metadata hint (verify against text; do not invent):\n"
            f"- Uploaded Title: {document_title}\n"
            f"- Uploaded Type Hint: {document_type_hint}\n\n"
            f"Parsed Excerpts:\n{sources_block}\n"
        )
        return self._generate_json_with_retries(
            prompt=prompt,
            response_schema=LLMDocumentExtractionOutput,
            invalid_response_message="Gemini returned an invalid structured extraction response.",
        )

    def analyze_contract(
        self,
        *,
        evidence: Sequence[ExtractionSourceUnit],
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMContractAnalysisOutput:
        """Analyze contract clauses, obligations, deadlines, and risks using Gemini."""
        if not evidence:
            return LLMContractAnalysisOutput()

        sources_block = _format_extraction_sources_for_prompt(evidence)
        prompt = (
            f"{CONTRACT_ANALYSIS_SYSTEM_PROMPT}\n\n"
            f"Document metadata hint (verify against text; do not invent):\n"
            f"- Uploaded Title: {document_title}\n"
            f"- Uploaded Type Hint: {document_type_hint}\n\n"
            f"Parsed Contract Excerpts:\n{sources_block}\n"
        )
        return self._generate_json_with_retries(
            prompt=prompt,
            response_schema=LLMContractAnalysisOutput,
            invalid_response_message="Gemini returned an invalid contract analysis response.",
        )

    def compare_document_diffs(
        self,
        *,
        diffs: Sequence[DiffPromptItem],
        source_title: str,
        target_title: str,
    ) -> LLMDocumentComparisonOutput:
        """Classify deterministic diffs between two documents using Gemini."""
        if not diffs:
            return LLMDocumentComparisonOutput()

        diffs_block = _format_diffs_for_prompt(diffs)
        prompt = (
            f"{DOCUMENT_COMPARISON_SYSTEM_PROMPT}\n\n"
            f"Document A: {source_title}\n"
            f"Document B: {target_title}\n\n"
            f"Deterministic Diff Items:\n{diffs_block}\n"
        )
        return self._generate_json_with_retries(
            prompt=prompt,
            response_schema=LLMDocumentComparisonOutput,
            invalid_response_message="Gemini returned an invalid document comparison response.",
        )


class MockLLMProvider(LLMProvider):
    """
    Deterministic local substitute for an LLM.

    This implementation is intentionally simple and exists so the
    complete application can run without an external LLM API.
    """

    provider_name = "mock"
    model_name = "mock-llm-v1"

    def extract(self, user_message: str) -> LLMExtractionResponse:
        text = user_message.strip()
        updates = WishesUpdates()

        # ---------------------------------------------------------
        # Full name
        # ---------------------------------------------------------
        name_match = re.search(
            r"\b(?:my full name is|my name is|i am|i'm)\s+(.+?)(?="
            r"\s+(?:my home address is|my address is|i live|"
            r"my executor|i have|i don't|i do not|"
            r"i want|specific gifts|additional wishes)\b|$)",
            text,
            re.IGNORECASE,
        )

        if name_match:
            name = name_match.group(1).strip(" .,")

            if name:
                updates.full_name = name

        # ---------------------------------------------------------
        # Home address
        # ---------------------------------------------------------
        address_match = re.search(
            r"\b(?:my address is|my home address is|i live at|i live in)\s+(.+?)(?="
            r"\s+(?:and|my name|my executor|i have|i don't|i do not|"
            r"i want|specific gifts|additional wishes)\b|$)",
            text,
            re.IGNORECASE,
        )

        if address_match:
            address = address_match.group(1).strip(" .,")

            if address:
                updates.home_address = address

        # ---------------------------------------------------------
        # Worldwide assets
        # ---------------------------------------------------------
        worldwide_yes = re.search(
            r"\b(?:yes|yeah|yep|correct)\b.*\b"
            r"(?:worldwide|world wide|all over the world)\b"
            r"|"
            r"\b(?:worldwide|world wide|all over the world)\b.*\b"
            r"(?:yes|should|include|cover)\b"
            r"|"
            r"\b(?:cover|include)\b.*\b(?:assets?|property)\b.*\b"
            r"(?:worldwide|world wide|all over the world)\b",
            text,
            re.IGNORECASE,
        )

        worldwide_no = re.search(
            r"\b(?:no|not|only|just)\b.*\b"
            r"(?:worldwide|world wide|all over the world)\b",
            text,
            re.IGNORECASE,
        )

        if worldwide_yes:
            updates.covers_worldwide_assets = True

        elif worldwide_no:
            updates.covers_worldwide_assets = False

        # ---------------------------------------------------------
        # Children
        # ---------------------------------------------------------
        no_children = re.search(
            r"\b(?:i have no children|i don't have children|"
            r"i do not have children|no children|i have zero children)\b",
            text,
            re.IGNORECASE,
        )

        children_match = re.search(
            r"\b(?:my children are|my children include|children are)\s+(.+?)(?="
            r"\s+(?:and|my executor|specific gifts|additional wishes)\b|$)",
            text,
            re.IGNORECASE,
        )

        if no_children:
            updates.has_children = False
            updates.children = []

        elif children_match:
            names = self._split_names(
                children_match.group(1)
            )

            if names:
                updates.has_children = True
                updates.children = names

        # ---------------------------------------------------------
        # Executor
        # ---------------------------------------------------------
        relationship_match = re.search(
            r"\b(?:my executor is|executor is|my executor will be)\s+"
            r"([A-Za-z][A-Za-z .'-]*?)\s+"
            r"(?:who is|and is|he is|she is)\s+"
            r"(my\s+)?([A-Za-z][A-Za-z -]*?)"
            r"(?=[.!?,;]|$)",
            text,
            re.IGNORECASE,
        )

        if relationship_match:
            executor_name = (
                relationship_match.group(1).strip(" .,")
            )

            relationship_prefix = (
                relationship_match.group(2) or ""
            )

            relationship_value = (
                relationship_match.group(3).strip(" .,")
            )

            relationship = (
                f"{relationship_prefix}{relationship_value}".strip()
            )

            updates.executor = Executor(
                name=executor_name,
                relationship=relationship,
            )

        else:
            executor_match = re.search(
                r"\b(?:my executor is|executor is|my executor will be)\s+"
                r"([A-Za-z][A-Za-z .'-]*?)"
                r"(?=\s+(?:who is|and is|he is|she is|our)\b|"
                r"\s*[.,;]|$)",
                text,
                re.IGNORECASE,
            )

            if executor_match:
                executor_name = (
                    executor_match.group(1).strip(" .,")
                )

                if executor_name:
                    updates.executor = Executor(
                        name=executor_name
                    )

        # ---------------------------------------------------------
        # Separate executor relationship
        # ---------------------------------------------------------
        if (
            updates.executor is not None
            and updates.executor.name
            and not updates.executor.relationship
        ):
            separate_relationship_match = re.search(
                rf"\b{re.escape(updates.executor.name)}\s+"
                r"(?:is|will be)\s+"
                r"(my\s+)?([A-Za-z][A-Za-z -]*?)"
                r"(?=[.!?,;]|$)",
                text,
                re.IGNORECASE,
            )

            if separate_relationship_match:
                relationship_prefix = (
                    separate_relationship_match.group(1) or ""
                )

                relationship_value = (
                    separate_relationship_match.group(2).strip(" .,")
                )

                relationship = (
                    f"{relationship_prefix}{relationship_value}".strip()
                )

                if relationship:
                    updates.executor.relationship = relationship

        # ---------------------------------------------------------
        # Specific gifts
        # ---------------------------------------------------------
        no_gifts = re.search(
            r"\b(?:"
            r"i have no specific gifts|"
            r"i don't have any specific gifts|"
            r"i do not have any specific gifts|"
            r"i have no gifts|"
            r"i don't have any gifts|"
            r"i do not have any gifts|"
            r"no specific gifts|"
            r"no gifts"
            r")\b",
            text,
            re.IGNORECASE,
        )

        gifts_match = re.search(
            r"\b(?:specific gifts include|"
            r"i want to give|"
            r"i would like to give|"
            r"gifts include)\s+(.+?)(?="
            r"\s+(?:additional wishes|my additional wishes)\b|$)",
            text,
            re.IGNORECASE,
        )

        if no_gifts:
            updates.specific_gifts = []

        elif gifts_match:
            gifts_text = (
                gifts_match.group(1).strip(" .,")
            )

            gifts = self._split_gifts(gifts_text)

            if gifts:
                updates.specific_gifts = gifts

        # ---------------------------------------------------------
        # Additional wishes
        # ---------------------------------------------------------
        no_additional_wishes = re.search(
            r"\b(?:"
            r"i have no additional wishes|"
            r"i don't have any additional wishes|"
            r"i do not have any additional wishes|"
            r"no additional wishes|"
            r"i have no more wishes|"
            r"i don't have any more wishes|"
            r"i do not have any more wishes|"
            r"no more wishes"
            r")\b",
            text,
            re.IGNORECASE,
        )

        additional_wishes_match = re.search(
            r"\b(?:"
            r"additional wishes are|"
            r"additional wish is|"
            r"my additional wishes are|"
            r"my additional wish is|"
            r"additional wishes include|"
            r"my additional wishes include"
            r")\s+(.+)$",
            text,
            re.IGNORECASE,
        )

        direct_additional_wish_match = re.search(
            r"\b(?:"
            r"i also wish|"
            r"i additionally wish|"
            r"my additional wish is"
            r")\s+(.+)$",
            text,
            re.IGNORECASE,
        )

        if no_additional_wishes:
            updates.has_additional_wishes = False
            updates.additional_wishes = None

        elif additional_wishes_match:
            wishes = (
                additional_wishes_match.group(1).strip(" .")
            )

            if wishes:
                updates.has_additional_wishes = True
                updates.additional_wishes = wishes

        elif direct_additional_wish_match:
            wishes = (
                direct_additional_wish_match.group(1).strip(" .")
            )

            if wishes:
                updates.has_additional_wishes = True
                updates.additional_wishes = wishes

        # ---------------------------------------------------------
        # Direct wish
        # ---------------------------------------------------------
        if updates.additional_wishes is None:
            direct_wish_match = re.search(
                r"\b(?:i wish|i would like|i want)\s+"
                r"(?:that\s+)?(.+?)(?=[.!?;]|$)",
                text,
                re.IGNORECASE,
            )

            if direct_wish_match:
                wish_text = (
                    direct_wish_match.group(1).strip()
                )

                excluded_patterns = [
                    r"^(?:this|the)\s+document\s+to\s+cover\b",
                    r"^(?:this|the)\s+document\s+to\s+include\b",
                    r"^(?:my|the)\s+(?:assets?|worldwide assets?)\b",
                    r"^(?:my|the)\s+(?:address|home address)\b",
                    r"^my\s+(?:executor|children)\b",
                    r"^(?:this|the)\s+document\b.*\bassets?\b",
                    r"^to\s+give\b",
                ]

                is_field_answer = any(
                    re.search(
                        pattern,
                        wish_text,
                        re.IGNORECASE,
                    )
                    for pattern in excluded_patterns
                )

                if not is_field_answer and wish_text:
                    updates.has_additional_wishes = True
                    updates.additional_wishes = wish_text

        # ---------------------------------------------------------
        # Explicit contradiction: children
        # ---------------------------------------------------------
        has_children_statement = re.search(
            r"\b(?:i have children|i do have children|"
            r"i have \d+ children)\b",
            text,
            re.IGNORECASE,
        )

        no_children_statement = re.search(
            r"\b(?:i have no children|i don't have children|"
            r"i do not have children|no children)\b",
            text,
            re.IGNORECASE,
        )

        if (
            has_children_statement
            and no_children_statement
        ):
            return LLMExtractionResponse(
                updates=WishesUpdates(),
                needs_clarification=True,
                clarification_question=(
                    "I found conflicting information about whether "
                    "you have children. Could you please confirm "
                    "whether you have children?"
                ),
            )

        # ---------------------------------------------------------
        # Return validated extraction
        # ---------------------------------------------------------
        return LLMExtractionResponse(
            updates=updates,
            needs_clarification=False,
            clarification_question=None,
        )

    # -------------------------------------------------------------
    # Gift splitting
    # -------------------------------------------------------------
    @staticmethod
    def _split_gifts(value: str) -> list[str]:
        """Split multiple gift descriptions."""

        value = value.strip(" .,")

        comma_parts = re.split(
            r",\s*",
            value,
        )

        gifts = []

        for part in comma_parts:
            part = part.strip(" .,")

            if not part:
                continue

            and_parts = re.split(
                r"\s+\band\b\s+(?=(?:my|the|a|an)\s+)",
                part,
                flags=re.IGNORECASE,
            )

            for gift in and_parts:
                gift = gift.strip(" .,")

                if gift:
                    gifts.append(gift)

        return gifts

    # -------------------------------------------------------------
    # Children names
    # -------------------------------------------------------------
    @staticmethod
    def _split_names(value: str) -> list[str]:
        parts = re.split(
            r",|\band\b",
            value,
            flags=re.IGNORECASE,
        )

        return [
            part.strip(" .")
            for part in parts
            if part.strip(" .")
        ]

    # -------------------------------------------------------------
    # Generic item splitting
    # -------------------------------------------------------------
    @staticmethod
    def _split_items(value: str) -> list[str]:
        parts = re.split(
            r",|\band\b",
            value,
            flags=re.IGNORECASE,
        )

        return [
            part.strip(" .")
            for part in parts
            if part.strip(" .")
        ]

    def generate_grounded_answer(
        self,
        *,
        question: str,
        evidence: Sequence[EvidenceItem],
    ) -> LLMQuestionAnswerOutput:
        """
        Deterministically construct a grounded answer from retrieved evidence.
        Abstains when no retrieved chunk overlaps with meaningful question terms.
        """
        if not evidence:
            return LLMQuestionAnswerOutput(
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                sufficient_evidence=False,
                citations=[],
            )

        raw_tokens = re.findall(r"[A-Za-z0-9]+", question.lower())
        keywords = {
            tok
            for tok in raw_tokens
            if (len(tok) >= 2 or tok.isdigit()) and tok not in _QA_STOPWORDS
        }
        if not keywords:
            return LLMQuestionAnswerOutput(
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                sufficient_evidence=False,
                citations=[],
            )

        scored: list[tuple[int, int, EvidenceItem]] = []
        for idx, item in enumerate(evidence):
            haystack_tokens = set(
                re.findall(r"[A-Za-z0-9]+", f"{item.text} {item.section_path or ''}".lower())
            )
            overlap = len(keywords & haystack_tokens)
            if overlap > 0:
                scored.append((overlap, -idx, item))

        if not scored:
            return LLMQuestionAnswerOutput(
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                sufficient_evidence=False,
                citations=[],
            )

        scored.sort(reverse=True)
        selected = [entry[2] for entry in scored[:3]]

        sentences: list[str] = []
        citations: list[LLMGeneratedCitation] = []
        for item in selected:
            excerpt = re.sub(r"\s+", " ", item.text).strip()
            snippet = excerpt[:280].rstrip()
            sentences.append(f"{snippet} [{item.source_id}]")
            citations.append(
                LLMGeneratedCitation(
                    source_id=item.source_id,
                    claim=snippet,
                    quote=snippet if snippet in excerpt else None,
                )
            )

        return LLMQuestionAnswerOutput(
            answer="Based on the retrieved documents: " + " ".join(sentences),
            sufficient_evidence=True,
            citations=citations,
        )

    def extract_document_intelligence(
        self,
        *,
        evidence: Sequence[ExtractionSourceUnit],
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMDocumentExtractionOutput:
        """
        Deterministic offline extractor for local dev and unit tests.
        Copies verbatim quotes strictly from supplied parsed excerpts.
        """
        if not evidence:
            return LLMDocumentExtractionOutput()

        title_field: Optional[LLMExtractedField] = None
        doc_type_field: Optional[LLMExtractedField] = None
        dates: list[LLMExtractedDate] = []
        money_items: list[LLMExtractedMoney] = []
        topics: list[LLMExtractedTopic] = []
        sections: list[LLMExtractedSectionSummary] = []

        date_pattern = re.compile(
            r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+\d{4})\b",
            re.IGNORECASE,
        )
        money_pattern = re.compile(
            r"(?P<sym>[$₹€£])\s?(?P<amt>\d[\d,]*(?:\.\d{1,2})?)|(?P<code_amt>\d[\d,]*(?:\.\d{1,2})?)\s?(?P<code>USD|INR|EUR|GBP)\b",
            re.IGNORECASE,
        )
        symbol_to_iso = {"$": "USD", "₹": "INR", "€": "EUR", "£": "GBP"}

        for unit in evidence:
            first_line = next((ln.strip() for ln in unit.text.splitlines() if ln.strip()), "")
            if title_field is None and first_line:
                title_field = LLMExtractedField(
                    value=first_line[:120],
                    evidence=LLMEvidenceRef(source_id=unit.source_id, quote=first_line[:200]),
                )
            if doc_type_field is None and document_type_hint and document_type_hint != "unknown":
                if document_type_hint.lower() in unit.text.lower():
                    doc_type_field = LLMExtractedField(
                        value=document_type_hint.upper(),
                        evidence=LLMEvidenceRef(source_id=unit.source_id, quote=first_line[:200] or unit.text[:120]),
                    )

            for m in date_pattern.finditer(unit.text):
                date_str = m.group(0)
                iso_val = date_str if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str) else None
                dates.append(
                    LLMExtractedDate(
                        date_text=date_str,
                        normalized_date=iso_val,
                        label="Mentioned Date",
                        evidence=LLMEvidenceRef(
                            source_id=unit.source_id,
                            quote=unit.text[max(0, m.start() - 25) : min(len(unit.text), m.end() + 25)].strip(),
                        ),
                    )
                )

            for m in money_pattern.finditer(unit.text):
                raw_amt = m.group(0).strip()
                currency = symbol_to_iso.get(m.group("sym") or "") or (
                    m.group("code").upper() if m.group("code") else None
                )
                money_items.append(
                    LLMExtractedMoney(
                        amount_text=raw_amt,
                        currency=currency,
                        context="Mentioned amount",
                        evidence=LLMEvidenceRef(
                            source_id=unit.source_id,
                            quote=unit.text[max(0, m.start() - 25) : min(len(unit.text), m.end() + 25)].strip(),
                        ),
                    )
                )

            if unit.section_path and len(sections) < 5:
                snippet = re.sub(r"\s+", " ", unit.text).strip()[:200]
                sections.append(
                    LLMExtractedSectionSummary(
                        section_title=unit.section_path.split(">")[-1].strip()[:120],
                        summary=snippet,
                        evidence=LLMEvidenceRef(source_id=unit.source_id, quote=snippet),
                    )
                )

            if unit.section_path and len(topics) < 6:
                topic_term = unit.section_path.split(">")[-1].strip()[:80]
                if topic_term:
                    topics.append(
                        LLMExtractedTopic(
                            term=topic_term,
                            category="topic",
                            evidence=LLMEvidenceRef(
                                source_id=unit.source_id,
                                quote=unit.section_path,
                            ),
                        )
                    )

        return LLMDocumentExtractionOutput(
            document_title=title_field,
            document_type=doc_type_field,
            dates=dates[:10],
            monetary_values=money_items[:10],
            key_topics=topics[:10],
            sections=sections[:6],
        )

    def analyze_contract(
        self,
        *,
        evidence: Sequence[ExtractionSourceUnit],
        document_title: str,
        document_type_hint: str = "unknown",
    ) -> LLMContractAnalysisOutput:
        """
        Deterministic offline contract analyzer for local dev and unit tests.
        Copies verbatim quotes strictly from supplied parsed excerpts.
        """
        if not evidence:
            return LLMContractAnalysisOutput()

        contract_type: Optional[LLMContractTextField] = None
        clauses: list[LLMContractClause] = []
        risks: list[LLMContractRisk] = []

        clause_keywords: tuple[tuple[str, str, str], ...] = (
            ("confidentiality", "Confidentiality", "confidential"),
            ("termination", "Termination", "terminat"),
            ("renewal", "Renewal", "renew"),
            ("liability", "Liability", "liabilit"),
            ("indemnification", "Indemnification", "indemnif"),
            ("intellectual_property", "Intellectual Property", "intellectual property"),
            ("dispute_resolution", "Dispute Resolution", "arbitrat"),
            ("governing_law", "Governing Law", "governing law"),
            ("payment", "Payment Terms", "payment"),
        )

        for unit in evidence:
            first_line = next((ln.strip() for ln in unit.text.splitlines() if ln.strip()), "")
            if contract_type is None and document_type_hint and document_type_hint != "unknown":
                if document_type_hint.lower() in unit.text.lower() or first_line:
                    contract_type = LLMContractTextField(
                        value=document_type_hint.upper(),
                        evidence=LLMEvidenceRef(
                            source_id=unit.source_id,
                            quote=first_line[:200] or unit.text[:120],
                        ),
                    )

            lower = unit.text.lower()
            for ctype, title, needle in clause_keywords:
                pos = lower.find(needle)
                if pos != -1:
                    start = max(0, pos - 30)
                    end = min(len(unit.text), pos + 140)
                    quote = unit.text[start:end].strip()
                    auto_renew = True if ctype == "renewal" and "auto" in lower else None
                    clauses.append(
                        LLMContractClause(
                            clause_type=ctype,  # type: ignore[arg-type]
                            title=title,
                            summary=quote[:200],
                            auto_renewal=auto_renew,
                            evidence=LLMEvidenceRef(source_id=unit.source_id, quote=quote),
                        )
                    )

            if "unlimited liability" in lower:
                pos = lower.find("unlimited liability")
                quote = unit.text[max(0, pos - 25) : min(len(unit.text), pos + 100)].strip()
                risks.append(
                    LLMContractRisk(
                        title="Potential unlimited liability",
                        category="unlimited_liability",
                        severity="high",
                        explanation="The excerpt references unlimited liability. Review liability caps with legal counsel.",
                        relevant_clause="Liability",
                        clause_present=True,
                        evidence=LLMEvidenceRef(source_id=unit.source_id, quote=quote),
                    )
                )

            if "automatically renew" in lower or "auto-renew" in lower:
                needle = "automatically renew" if "automatically renew" in lower else "auto-renew"
                pos = lower.find(needle)
                quote = unit.text[max(0, pos - 25) : min(len(unit.text), pos + 100)].strip()
                risks.append(
                    LLMContractRisk(
                        title="Automatic renewal condition",
                        category="automatic_renewal",
                        severity="medium",
                        explanation="The contract appears to include automatic renewal language. Check opt-out notice deadlines.",
                        relevant_clause="Renewal",
                        clause_present=True,
                        evidence=LLMEvidenceRef(source_id=unit.source_id, quote=quote),
                    )
                )

        return LLMContractAnalysisOutput(
            contract_type=contract_type,
            clauses=clauses[:20],
            risks=risks[:10],
        )

    def compare_document_diffs(
        self,
        *,
        diffs: Sequence[DiffPromptItem],
        source_title: str,
        target_title: str,
    ) -> LLMDocumentComparisonOutput:
        """Deterministic offline diff classifier copying exact source/target quotes."""
        if not diffs:
            return LLMDocumentComparisonOutput()

        changes: list[LLMClassifiedChange] = []
        for d in diffs[:20]:
            combined = f"{d.source_text or ''} {d.target_text or ''}".lower()
            if any(k in combined for k in ("$", "₹", "€", "£", "usd", "inr", "payment", "invoice", "fee")):
                category, impact, label = "monetary_payment", "high", "Payment / monetary change"
            elif any(k in combined for k in ("liabilit", "indemnif")):
                category, impact, label = "liability", "high", "Liability / indemnification change"
            elif "terminat" in combined or "notice" in combined:
                category, impact, label = "termination", "high", "Termination / notice change"
            elif "renew" in combined:
                category, impact, label = "renewal", "medium", "Renewal condition change"
            elif "confidential" in combined:
                category, impact, label = "confidentiality", "medium", "Confidentiality change"
            elif re.search(r"\d{4}-\d{2}-\d{2}|\bdeadline\b|\beffective\b|\bexpir", combined):
                category, impact, label = "date_deadline", "medium", "Date / deadline change"
            elif any(k in combined for k in ("shall", "must", "obligation", "responsible")):
                category, impact, label = "obligations", "medium", "Obligation change"
            else:
                category, impact, label = "content", "low", f"Content {d.change_type}"

            changes.append(
                LLMClassifiedChange(
                    diff_id=d.diff_id,
                    category=category,  # type: ignore[arg-type]
                    impact=impact,  # type: ignore[arg-type]
                    title=label,
                    explanation=f"Detected {d.change_type} content between {source_title} and {target_title}.",
                    source_quote=d.source_text[:180] if d.source_text else None,
                    target_quote=d.target_text[:180] if d.target_text else None,
                )
            )

        summary = f"Identified {len(diffs)} substantive diff item(s) between {source_title} and {target_title}."
        return LLMDocumentComparisonOutput(summary=summary, changes=changes)


def create_llm_provider(settings: Settings | None = None) -> LLMProvider:
    """Instantiate the configured LLM provider lazily from application settings."""
    cfg = settings or get_settings()
    provider = cfg.llm_provider.lower()

    if provider == "mock":
        return MockLLMProvider()

    if provider == "gemini":
        return GeminiLLMProvider(
            api_key=cfg.gemini_api_key,
            model=cfg.llm_model,
        )

    raise ValueError(f"Unsupported LLM_PROVIDER: {cfg.llm_provider!r}")