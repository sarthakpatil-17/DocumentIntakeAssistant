from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import decode_access_token
from app.db.models import User, Workspace, WorkspaceMembership, WorkspaceRole
from app.services.storage import StorageService, create_storage_service


bearer_scheme = HTTPBearer(auto_error=False)


@lru_cache(maxsize=1)
def _cached_storage_service() -> StorageService:
    return create_storage_service(get_settings())


def get_storage_service() -> StorageService:
    """Resolve storage client lazily so M0 mock startup never requires SeaweedFS/S3."""
    return _cached_storage_service()


def clear_storage_service_cache() -> None:
    _cached_storage_service.cache_clear()


def get_request_id(request: Request) -> Optional[str]:
    return getattr(request.state, "request_id", None)


def get_client_ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = decode_access_token(credentials.credentials, get_settings())
        user_id = UUID(str(payload["sub"]))
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is unavailable.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


@dataclass(frozen=True)
class WorkspaceContext:
    user: User
    workspace: Workspace
    membership: WorkspaceMembership

    @property
    def role(self) -> str:
        return self.membership.role


def get_workspace_context(
    workspace_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceContext:
    """Authorize that the authenticated user belongs to the target workspace."""
    row = db.execute(
        select(Workspace, WorkspaceMembership)
        .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
        .where(
            Workspace.id == workspace_id,
            WorkspaceMembership.user_id == current_user.id,
        )
    ).first()

    if row is None:
        # Return 404 to avoid leaking whether an unauthorized workspace ID exists.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace not found.",
        )

    workspace, membership = row
    return WorkspaceContext(user=current_user, workspace=workspace, membership=membership)


def require_workspace_roles(*allowed_roles: WorkspaceRole) -> Callable[..., WorkspaceContext]:
    allowed = {role.value for role in allowed_roles}

    def _dependency(ctx: WorkspaceContext = Depends(get_workspace_context)) -> WorkspaceContext:
        if ctx.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient workspace permissions for this action.",
            )
        return ctx

    return _dependency
