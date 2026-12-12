"""Authentication endpoints: first-run setup, login, logout, me, password change."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.auth.passwords import hash_password, verify_password
from app.auth.service import (
    AuthContext,
    authenticate_user,
    bootstrap_first_owner,
    get_current_auth,
    needs_first_run_setup,
    revoke_session,
)
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import Membership, Workspace
from app.db.session import get_db_session

router = APIRouter(prefix="/auth", tags=["auth"])


class SetupRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=10, max_length=200)
    workspace_name: str = Field(default="Default Workspace", min_length=1, max_length=200)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=10, max_length=200)


def _set_auth_cookies(response: Response, raw_token: str, csrf_token: str) -> None:
    settings = get_settings()
    max_age = settings.session_ttl_hours * 3600
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=max_age,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(settings.session_cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")


@router.get("/status")
async def auth_status(db: AsyncSession = Depends(get_db_session)) -> dict:
    return {"needs_setup": await needs_first_run_setup(db)}


@router.post("/setup", status_code=201)
async def first_run_setup(
    body: SetupRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    user, ws, raw_token, sess = await bootstrap_first_owner(
        db,
        email=str(body.email),
        display_name=body.display_name,
        password=body.password,
        workspace_name=body.workspace_name,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    _set_auth_cookies(response, raw_token, sess.csrf_token)
    return {
        "user": {
            "id": str(user.id),
            "email": user.email,
            "display_name": user.display_name,
            "is_system_owner": user.is_system_owner,
        },
        "workspace": {"id": str(ws.id), "slug": ws.slug, "name": ws.name, "role": "owner"},
        "csrf_token": sess.csrf_token,
    }


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    user, raw_token, sess = await authenticate_user(
        db,
        email=str(body.email),
        password=body.password,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    _set_auth_cookies(response, raw_token, sess.csrf_token)
    memberships = (
        await db.execute(
            select(Workspace, Membership.role)
            .join(Membership, Membership.workspace_id == Workspace.id)
            .where(Membership.user_id == user.id)
            .order_by(Workspace.created_at.asc())
        )
    ).all()
    return {
        "user": {
            "id": str(user.id),
            "email": user.email,
            "display_name": user.display_name,
            "is_system_owner": user.is_system_owner,
        },
        "workspaces": [
            {"id": str(w.id), "slug": w.slug, "name": w.name, "role": role} for w, role in memberships
        ],
        "csrf_token": sess.csrf_token,
    }


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await revoke_session(db, auth.session, ip_address=request.client.host if request.client else None)
    _clear_auth_cookies(response)
    return {"ok": True}


@router.get("/me")
async def me(
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    memberships = (
        await db.execute(
            select(Workspace, Membership.role)
            .join(Membership, Membership.workspace_id == Workspace.id)
            .where(Membership.user_id == auth.user.id)
            .order_by(Workspace.created_at.asc())
        )
    ).all()
    return {
        "user": {
            "id": str(auth.user.id),
            "email": auth.user.email,
            "display_name": auth.user.display_name,
            "is_system_owner": auth.user.is_system_owner,
        },
        "workspaces": [
            {
                "id": str(w.id),
                "slug": w.slug,
                "name": w.name,
                "role": role,
                "active_embedding_model": w.active_embedding_model,
                "active_index_version": w.active_index_version,
            }
            for w, role in memberships
        ],
        "csrf_token": auth.session.csrf_token,
    }


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    if not verify_password(body.current_password, auth.user.password_hash):
        raise AppError(400, "Incorrect Password", "Current password is incorrect.", code="incorrect_password")
    auth.user.password_hash = hash_password(body.new_password)
    await record_audit_event(
        db,
        action="auth.password_changed",
        resource_type="user",
        resource_id=str(auth.user.id),
        actor_user_id=auth.user.id,
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return {"ok": True}

