"""API contract, validation, versioning, ACL revocation, and conversation persistence tests."""
from __future__ import annotations

import uuid

import pytest

from app.auth.passwords import hash_password
from app.db.models import Membership, User, Workspace


@pytest.mark.asyncio
async def test_document_versioning_dedup_acl_and_conversations_api(api_client, db_session) -> None:
    email = f"contract-{uuid.uuid4().hex[:6]}@evidenceos.com"
    pw = "StrongContractPass!2026"
    u = User(id=uuid.uuid4(), email=email, display_name="Contract Tester", password_hash=hash_password(pw), is_system_owner=True)
    ws = Workspace(id=uuid.uuid4(), slug=f"ct-{uuid.uuid4().hex[:6]}", name="Contract WS")
    db_session.add_all([u, ws])
    await db_session.flush()
    db_session.add(Membership(workspace_id=ws.id, user_id=u.id, role="owner"))
    await db_session.commit()

    login_r = await api_client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert login_r.status_code == 200
    csrf = login_r.json()["csrf_token"]
    ws_id = str(ws.id)

    # Health endpoints
    assert (await api_client.get("/api/v1/health/live")).json() == {"status": "ok"}
    ready_r = await api_client.get("/api/v1/health/ready")
    assert ready_r.status_code == 200 and ready_r.json()["database"]["healthy"] is True

    # Problem details format on 404
    not_found = await api_client.get(f"/api/v1/workspaces/{ws_id}/conversations/{uuid.uuid4()}/messages")
    assert not_found.status_code == 404
    assert not_found.headers["content-type"].startswith("application/problem+json")
    assert not_found.json()["code"] == "conversation_not_found"

    # Upload v1, test SHA-256 dedup, then upload v2 for same document
    v1_bytes = b"# Expense Policy v1\nDaily meal cap is $75.\n"
    u1 = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("expense.md", v1_bytes, "text/markdown")},
        data={"title": "Expense Policy", "effective_date": "2024-01-01"},
    )
    assert u1.status_code == 201 and u1.json()["deduplicated"] is False
    doc_id = u1.json()["document_id"]

    u1_dup = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("expense_copy.md", v1_bytes, "text/markdown")},
        data={"title": "Expense Policy"},
    )
    assert u1_dup.status_code == 201 and u1_dup.json()["deduplicated"] is True

    v2_bytes = b"# Expense Policy v2\nDaily meal cap is $95.\n"
    u2 = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("expense_v2.md", v2_bytes, "text/markdown")},
        data={"document_id": doc_id, "effective_date": "2025-01-01"},
    )
    assert u2.status_code == 201 and u2.json()["version_number"] == 2

    # Restrict ACL to admin role only; add a viewer and confirm viewer cannot see restricted doc
    acl_r = await api_client.put(
        f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/acl",
        headers={"X-CSRF-Token": csrf},
        json={"entries": [{"principal_type": "role", "principal_value": "admin", "permission": "read"}]},
    )
    assert acl_r.status_code == 200

    viewer_email = f"aclviewer-{uuid.uuid4().hex[:6]}@evidenceos.com"
    viewer_pw = "StrongAclViewer!2026"
    await api_client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        headers={"X-CSRF-Token": csrf},
        json={"email": viewer_email, "display_name": "ACL Viewer", "password": viewer_pw, "role": "viewer"},
    )

    # Conversation CRUD + search
    c_r = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/conversations",
        headers={"X-CSRF-Token": csrf},
        json={"title": "Travel Policy Audit"},
    )
    assert c_r.status_code == 201
    conv_id = c_r.json()["id"]
    p_r = await api_client.patch(
        f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}",
        headers={"X-CSRF-Token": csrf},
        json={"title": "Renamed Travel Audit"},
    )
    assert p_r.status_code == 200 and p_r.json()["title"] == "Renamed Travel Audit"

    search_r = await api_client.get(f"/api/v1/workspaces/{ws_id}/conversations?q=Renamed")
    assert len(search_r.json()["items"]) == 1

    # Switch to viewer and verify ACL-restricted document is hidden from library & content endpoint
    v_login = await api_client.post("/api/v1/auth/login", json={"email": viewer_email, "password": viewer_pw})
    assert v_login.status_code == 200
    v_docs = (await api_client.get(f"/api/v1/workspaces/{ws_id}/documents")).json()["items"]
    assert all(d["id"] != doc_id for d in v_docs)
    assert (
        await api_client.get(f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/versions/{u2.json()['version_id']}/content")
    ).status_code == 403

