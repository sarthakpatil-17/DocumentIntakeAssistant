from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
import ipaddress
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
from app.db.models import DataResidencyPolicy, User, Workspace, WorkspaceMembership, WorkspaceRole
from app.services.document_indexing import IndexTaskDispatcher
from app.services.document_processing import TaskDispatcher
from app.services.embeddings import EmbeddingProvider, create_embedding_provider
from app.services.llm_service import LLMProvider, create_llm_provider
from app.services.storage import StorageService, create_storage_service


def get_parse_task_dispatcher() -> TaskDispatcher:
    """Resolve the Celery parse dispatcher lazily (easily overridden in tests)."""
    from app.worker.celery_app import dispatch_parse_version_task

    return dispatch_parse_version_task


def get_index_task_dispatcher() -> IndexTaskDispatcher:
    """Resolve the Celery index dispatcher lazily (easily overridden in tests)."""
    from app.worker.celery_app import dispatch_index_version_task

    return dispatch_index_version_task


@lru_cache(maxsize=4)
def _cached_embedding_provider(
    provider: str,
    model: str,
    dimension: int,
    api_key: str,
    timeout_ms: int,
) -> EmbeddingProvider:
    settings = get_settings()
    return create_embedding_provider(settings)


def get_embedding_provider() -> EmbeddingProvider:
    """Resolve the configured embedding provider (cached to reuse HTTP clients)."""
    settings = get_settings()
    return _cached_embedding_provider(
        settings.embedding_provider,
        settings.embedding_model,
        settings.embedding_dimension,
        settings.gemini_api_key or "",
        int(settings.gemini_timeout_seconds * 1000),
    )


def clear_embedding_provider_cache() -> None:
    _cached_embedding_provider.cache_clear()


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


def _is_trusted_proxy_peer(peer_ip: Optional[str], trusted_entries: list[str]) -> bool:
    if not peer_ip or not trusted_entries:
        return False
    try:
        peer = ipaddress.ip_address(peer_ip.strip())
    except ValueError:
        return False
    for entry in trusted_entries:
        try:
            if "/" in entry:
                if peer in ipaddress.ip_network(entry, strict=False):
                    return True
            elif peer == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def get_client_ip(request: Request) -> Optional[str]:
    settings = get_settings()
    peer_ip = request.client.host if request.client else None
    if settings.trust_proxy_headers and _is_trusted_proxy_peer(peer_ip, settings.trusted_proxy_ips):
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            # Use the right-most untrusted hop? Standard single-proxy deployments prepend/append;
            # take first syntactically valid IP only from an explicitly trusted proxy peer.
            first_hop = forwarded_for.split(",", 1)[0].strip()
            try:
                return str(ipaddress.ip_address(first_hop))[:45]
            except ValueError:
                return peer_ip
    return peer_ip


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


@lru_cache(maxsize=4)
def _cached_v1_llm_provider(
    provider: str,
    model: str,
    api_key: str,
    timeout_ms: int,
) -> LLMProvider:
    return create_llm_provider(get_settings())


def clear_v1_llm_provider_cache() -> None:
    _cached_v1_llm_provider.cache_clear()


def get_llm_provider(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> LLMProvider:
    """
    Resolve the configured LLM provider (easily overridden in tests).
    Blocks cloud Gemini instantiation for local-only workspaces before any API key
    or client initialization, and never silently falls back between providers.
    """
    settings = get_settings()
    if (
        ctx.workspace.data_residency_policy == DataResidencyPolicy.LOCAL_ONLY.value
        and settings.llm_provider.lower() == "gemini"
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "LLM_BLOCKED_LOCAL_ONLY",
                "message": "Cloud LLM processing is disabled for local-only workspaces.",
            },
        )
    try:
        return _cached_v1_llm_provider(
            settings.llm_provider.lower(),
            settings.llm_model,
            settings.gemini_api_key or "",
            int(settings.gemini_timeout_seconds * 1000),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "LLM_NOT_CONFIGURED",
                "message": "The configured LLM provider is not properly configured.",
            },
        ) from exc
