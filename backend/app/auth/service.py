"""Authentication, server-side sessions, CSRF, login throttling, and workspace RBAC."""
from __future__ import annotations

import hmac
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.auth.passwords import generate_opaque_token, hash_password, hash_token, verify_password
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.models import Document, DocumentACL, Membership, Session, User, Workspace
from app.db.session import get_db_session

ROLE_RANK: dict[str, int] = {
    "viewer": 1,
    "editor": 2,
    "admin": 3,
    "owner": 4,
}


@dataclass(slots=True)
class AuthContext:
    user: User
    session: Session


def slugify_workspace(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return base[:80] or f"workspace-{uuid.uuid4().hex[:8]}"


async def needs_first_run_setup(db: AsyncSession) -> bool:
    count = (await db.execute(select(func.count(User.id)))).scalar_one()
    return count == 0


async def bootstrap_first_owner(
    db: AsyncSession,
    *,
    email: str,
    display_name: str,
    password: str,
    workspace_name: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[User, Workspace, str, Session]:
    if not await needs_first_run_setup(db):
        raise AppError(409, "Already Initialized", "Initial owner setup has already been completed.", code="already_initialized")
    if len(password) < 10:
        raise AppError(400, "Weak Password", "Password must be at least 10 characters long.", code="weak_password")

    user = User(
        id=uuid.uuid4(),
        email=email.strip().lower(),
        display_name=display_name.strip(),
        password_hash=hash_password(password),
        is_active=True,
        is_system_owner=True,
    )
    db.add(user)

    settings = get_settings()
    ws = Workspace(
        id=uuid.uuid4(),
        slug=slugify_workspace(workspace_name),
        name=workspace_name.strip(),
        description="Default workspace created during first-run setup.",
        active_embedding_model=settings.default_embedding_model,
    )
    db.add(ws)
    await db.flush()

    db.add(Membership(workspace_id=ws.id, user_id=user.id, role="owner"))
    raw_token, sess = await create_session(db, user=user, ip_address=ip_address, user_agent=user_agent)

    await record_audit_event(
        db,
        action="auth.first_run_setup",
        resource_type="user",
        resource_id=str(user.id),
        workspace_id=ws.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        details={"email": user.email, "workspace_slug": ws.slug},
    )
    await db.commit()
    return user, ws, raw_token, sess


async def create_session(
    db: AsyncSession,
    *,
    user: User,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[str, Session]:
    settings = get_settings()
    raw_token = generate_opaque_token(32)
    csrf_token = generate_opaque_token(24)
    now = datetime.now(UTC)
    sess = Session(
        id=uuid.uuid4(),
        user_id=user.id,
        token_hash=hash_token(raw_token, settings.session_secret),
        csrf_token=csrf_token,
        expires_at=now + timedelta(hours=settings.session_ttl_hours),
        ip_address=ip_address,
        user_agent=(user_agent or "")[:512] or None,
    )
    db.add(sess)
    await db.flush()
    return raw_token, sess


async def authenticate_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[User, str, Session]:
    settings = get_settings()
    now = datetime.now(UTC)
    user = (await db.execute(select(User).where(User.email == email.strip().lower()))).scalar_one_or_none()

    if user is None or not user.is_active:
        raise AppError(401, "Invalid Credentials", "Email or password is incorrect.", code="invalid_credentials")

    if user.locked_until and user.locked_until > now:
        raise AppError(
            429,
            "Account Temporarily Locked",
            "Too many failed login attempts. Try again later.",
            code="login_throttled",
        )

    if not verify_password(password, user.password_hash):
        user.failed_login_attempts += 1
        if user.failed_login_attempts >= settings.login_rate_limit_attempts:
            user.locked_until = now + timedelta(seconds=settings.login_rate_limit_window_seconds)
        await record_audit_event(
            db,
            action="auth.login_failed",
            resource_type="user",
            resource_id=str(user.id),
            actor_user_id=user.id,
            ip_address=ip_address,
            details={"attempts": user.failed_login_attempts},
        )
        await db.commit()
        raise AppError(401, "Invalid Credentials", "Email or password is incorrect.", code="invalid_credentials")

    user.failed_login_attempts = 0
    user.locked_until = None
    raw_token, sess = await create_session(db, user=user, ip_address=ip_address, user_agent=user_agent)
    await record_audit_event(
        db,
        action="auth.login",
        resource_type="session",
        resource_id=str(sess.id),
        actor_user_id=user.id,
        ip_address=ip_address,
    )
    await db.commit()
    return user, raw_token, sess


async def revoke_session(db: AsyncSession, sess: Session, ip_address: str | None = None) -> None:
    sess.revoked_at = datetime.now(UTC)
    await record_audit_event(
        db,
        action="auth.logout",
        resource_type="session",
        resource_id=str(sess.id),
        actor_user_id=sess.user_id,
        ip_address=ip_address,
    )
    await db.commit()


async def get_current_auth(
    request: Request,
    db: AsyncSession = Depends(get_db_session),
) -> AuthContext:
    settings = get_settings()
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        raise AppError(401, "Authentication Required", "Please sign in to continue.", code="unauthenticated")

    token_digest = hash_token(raw_token, settings.session_secret)
    now = datetime.now(UTC)
    stmt = (
        select(Session, User)
        .join(User, Session.user_id == User.id)
        .where(
            Session.token_hash == token_digest,
            Session.revoked_at.is_(None),
            Session.expires_at > now,
            User.is_active.is_(True),
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise AppError(401, "Session Expired", "Your session is invalid or has expired.", code="session_invalid")

    sess, user = row

    # Enforce CSRF token check on state-changing HTTP methods
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        header_csrf = request.headers.get("X-CSRF-Token") or ""
        if not header_csrf or not hmac.compare_digest(header_csrf, sess.csrf_token):
            raise AppError(403, "CSRF Validation Failed", "Missing or invalid X-CSRF-Token header.", code="csrf_failed")

    return AuthContext(user=user, session=sess)


async def get_workspace_membership(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    min_role: str = "viewer",
) -> Membership:
    stmt = select(Membership).where(
        Membership.workspace_id == workspace_id,
        Membership.user_id == user_id,
    )
    membership = (await db.execute(stmt)).scalar_one_or_none()
    if membership is None:
        raise AppError(403, "Workspace Access Denied", "You do not have access to this workspace.", code="workspace_forbidden")
    if ROLE_RANK.get(membership.role, 0) < ROLE_RANK.get(min_role, 99):
        raise AppError(
            403,
            "Insufficient Role",
            f"This action requires the '{min_role}' role or higher.",
            code="insufficient_role",
        )
    return membership


async def get_permitted_document_ids(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    user_role: str,
) -> list[uuid.UUID]:
    """Resolve the exact set of non-deleted documents in `workspace_id` readable by this user.

    Documents with no explicit ACL rows are readable by all workspace members.
    Documents with one or more ACL rows are readable only by owners/admins or matching role/user entries.
    """
    all_docs = list(
        (
            await db.execute(
                select(Document.id).where(
                    Document.workspace_id == workspace_id,
                    Document.is_deleted.is_(False),
                )
            )
        ).scalars().all()
    )
    if not all_docs or user_role in {"owner", "admin"}:
        return all_docs

    acl_rows = list(
        (
            await db.execute(
                select(DocumentACL).where(
                    DocumentACL.workspace_id == workspace_id,
                    DocumentACL.document_id.in_(all_docs),
                )
            )
        ).scalars().all()
    )
    if not acl_rows:
        return all_docs

    docs_with_acl: dict[uuid.UUID, list[DocumentACL]] = {}
    for row in acl_rows:
        docs_with_acl.setdefault(row.document_id, []).append(row)

    permitted: list[uuid.UUID] = []
    uid_str = str(user_id)
    for doc_id in all_docs:
        rules = docs_with_acl.get(doc_id)
        if not rules:
            permitted.append(doc_id)
            continue
        allowed = any(
            (r.principal_type == "user" and r.principal_value == uid_str)
            or (r.principal_type == "role" and ROLE_RANK.get(user_role, 0) >= ROLE_RANK.get(r.principal_value, 99))
            for r in rules
        )
        if allowed:
            permitted.append(doc_id)
    return permitted
