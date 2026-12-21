from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


RoleLiteral = Literal["admin", "reviewer", "analyst", "viewer"]
PolicyLiteral = Literal["cloud_allowed", "local_only"]
ProviderLiteral = Literal["mock", "gemini"]


class WorkspaceCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    data_residency_policy: PolicyLiteral = "local_only"
    default_llm_provider: ProviderLiteral = "mock"


class WorkspaceUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    data_residency_policy: Optional[PolicyLiteral] = None
    default_llm_provider: Optional[ProviderLiteral] = None


class WorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    data_residency_policy: str
    default_llm_provider: str
    role: str
    created_at: datetime
    updated_at: datetime


class WorkspaceMemberAddRequest(BaseModel):
    email: EmailStr
    role: RoleLiteral = "viewer"


class WorkspaceMemberRoleUpdateRequest(BaseModel):
    role: RoleLiteral


class WorkspaceMemberResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    user_id: UUID
    email: str
    full_name: str
    role: str
    created_at: datetime
    updated_at: datetime
