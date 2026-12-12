"""Real PostgreSQL 17 + real local Ollama end-to-end AI test:
- Upload policy documents (including a seeded conflict!) + structured CSV dataset
- Run real worker ingestion (parsing, chunking, Ollama embedding, BM25 + HNSW indexing, conflict scan)
- Run grounded SSE Q&A with inline citations & independent verifier (`gemma4:e2b` verifying `qwen3.5:4b`)
- Verify citation click-through matches exact document text & offsets
- Verify abstention on an unanswerable question
- Verify conflict detection finds the seeded conflict
- Verify NL-to-SQL executes validated query against the CSV dataset
"""
from __future__ import annotations

import json
import uuid

import pytest

from app.auth.passwords import hash_password
from app.db.models import Membership, User, Workspace
from app.jobs.worker import run_worker_once


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event: "):
            cur_event = line[7:].strip()
        elif line.startswith("data: "):
            try:
                events.append((cur_event, json.loads(line[6:])))
            except json.JSONDecodeError:
                pass
    return events


@pytest.mark.asyncio
async def test_live_e2e_rag_citations_abstention_conflicts_and_sql(api_client, db_session) -> None:
    email = f"e2e-{uuid.uuid4().hex[:6]}@evidenceos.com"
    pw = "StrongE2EPass!2026"
    u = User(id=uuid.uuid4(), email=email, display_name="E2E Owner", password_hash=hash_password(pw), is_system_owner=True)
    ws = Workspace(id=uuid.uuid4(), slug=f"e2e-{uuid.uuid4().hex[:6]}", name="E2E Enterprise")
    db_session.add_all([u, ws])
    await db_session.flush()
    db_session.add(Membership(workspace_id=ws.id, user_id=u.id, role="owner"))
    await db_session.commit()

    login_r = await api_client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert login_r.status_code == 200
    csrf = login_r.json()["csrf_token"]
    ws_id = str(ws.id)

    # 1. Upload two policies with a deliberate seeded numeric conflict (home office stipend $750 vs $1,200)
    doc1_bytes = (
        "# Remote Work Policy 2025\n\n"
        "## Home Office Stipend\n"
        "All full-time remote employees must receive an annual home office equipment stipend of $750 USD.\n\n"
        "## Security Breach Reporting\n"
        "Employees must report suspected security incidents to the Security Operations Center within 24 hours.\n"
    ).encode("utf-8")

    doc2_bytes = (
        "# Global Employee Handbook Addendum\n\n"
        "## Home Office Stipend\n"
        "All full-time remote employees must receive an annual home office equipment stipend of $1200 USD.\n"
    ).encode("utf-8")

    r1 = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("remote_work_2025.md", doc1_bytes, "text/markdown")},
        data={"title": "Remote Work Policy 2025", "effective_date": "2025-01-01"},
    )
    assert r1.status_code == 201
    r2 = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/documents",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("handbook_addendum.md", doc2_bytes, "text/markdown")},
        data={"title": "Global Employee Handbook Addendum", "effective_date": "2026-01-01"},
    )
    assert r2.status_code == 201

    # 2. Drain background worker jobs (2 document ingestions + 2 incremental conflict scans)
    for _ in range(8):
        worked = await run_worker_once("test-worker")
        if not worked:
            break

    # Verify both documents reached `ready`
    docs_list = (await api_client.get(f"/api/v1/workspaces/{ws_id}/documents")).json()["items"]
    assert len(docs_list) == 2
    assert all(d["status"] == "ready" for d in docs_list)

    # Verify suggestions derive from real uploaded documents
    sugg = (await api_client.get(f"/api/v1/workspaces/{ws_id}/documents/suggestions")).json()
    assert sugg["has_documents"] is True and len(sugg["suggestions"]) >= 1

    # 3. Ask an answerable question via SSE
    conv_id = (
        await api_client.post(f"/api/v1/workspaces/{ws_id}/conversations", headers={"X-CSRF-Token": csrf}, json={"title": "Policy Q&A"})
    ).json()["id"]

    sse_r = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/messages",
        headers={"X-CSRF-Token": csrf},
        json={"content": "How many hours do employees have to report suspected security incidents?"},
    )
    assert sse_r.status_code == 200
    events = _parse_sse(sse_r.text)
    ev_names = [e[0] for e in events]
    assert "run.started" in ev_names
    assert "route" in ev_names
    assert "evidence" in ev_names
    assert "final" in ev_names

    final_ev = [e[1] for e in events if e[0] == "final"][-1]
    assert final_ev["status"] == "final"
    assert "24" in final_ev["content"]
    assert final_ev["reranked"] is True
    assert len(final_ev["citations"]) >= 1

    # 4. Click-through citation resolves to exact passage & offsets
    cit_id = final_ev["citations"][0]["id"]
    cit_detail = (await api_client.get(f"/api/v1/workspaces/{ws_id}/citations/{cit_id}")).json()
    assert "24 hours" in cit_detail["highlight"]
    assert cit_detail["document_title"] == "Remote Work Policy 2025"

    # 5. Retrieval trace has real BM25, vector, RRF, rerank scores & constellation nodes
    msg_id = final_ev["message_id"]
    trace_data = (await api_client.get(f"/api/v1/workspaces/{ws_id}/messages/{msg_id}/trace")).json()
    assert trace_data["trace"]["reranked"] is True
    assert trace_data["trace"]["rerank_method"] == "cross_encoder_logprobs"
    assert len(trace_data["candidates"]) >= 1
    assert len(trace_data["constellation"]["nodes"]) >= 2

    # 6. Ask an unanswerable question -> MUST abstain cleanly
    abs_r = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/messages",
        headers={"X-CSRF-Token": csrf},
        json={"content": "What is the official Martian embassy fax number for planetary visas?"},
    )
    assert abs_r.status_code == 200
    abs_events = _parse_sse(abs_r.text)
    abs_final = [e[1] for e in abs_events if e[0] == "final"][-1]
    assert abs_final["status"] == "abstained"

    # 7. Seeded conflict check ($750 vs $1200 stipend)
    conflicts = (await api_client.get(f"/api/v1/workspaces/{ws_id}/conflicts")).json()["items"]
    assert len(conflicts) >= 1, "Expected conflict detection to find the seeded $750 vs $1200 stipend conflict!"

    # 8. Upload CSV dataset & run live NL-to-SQL
    csv_bytes = b"department,spend_usd,quarter\nEngineering,45000,Q1\nLegal,18000,Q1\nEngineering,52000,Q2\n"
    ds_r = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/datasets",
        headers={"X-CSRF-Token": csrf},
        files={"file": ("quarterly_spend.csv", csv_bytes, "text/csv")},
        data={"name": "quarterly_spend", "description": "Department spend by quarter"},
    )
    assert ds_r.status_code == 201

    sql_r = await api_client.post(
        f"/api/v1/workspaces/{ws_id}/sql-executions",
        headers={"X-CSRF-Token": csrf},
        json={"question": "What is the total spend_usd for Engineering?"},
    )
    assert sql_r.status_code == 200
    sql_data = sql_r.json()
    assert sql_data["decision"] == "allowed"
    assert sql_data["validated_sql"] is not None
    assert "97000" in json.dumps(sql_data["rows"]) or "97,000" in sql_data["explanation"]
