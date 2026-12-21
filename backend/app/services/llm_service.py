import os
import re
from abc import ABC, abstractmethod
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types

from app.core.config import Settings, get_settings
from app.models.llm import LLMExtractionResponse, WishesUpdates
from app.models.state import Executor
from app.prompts.extraction import EXTRACTION_SYSTEM_PROMPT


load_dotenv()


class LLMProvider(ABC):
    """Interface for LLM providers."""

    @abstractmethod
    def extract(self, user_message: str) -> LLMExtractionResponse:
        """Extract structured information from a user message."""
        raise NotImplementedError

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

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        settings = get_settings()
        self.api_key = api_key or settings.gemini_api_key or os.getenv("GEMINI_API_KEY")

        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is not configured.")

        self.client = genai.Client(api_key=self.api_key)
        self.model = model or settings.llm_model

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

        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=LLMExtractionResponse,
                temperature=0,
            ),
        )

        if not response.text:
            raise ValueError("Gemini returned an empty response.")

        try:
            return LLMExtractionResponse.model_validate_json(response.text)
        except Exception as exc:
            raise ValueError(
                "Gemini returned an invalid structured response."
            ) from exc


class MockLLMProvider(LLMProvider):
    """
    Deterministic local substitute for an LLM.

    This implementation is intentionally simple and exists so the
    complete application can run without an external LLM API.
    """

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