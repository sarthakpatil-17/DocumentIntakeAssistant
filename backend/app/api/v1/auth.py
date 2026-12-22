from datetime import datetime, timedelta, timezone
import re
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_client_ip, get_current_user, get_request_id
from app.core.config import get_settings
from app.core.database import get_db
from app.core.rate_limit import auth_rate_limiter
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.db.models import (
    DataResidencyPolicy,
    RefreshToken,
    User,
    Workspace,
    WorkspaceMembership,
    WorkspaceRole,
)
from app.schemas.auth import (
    AuthTokenResponse,
    LoginRequest,
    LogoutRequest,
    MeResponse,
    RefreshRequest,
    RegisterRequest,
    UserResponse,
    WorkspaceMembershipSummary,
)
from app.services.audit import record_audit_event


router = APIRouter(prefix="/auth", tags=["auth"])

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _build_slug(name: str) -> str:
    base = _SLUG_RE.sub("-", name.lower()).strip("-")[:60] or "workspace"
    return f"{base}-{uuid4().hex[:8]}"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _list_user_workspace_summaries(db: Session, user_id: UUID) -> list[WorkspaceMembershipSummary]:
    rows = db.execute(
        select(Workspace, WorkspaceMembership)
        .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
        .where(WorkspaceMembership.user_id == user_id)
        .order_by(Workspace.created_at.asc())
    ).all()
    return [
        WorkspaceMembershipSummary(
            workspace_id=ws.id,
            workspace_name=ws.name,
            workspace_slug=ws.slug,
            role=m.role,
            data_residency_policy=ws.data_residency_policy,
            default_llm_provider=ws.default_llm_provider,
        )
        for ws, m in rows
    ]


def _issue_session_tokens(
    db: Session,
    *,
    user: User,
    request: Request,
    response: Response,
    family_id: Optional[UUID] = None,
) -> tuple[str, int, str, RefreshToken]:
    settings = get_settings()
    access_token, expires_in = create_access_token(user.id, settings)
    raw_refresh = generate_refresh_token()
    now = datetime.now(timezone.utc)
    refresh_row = RefreshToken(
        user_id=user.id,
        token_hash=hash_refresh_token(raw_refresh),
        family_id=family_id or uuid4(),
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        user_agent=(request.headers.get("user-agent") or "")[:255] or None,
        ip_addr=get_client_ip(request),
    )
    db.add(refresh_row)
    db.flush()

    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=raw_refresh,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        max_age=settings.refresh_token_expire_days * 86400,
        path="/api/v1/auth",
    )
    return access_token, expires_in, raw_refresh, refresh_row


def _extract_raw_refresh_token(body_token: Optional[str], request: Request) -> Optional[str]:
    if body_token:
        return body_token.strip()
    cookie_token = request.cookies.get(get_settings().refresh_cookie_name)
    return cookie_token.strip() if cookie_token else None


def _enforce_rate_limit(scope: str, request: Request, limit: int) -> None:
    allowed, retry_after = auth_rate_limiter.check(
        scope,
        get_client_ip(request) or "unknown",
        limit=limit,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please wait and try again.",
            headers={"Retry-After": str(retry_after)},
        )


def _unauthorized_and_clear_refresh_cookie(detail: str) -> JSONResponse:
    settings = get_settings()
    resp = JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": detail},
    )
    resp.delete_cookie(
        key=settings.refresh_cookie_name,
        path="/api/v1/auth",
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
    )
    return resp


@router.post("/register", response_model=AuthTokenResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    settings = get_settings()
    _enforce_rate_limit("register", request, settings.auth_register_rate_limit)
    if not settings.allow_public_registration:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration is disabled.",
        )

    normalized_email = str(payload.email).strip().lower()
    existing = db.execute(select(User).where(User.email == normalized_email)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        is_active=True,
        last_login_at=datetime.now(timezone.utc),
    )
    db.add(user)
    db.flush()

    ws_name = (payload.workspace_name or f"{user.full_name}'s Workspace").strip()[:120]
    workspace = Workspace(
        name=ws_name,
        slug=_build_slug(ws_name),
        data_residency_policy=DataResidencyPolicy.LOCAL_ONLY.value,
        default_llm_provider="mock",
    )
    db.add(workspace)
    db.flush()

    membership = WorkspaceMembership(
        workspace_id=workspace.id,
        user_id=user.id,
        role=WorkspaceRole.ADMIN.value,
    )
    db.add(membership)
    db.flush()

    access_token, expires_in, raw_refresh, _ = _issue_session_tokens(
        db, user=user, request=request, response=response
    )

    record_audit_event(
        db,
        action="auth.register",
        resource_type="user",
        resource_id=str(user.id),
        workspace_id=workspace.id,
        actor_user_id=user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"new_role": WorkspaceRole.ADMIN.value},
    )
    db.commit()
    db.refresh(user)

    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        refresh_token=raw_refresh,
        user=UserResponse.model_validate(user),
        workspaces=_list_user_workspace_summaries(db, user.id),
    )


@router.post("/login", response_model=AuthTokenResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    _enforce_rate_limit("login", request, get_settings().auth_login_rate_limit)
    normalized_email = str(payload.email).strip().lower()
    user = db.execute(select(User).where(User.email == normalized_email)).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(payload.password, user.password_hash):
        record_audit_event(
            db,
            action="auth.login_failed",
            resource_type="user",
            resource_id=str(user.id) if user else None,
            actor_user_id=user.id if user else None,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            metadata={"reason": "invalid_credentials"},
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    user.last_login_at = datetime.now(timezone.utc)
    access_token, expires_in, raw_refresh, _ = _issue_session_tokens(
        db, user=user, request=request, response=response
    )

    workspaces = _list_user_workspace_summaries(db, user.id)
    primary_ws_id = workspaces[0].workspace_id if workspaces else None
    record_audit_event(
        db,
        action="auth.login",
        resource_type="user",
        resource_id=str(user.id),
        workspace_id=primary_ws_id,
        actor_user_id=user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"expires_in_seconds": expires_in},
    )
    db.commit()
    db.refresh(user)

    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        refresh_token=raw_refresh,
        user=UserResponse.model_validate(user),
        workspaces=workspaces,
    )


@router.post("/refresh", response_model=AuthTokenResponse)
def refresh(
    payload: RefreshRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthTokenResponse | JSONResponse:
    _enforce_rate_limit("refresh", request, get_settings().auth_refresh_rate_limit)
    raw_token = _extract_raw_refresh_token(payload.refresh_token, request)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token is required.",
        )

    token_hash = hash_refresh_token(raw_token)
    stored = db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
    ).scalar_one_or_none()
    if stored is None:
        return _unauthorized_and_clear_refresh_cookie("Invalid refresh token.")

    now = datetime.now(timezone.utc)

    # Reuse detection: if an already-revoked token is presented again, revoke the entire family.
    if stored.revoked_at is not None:
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == stored.family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        record_audit_event(
            db,
            action="auth.refresh_token_reuse_detected",
            resource_type="refresh_token",
            resource_id=str(stored.id),
            actor_user_id=stored.user_id,
            request_id=get_request_id(request),
            ip_addr=get_client_ip(request),
            metadata={"revoked_family": True},
            commit=True,
        )
        return _unauthorized_and_clear_refresh_cookie("Refresh token has been revoked.")

    if _ensure_utc(stored.expires_at) <= now:
        stored.revoked_at = now
        db.commit()
        return _unauthorized_and_clear_refresh_cookie("Refresh token has expired.")

    user = db.get(User, stored.user_id)
    if user is None or not user.is_active:
        stored.revoked_at = now
        db.commit()
        return _unauthorized_and_clear_refresh_cookie("User account is unavailable.")

    access_token, expires_in, new_raw_refresh, new_row = _issue_session_tokens(
        db,
        user=user,
        request=request,
        response=response,
        family_id=stored.family_id,
    )
    stored.revoked_at = now
    stored.replaced_by_id = new_row.id

    record_audit_event(
        db,
        action="auth.token_refreshed",
        resource_type="refresh_token",
        resource_id=str(new_row.id),
        actor_user_id=user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
    )
    db.commit()

    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        refresh_token=new_raw_refresh,
        user=UserResponse.model_validate(user),
        workspaces=_list_user_workspace_summaries(db, user.id),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    payload: LogoutRequest,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    settings = get_settings()
    raw_token = _extract_raw_refresh_token(payload.refresh_token, request)
    now = datetime.now(timezone.utc)

    if raw_token:
        token_hash = hash_refresh_token(raw_token)
        stored = db.execute(
            select(RefreshToken).where(
                RefreshToken.token_hash == token_hash,
                RefreshToken.user_id == current_user.id,
            )
        ).scalar_one_or_none()
        if stored is not None and stored.revoked_at is None:
            stored.revoked_at = now

    record_audit_event(
        db,
        action="auth.logout",
        resource_type="user",
        resource_id=str(current_user.id),
        actor_user_id=current_user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
    )
    db.commit()

    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path="/api/v1/auth",
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=MeResponse)
def me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeResponse:
    return MeResponse(
        user=UserResponse.model_validate(current_user),
        workspaces=_list_user_workspace_summaries(db, current_user.id),
    )
