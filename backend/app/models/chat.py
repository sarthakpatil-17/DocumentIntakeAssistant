from typing import Optional

from pydantic import BaseModel

from app.models.state import WishesState


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str


class ChatResponse(BaseModel):
    session_id: str
    assistant_message: str
    state: WishesState
    document: str