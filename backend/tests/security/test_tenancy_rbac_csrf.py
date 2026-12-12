"""Security tests: First-run setup, Argon2id, CSRF, RBAC escalation, cross-workspace isolation,
upload attacks, cloud-model rejection, formula neutralization, and append-only audit hash chain.
"""
from __future__ import annotations

import io
import uuid
import zipfile

import pytest
from sqlalchemy import text

from app.analytics.datasets import neutralize_csv_cell
from app.audit.service import verify_audit_chain
from app.core.config import is_cloud_model_tag
from app.ingestion.safety import validate_upload


def test_cloud_model_tag_rejection() -> None:
    assert is_cloud_model_tag("qwen3.5:cloud")
    assert is_cloud_model_tag("deepseek-v3-cloud")
    assert is_cloud_model_tag("cloud/llama4")
    assert not is_cloud_model_tag("qwen3.5:4b")
    assert not is_cloud_model_tag("gemma4:e2b")
    assert not is_cloud_model_tag("hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0")


def test_csv_formula_injection_neutralization() -> None:
    assert neutralize_csv_cell("=CMD|' /C calc'!A0").startswith("'=CMD")
    assert neutralize_csv_cell("+1+1").startswith("'+1+1")
    assert neutralize_csv_cell("-2+3").startswith("'-2+3")
    assert neutralize_csv_cell("@SUM(A1:A10)").startswith("'@SUM")
    assert neutralize_csv_cell("normal value") == "normal value"


def test_upload_security_rejects_spoofed_magic_zip_slip_and_macros() -> None:
    # 1. Spoofed PDF magic bytes
    with pytest.raises(Exception) as exc1:
        validate_upload("evil.pdf", b"NOT A REAL PDF FILE")
    assert getattr(exc1.value, "code", "") == "invalid_magic_bytes"

    # 2. Zip-slip path traversal inside DOCX
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../etc/cron.d/pwn", "evil")
        zf.writestr("word/document.xml", "<w:document/>")
    with pytest.raises(Exception) as exc2:
        validate_upload("traversal.docx", buf.getvalue())
    assert getattr(exc2.value, "code", "") == "zip_slip_blocked"

    # 3. Macro-enabled Office file disguised as DOCX
    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("word/vbaProject.bin", b"FAKE MACRO")
    with pytest.raises(Exception) as exc3:
        validate_upload("macro.docx", buf2.getvalue())
    assert getattr(exc3.value, "code", "") == "macros_forbidden"

    # 4. Unsupported executable extension
    with pytest.raises(Exception) as exc4:
        validate_upload("script.sh", b"#!/bin/sh\necho hi")
    assert getattr(exc4.value, "code", "") == "unsupported_file_type"


@pytest.mark.asyncio
async def test_auth_csrf_rbac_cross_workspace_and_audit_chain(api_client, db_session) -> None:
    # Clean slate check: if users exist from earlier runs, create fresh isolated users via owner login or setup
    status_r = await api_client.get("/api/v1/auth/status")
    assert status_r.status_code == 200
    owner_email = f"owner-{uuid.uuid4().hex[:6]}@evidenceos.com"
    owner_pw = "StrongOwnerPass!2026"

    if status_r.json()["needs_setup"]:
        setup_r = await api_client.post(
            "/api/v1/auth/setup",
            json={
                "email": owner_email,
                "display_name": "System Owner",
                "password": owner_pw,
                "workspace_name": "Alpha Corp",
            },
        )
        assert setup_r.status_code == 201
        csrf = setup_r.json()["csrf_token"]
        ws_a_id = setup_r.json()["workspace"]["id"]

        # Second setup attempt MUST be rejected
        dup_setup = await api_client.post(
            "/api/v1/auth/setup",
            json={"email": "hacker@evil.com", "display_name": "H", "password": "StrongPassword!123", "workspace_name": "X"},
        )
        assert dup_setup.status_code == 409
    else:
        # Bootstrap directly in DB for repeated test runs
        from app.auth.passwords import hash_password
        from app.db.models import Membership, User, Workspace

        u = User(id=uuid.uuid4(), email=owner_email, display_name="Owner", password_hash=hash_password(owner_pw), is_system_owner=True)
        ws = Workspace(id=uuid.uuid4(), slug=f"alpha-{uuid.uuid4().hex[:6]}", name="Alpha Corp")
        db_session.add_all([u, ws])
        await db_session.flush()
        db_session.add(Membership(workspace_id=ws.id, user_id=u.id, role="owner"))
        await db_session.commit()
        login_r = await api_client.post("/api/v1/auth/login", json={"email": owner_email, "password": owner_pw})
        assert login_r.status_code == 200
        csrf = login_r.json()["csrf_token"]
        ws_a_id = str(ws.id)

    # 1. CSRF check: POST without X-CSRF-Token MUST fail 403
    no_csrf = await api_client.post("/api/v1/workspaces", json={"name": "No CSRF WS"})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "csrf_failed"

    # 2. Cloud model rejection in settings API
    cloud_r = await api_client.put(
        "/api/v1/settings",
        headers={"X-CSRF-Token": csrf},
        json={"workspace_id": ws_a_id, "chat_model": "qwen3.5:cloud"},
    )
    assert cloud_r.status_code == 400
    assert cloud_r.json()["code"] == "cloud_model_forbidden"

    # 3. Create Workspace B and a Viewer user in Workspace A ONLY
    ws_b_r = await api_client.post(
        "/api/v1/workspaces", headers={"X-CSRF-Token": csrf}, json={"name": "Beta Corp"}
    )
    assert ws_b_r.status_code == 201
    ws_b_id = ws_b_r.json()["id"]

    viewer_email = f"viewer-{uuid.uuid4().hex[:6]}@evidenceos.com"
    viewer_pw = "StrongViewerPass!2026"
    add_m = await api_client.post(
        f"/api/v1/workspaces/{ws_a_id}/members",
        headers={"X-CSRF-Token": csrf},
        json={"email": viewer_email, "display_name": "Alice Viewer", "password": viewer_pw, "role": "viewer"},
    )
    assert add_m.status_code == 201

    # Upload a confidential doc in Workspace B (owner)
    up_b = await api_client.post(
        f"/api/v1/workspaces/{ws_b_id}/documents",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("secret_b.md", b"# Secret Beta Policy\nBeta salary cap is $500,000.", "text/markdown")},
        data={"title": "Secret Beta Policy"},
    )
    assert up_b.status_code == 201
    doc_b_id = up_b.json()["document_id"]

    # Switch session to Viewer (member of Workspace A ONLY)
    v_login = await api_client.post("/api/v1/auth/login", json={"email": viewer_email, "password": viewer_pw})
    assert v_login.status_code == 200
    v_csrf = v_login.json()["csrf_token"]

    # Cross-workspace isolation: Viewer CANNOT access Workspace B docs, conversations, conflicts, or datasets!
    assert (await api_client.get(f"/api/v1/workspaces/{ws_b_id}/documents")).status_code == 403
    assert (await api_client.get(f"/api/v1/workspaces/{ws_b_id}/conversations")).status_code == 403
    assert (await api_client.get(f"/api/v1/workspaces/{ws_b_id}/conflicts")).status_code == 403
    assert (await api_client.get(f"/api/v1/workspaces/{ws_b_id}/datasets")).status_code == 403
    assert (
        await api_client.delete(f"/api/v1/workspaces/{ws_b_id}/documents/{doc_b_id}", headers={"X-CSRF-Token": v_csrf})
    ).status_code == 403

    # RBAC role escalation: Viewer CANNOT upload docs or view admin diagnostics in Workspace A!
    v_upload = await api_client.post(
        f"/api/v1/workspaces/{ws_a_id}/documents",
        headers={"X-CSRF-Token": v_csrf},
        files={"file": ("nope.txt", b"Should be blocked", "text/plain")},
    )
    assert v_upload.status_code == 403
    assert (await api_client.get(f"/api/v1/settings/diagnostics?workspace_id={ws_a_id}")).status_code == 403

    # Audit chain verification & database-level immutability trigger
    ok_chain, count = await verify_audit_chain(db_session)
    assert ok_chain and count > 0, "Audit hash chain failed integrity verification!"

    mutated = False
    try:
        await db_session.execute(text("DELETE FROM audit_events WHERE seq = (SELECT max(seq) FROM audit_events)"))
        await db_session.commit()
    except Exception:
        await db_session.rollback()
        mutated = True
    assert mutated, "Database trigger failed to block DELETE on append-only audit_events!"
