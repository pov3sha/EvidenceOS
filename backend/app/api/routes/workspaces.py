"""Workspace and membership management with strict RBAC."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.auth.passwords import hash_password
from app.auth.service import AuthContext, get_current_auth, get_workspace_membership, slugify_workspace
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import Membership, User, Workspace
from app.db.session import get_db_session

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class CreateWorkspaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)


class AddMemberRequest(BaseModel):
    email: EmailStr
    display_name: str | None = Field(default=None, max_length=200)
    password: str | None = Field(default=None, min_length=10, max_length=200)
    role: str = Field(pattern="^(owner|admin|editor|viewer)$")


class UpdateMemberRoleRequest(BaseModel):
    role: str = Field(pattern="^(owner|admin|editor|viewer)$")


@router.get("")
async def list_workspaces(
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    rows = (
        await db.execute(
            select(Workspace, Membership.role)
            .join(Membership, Membership.workspace_id == Workspace.id)
            .where(Membership.user_id == auth.user.id)
            .order_by(Workspace.created_at.asc())
        )
    ).all()
    return {
        "items": [
            {
                "id": str(w.id),
                "slug": w.slug,
                "name": w.name,
                "description": w.description,
                "role": role,
                "active_embedding_model": w.active_embedding_model,
                "active_index_version": w.active_index_version,
                "corpus_revision": w.corpus_revision,
            }
            for w, role in rows
        ]
    }


@router.post("", status_code=201)
async def create_workspace(
    body: CreateWorkspaceRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    settings = get_settings()
    base_slug = slugify_workspace(body.name)
    existing = (await db.execute(select(Workspace.id).where(Workspace.slug == base_slug))).scalar_one_or_none()
    slug = f"{base_slug}-{uuid.uuid4().hex[:6]}" if existing else base_slug

    ws = Workspace(
        id=uuid.uuid4(),
        slug=slug,
        name=body.name.strip(),
        description=body.description,
        active_embedding_model=settings.default_embedding_model,
    )
    db.add(ws)
    await db.flush()
    db.add(Membership(workspace_id=ws.id, user_id=auth.user.id, role="owner"))
    await record_audit_event(
        db,
        action="workspace.created",
        resource_type="workspace",
        resource_id=str(ws.id),
        workspace_id=ws.id,
        actor_user_id=auth.user.id,
        ip_address=request.client.host if request.client else None,
        details={"slug": ws.slug, "name": ws.name},
    )
    await db.commit()
    return {"id": str(ws.id), "slug": ws.slug, "name": ws.name, "description": ws.description, "role": "owner"}


@router.get("/{workspace_id}/members")
async def list_members(
    workspace_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    rows = (
        await db.execute(
            select(Membership, User)
            .join(User, Membership.user_id == User.id)
            .where(Membership.workspace_id == workspace_id)
            .order_by(Membership.created_at.asc())
        )
    ).all()
    return {
        "items": [
            {
                "user_id": str(u.id),
                "email": u.email,
                "display_name": u.display_name,
                "role": m.role,
                "created_at": m.created_at.isoformat(),
            }
            for m, u in rows
        ]
    }


@router.post("/{workspace_id}/members", status_code=201)
async def add_member(
    workspace_id: uuid.UUID,
    body: AddMemberRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    actor_m = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    if body.role == "owner" and actor_m.role != "owner":
        raise AppError(403, "Owner Required", "Only workspace owners can assign the owner role.", code="owner_required")

    email = str(body.email).strip().lower()
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        if not body.password:
            raise AppError(400, "Password Required", "New user account requires an initial password (min 10 chars).", code="password_required")
        user = User(
            id=uuid.uuid4(),
            email=email,
            display_name=(body.display_name or email.split("@")[0]).strip(),
            password_hash=hash_password(body.password),
            is_active=True,
        )
        db.add(user)
        await db.flush()

    existing_m = (
        await db.execute(
            select(Membership).where(Membership.workspace_id == workspace_id, Membership.user_id == user.id)
        )
    ).scalar_one_or_none()
    if existing_m is not None:
        raise AppError(409, "Already Member", "User is already a member of this workspace.", code="already_member")

    m = Membership(workspace_id=workspace_id, user_id=user.id, role=body.role)
    db.add(m)
    await record_audit_event(
        db,
        action="member.added",
        resource_type="membership",
        resource_id=str(user.id),
        workspace_id=workspace_id,
        actor_user_id=auth.user.id,
        ip_address=request.client.host if request.client else None,
        details={"email": user.email, "role": body.role},
    )
    await db.commit()
    return {"user_id": str(user.id), "email": user.email, "display_name": user.display_name, "role": m.role}


@router.patch("/{workspace_id}/members/{target_user_id}")
async def update_member_role(
    workspace_id: uuid.UUID,
    target_user_id: uuid.UUID,
    body: UpdateMemberRoleRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    actor_m = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    target = (
        await db.execute(
            select(Membership).where(Membership.workspace_id == workspace_id, Membership.user_id == target_user_id)
        )
    ).scalar_one_or_none()
    if target is None:
        raise AppError(404, "Member Not Found", "Member does not exist in this workspace.", code="member_not_found")
    if (target.role == "owner" or body.role == "owner") and actor_m.role != "owner":
        raise AppError(403, "Owner Required", "Only workspace owners can modify owner roles.", code="owner_required")

    old_role = target.role
    target.role = body.role
    await record_audit_event(
        db,
        action="member.role_updated",
        resource_type="membership",
        resource_id=str(target_user_id),
        workspace_id=workspace_id,
        actor_user_id=auth.user.id,
        ip_address=request.client.host if request.client else None,
        details={"old_role": old_role, "new_role": body.role},
    )
    await db.commit()
    return {"user_id": str(target_user_id), "role": target.role}


@router.delete("/{workspace_id}/members/{target_user_id}")
async def remove_member(
    workspace_id: uuid.UUID,
    target_user_id: uuid.UUID,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    actor_m = await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="admin")
    target = (
        await db.execute(
            select(Membership).where(Membership.workspace_id == workspace_id, Membership.user_id == target_user_id)
        )
    ).scalar_one_or_none()
    if target is None:
        raise AppError(404, "Member Not Found", "Member not found.", code="member_not_found")
    if target.role == "owner" and actor_m.role != "owner":
        raise AppError(403, "Owner Required", "Only owners can remove another owner.", code="owner_required")
    await db.delete(target)
    await record_audit_event(
        db,
        action="member.removed",
        resource_type="membership",
        resource_id=str(target_user_id),
        workspace_id=workspace_id,
        actor_user_id=auth.user.id,
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return {"ok": True}

