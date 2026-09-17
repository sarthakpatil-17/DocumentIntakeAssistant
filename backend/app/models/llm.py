from typing import Optional

from pydantic import BaseModel

from app.models.state import Executor


class WishesUpdates(BaseModel):
    """Partial field updates extracted from a single user message."""

    full_name: Optional[str] = None
    home_address: Optional[str] = None
    covers_worldwide_assets: Optional[bool] = None

    has_children: Optional[bool] = None
    children: Optional[list[str]] = None

    executor: Optional[Executor] = None

    specific_gifts: Optional[list[str]] = None

    has_additional_wishes: Optional[bool] = None
    additional_wishes: Optional[str] = None


class LLMExtractionResponse(BaseModel):
    """Validation contract for LLM extraction output."""

    updates: WishesUpdates
    needs_clarification: bool
    clarification_question: Optional[str] = None