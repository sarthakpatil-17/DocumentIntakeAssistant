from typing import Optional
from pydantic import BaseModel, Field


class Executor(BaseModel):
    name: Optional[str] = None
    relationship: Optional[str] = None


class WishesState(BaseModel):
    """
    Structured source of truth for the Personal Wishes Document.

    None means the user has not provided or confirmed the information yet.
    An empty list means the user explicitly confirmed that there are none.
    """

    full_name: Optional[str] = None
    home_address: Optional[str] = None

    covers_worldwide_assets: Optional[bool] = None

    has_children: Optional[bool] = None
    children: list[str] = Field(default_factory=list)

    executor: Executor = Field(default_factory=Executor)

    specific_gifts: Optional[list[str]] = None

    has_additional_wishes: Optional[bool] = None
    additional_wishes: Optional[str] = None