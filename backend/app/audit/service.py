"""Append-only SHA-256 hash-chained audit event logger."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import request_id_var
from app.db.models import AuditEvent

GENESIS_HASH = "0" * 64


def compute_event_hash(
    *,
    prev_hash: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    workspace_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None,
    details: dict[str, Any],
    created_iso: str,
) -> str:
    payload = json.dumps(
        {
            "prev_hash": prev_hash,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "workspace_id": str(workspace_id) if workspace_id else None,
            "actor_user_id": str(actor_user_id) if actor_user_id else None,
            "details": details,
            "created_at": created_iso,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def record_audit_event(
    db: AsyncSession,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    workspace_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    ip_address: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    last_stmt = select(AuditEvent.event_hash).order_by(AuditEvent.seq.desc()).limit(1)
    prev_hash = (await db.execute(last_stmt)).scalar_one_or_none() or GENESIS_HASH
    now = datetime.now(UTC)
    clean_details = details or {}
    event_hash = compute_event_hash(
        prev_hash=prev_hash,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        details=clean_details,
        created_iso=now.isoformat(),
    )
    ev = AuditEvent(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=ip_address,
        request_id=request_id_var.get(),
        details_json=clean_details,
        prev_hash=prev_hash,
        event_hash=event_hash,
        created_at=now,
    )
    db.add(ev)
    await db.flush()
    return ev


async def verify_audit_chain(db: AsyncSession, limit: int = 1000) -> tuple[bool, int]:
    stmt = select(AuditEvent).order_by(AuditEvent.seq.asc()).limit(limit)
    events = list((await db.execute(stmt)).scalars().all())
    expected_prev = GENESIS_HASH
    for idx, ev in enumerate(events):
        if ev.prev_hash != expected_prev:
            return False, idx
        recomputed = compute_event_hash(
            prev_hash=ev.prev_hash,
            action=ev.action,
            resource_type=ev.resource_type,
            resource_id=ev.resource_id,
            workspace_id=ev.workspace_id,
            actor_user_id=ev.actor_user_id,
            details=ev.details_json,
            created_iso=ev.created_at.astimezone(UTC).isoformat(),
        )
        if recomputed != ev.event_hash:
            return False, idx
        expected_prev = ev.event_hash
    return True, len(events)
