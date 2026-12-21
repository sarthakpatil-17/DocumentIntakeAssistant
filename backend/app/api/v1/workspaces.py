import re
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    WorkspaceContext,
    get_client_ip,
    get_current_user,
    get_request_id,
    get_workspace_context,
    require_workspace_roles,
)
from app.core.database import get_db
from app.db.models import User, Workspace, WorkspaceMembership, WorkspaceRole
from app.schemas.workspace import (
    WorkspaceCreateRequest,
    WorkspaceMemberAddRequest,
    WorkspaceMemberResponse,
    WorkspaceMemberRoleUpdateRequest,
    WorkspaceResponse,
    WorkspaceUpdateRequest,
)
from app.services.audit import record_audit_event


router = APIRouter(prefix="/workspaces", tags=["workspaces"])

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    base = _SLUG_RE.sub("-", name.lower()).strip("-")[:60] or "workspace"
    return f"{base}-{uuid4().hex[:8]}"


def _to_workspace_response(ws: Workspace, role: str) -> WorkspaceResponse:
    return WorkspaceResponse(
        id=ws.id,
        name=ws.name,
        slug=ws.slug,
        data_residency_policy=ws.data_residency_policy,
        default_llm_provider=ws.default_llm_provider,
        role=role,
        created_at=ws.created_at,
        updated_at=ws.updated_at,
    )


def _count_admins(db: Session, workspace_id: UUID) -> int:
    return (
        db.execute(
            select(func.count(WorkspaceMembership.id)).where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == WorkspaceRole.ADMIN.value,
            )
        ).scalar_one()
        or 0
    )


@router.get("", response_model=list[WorkspaceResponse])
def list_workspaces(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[WorkspaceResponse]:
    rows = db.execute(
        select(Workspace, WorkspaceMembership)
        .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
        .where(WorkspaceMembership.user_id == current_user.id)
        .order_by(Workspace.created_at.asc())
    ).all()
    return [_to_workspace_response(ws, m.role) for ws, m in rows]


@router.post("", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceResponse:
    if payload.data_residency_policy == "local_only" and payload.default_llm_provider == "gemini":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="local_only workspaces cannot default to cloud LLM provider 'gemini'.",
        )

    ws = Workspace(
        name=payload.name.strip(),
        slug=_slugify(payload.name),
        data_residency_policy=payload.data_residency_policy,
        default_llm_provider=payload.default_llm_provider,
    )
    db.add(ws)
    db.flush()

    membership = WorkspaceMembership(
        workspace_id=ws.id,
        user_id=current_user.id,
        role=WorkspaceRole.ADMIN.value,
    )
    db.add(membership)
    db.flush()

    record_audit_event(
        db,
        action="workspace.created",
        resource_type="workspace",
        resource_id=str(ws.id),
        workspace_id=ws.id,
        actor_user_id=current_user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={
            "data_residency_policy": ws.data_residency_policy,
            "default_llm_provider": ws.default_llm_provider,
        },
    )
    db.commit()
    db.refresh(ws)
    return _to_workspace_response(ws, membership.role)


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
def get_workspace(
    ctx: WorkspaceContext = Depends(get_workspace_context),
) -> WorkspaceResponse:
    return _to_workspace_response(ctx.workspace, ctx.role)


@router.patch("/{workspace_id}", response_model=WorkspaceResponse)
def update_workspace(
    payload: WorkspaceUpdateRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_roles(WorkspaceRole.ADMIN)),
    db: Session = Depends(get_db),
) -> WorkspaceResponse:
    ws = ctx.workspace
    target_policy = payload.data_residency_policy or ws.data_residency_policy
    target_provider = payload.default_llm_provider or ws.default_llm_provider
    if target_policy == "local_only" and target_provider == "gemini":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="local_only workspaces cannot use cloud LLM provider 'gemini'.",
        )

    fields_updated: list[str] = []
    if payload.name is not None:
        ws.name = payload.name.strip()
        fields_updated.append("name")
    if payload.data_residency_policy is not None:
        ws.data_residency_policy = payload.data_residency_policy
        fields_updated.append("data_residency_policy")
    if payload.default_llm_provider is not None:
        ws.default_llm_provider = payload.default_llm_provider
        fields_updated.append("default_llm_provider")

    record_audit_event(
        db,
        action="workspace.updated",
        resource_type="workspace",
        resource_id=str(ws.id),
        workspace_id=ws.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={
            "fields_updated": fields_updated,
            "data_residency_policy": ws.data_residency_policy,
            "default_llm_provider": ws.default_llm_provider,
        },
    )
    db.commit()
    db.refresh(ws)
    return _to_workspace_response(ws, ctx.role)


@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberResponse])
def list_members(
    ctx: WorkspaceContext = Depends(get_workspace_context),
    db: Session = Depends(get_db),
) -> list[WorkspaceMemberResponse]:
    rows = db.execute(
        select(WorkspaceMembership, User)
        .join(User, User.id == WorkspaceMembership.user_id)
        .where(WorkspaceMembership.workspace_id == ctx.workspace.id)
        .order_by(WorkspaceMembership.created_at.asc())
    ).all()
    return [
        WorkspaceMemberResponse(
            id=m.id,
            workspace_id=m.workspace_id,
            user_id=m.user_id,
            email=u.email,
            full_name=u.full_name,
            role=m.role,
            created_at=m.created_at,
            updated_at=m.updated_at,
        )
        for m, u in rows
    ]


@router.post(
    "/{workspace_id}/members",
    response_model=WorkspaceMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_member(
    payload: WorkspaceMemberAddRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_roles(WorkspaceRole.ADMIN)),
    db: Session = Depends(get_db),
) -> WorkspaceMemberResponse:
    target_email = str(payload.email).strip().lower()
    target_user = db.execute(select(User).where(User.email == target_email)).scalar_one_or_none()
    if target_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User with that email was not found.",
        )

    existing = db.execute(
        select(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == ctx.workspace.id,
            WorkspaceMembership.user_id == target_user.id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is already a member of this workspace.",
        )

    membership = WorkspaceMembership(
        workspace_id=ctx.workspace.id,
        user_id=target_user.id,
        role=payload.role,
    )
    db.add(membership)
    db.flush()

    record_audit_event(
        db,
        action="workspace.member_added",
        resource_type="workspace_membership",
        resource_id=str(membership.id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"target_user_id": str(target_user.id), "new_role": payload.role},
    )
    db.commit()
    db.refresh(membership)

    return WorkspaceMemberResponse(
        id=membership.id,
        workspace_id=membership.workspace_id,
        user_id=target_user.id,
        email=target_user.email,
        full_name=target_user.full_name,
        role=membership.role,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )


@router.patch("/{workspace_id}/members/{member_user_id}", response_model=WorkspaceMemberResponse)
def update_member_role(
    member_user_id: UUID,
    payload: WorkspaceMemberRoleUpdateRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_roles(WorkspaceRole.ADMIN)),
    db: Session = Depends(get_db),
) -> WorkspaceMemberResponse:
    row = db.execute(
        select(WorkspaceMembership, User)
        .join(User, User.id == WorkspaceMembership.user_id)
        .where(
            WorkspaceMembership.workspace_id == ctx.workspace.id,
            WorkspaceMembership.user_id == member_user_id,
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace member not found.",
        )

    membership, target_user = row
    if (
        membership.role == WorkspaceRole.ADMIN.value
        and payload.role != WorkspaceRole.ADMIN.value
        and _count_admins(db, ctx.workspace.id) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot demote the last admin of a workspace.",
        )

    previous_role = membership.role
    membership.role = payload.role

    record_audit_event(
        db,
        action="workspace.member_role_changed",
        resource_type="workspace_membership",
        resource_id=str(membership.id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={
            "target_user_id": str(target_user.id),
            "previous_role": previous_role,
            "new_role": payload.role,
        },
    )
    db.commit()
    db.refresh(membership)

    return WorkspaceMemberResponse(
        id=membership.id,
        workspace_id=membership.workspace_id,
        user_id=target_user.id,
        email=target_user.email,
        full_name=target_user.full_name,
        role=membership.role,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )


@router.delete("/{workspace_id}/members/{member_user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    member_user_id: UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_roles(WorkspaceRole.ADMIN)),
    db: Session = Depends(get_db),
) -> None:
    membership = db.execute(
        select(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == ctx.workspace.id,
            WorkspaceMembership.user_id == member_user_id,
        )
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace member not found.",
        )

    if (
        membership.role == WorkspaceRole.ADMIN.value
        and _count_admins(db, ctx.workspace.id) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot remove the last admin of a workspace.",
        )

    previous_role = membership.role
    membership_id = membership.id
    db.delete(membership)

    record_audit_event(
        db,
        action="workspace.member_removed",
        resource_type="workspace_membership",
        resource_id=str(membership_id),
        workspace_id=ctx.workspace.id,
        actor_user_id=ctx.user.id,
        request_id=get_request_id(request),
        ip_addr=get_client_ip(request),
        metadata={"target_user_id": str(member_user_id), "previous_role": previous_role},
    )
    db.commit()
