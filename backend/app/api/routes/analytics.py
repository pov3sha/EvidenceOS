"""Structured datasets and secure NL-to-SQL execution endpoints."""
from __future__ import annotations

import csv
import io
import uuid

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.datasets import ingest_structured_dataset, neutralize_csv_cell
from app.analytics.executor import answer_data_question
from app.auth.service import AuthContext, get_current_auth, get_workspace_membership
from app.core.errors import AppError
from app.db.models import Dataset, DatasetColumn, SqlExecution
from app.db.session import get_db_session

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["analytics"])


class ColumnPatchItem(BaseModel):
    column_name: str
    description: str | None = Field(default=None, max_length=500)


class PatchColumnsRequest(BaseModel):
    columns: list[ColumnPatchItem]


class RunSqlQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


@router.post("/datasets", status_code=201)
async def upload_dataset(
    workspace_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(...),
    description: str | None = Form(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="editor")
    raw = await file.read()
    ds, cols = await ingest_structured_dataset(
        db,
        workspace_id=workspace_id,
        user_id=auth.user.id,
        name=name,
        filename=file.filename or "dataset.csv",
        content=raw,
        description=description,
        ip_address=request.client.host if request.client else None,
    )
    return {
        "id": str(ds.id),
        "name": ds.name,
        "description": ds.description,
        "view_name": ds.view_name,
        "row_count": ds.row_count,
        "columns": [
            {
                "column_name": c.column_name,
                "display_name": c.display_name,
                "data_type": c.data_type,
                "description": c.description,
                "samples": c.sample_values_json,
            }
            for c in cols
        ],
    }


@router.get("/datasets")
async def list_datasets(
    workspace_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    datasets = list(
        (
            await db.execute(
                select(Dataset).where(Dataset.workspace_id == workspace_id).order_by(Dataset.created_at.desc())
            )
        ).scalars().all()
    )
    ds_ids = [d.id for d in datasets]
    cols = list(
        (
            await db.execute(
                select(DatasetColumn).where(DatasetColumn.dataset_id.in_(ds_ids)).order_by(DatasetColumn.column_order.asc())
            )
        ).scalars().all()
    ) if ds_ids else []
    cols_by_ds: dict[uuid.UUID, list[DatasetColumn]] = {}
    for c in cols:
        cols_by_ds.setdefault(c.dataset_id, []).append(c)

    return {
        "items": [
            {
                "id": str(d.id),
                "name": d.name,
                "description": d.description,
                "view_name": d.view_name,
                "row_count": d.row_count,
                "status": d.status,
                "columns": [
                    {
                        "column_name": c.column_name,
                        "display_name": c.display_name,
                        "data_type": c.data_type,
                        "description": c.description,
                        "samples": c.sample_values_json,
                    }
                    for c in cols_by_ds.get(d.id, [])
                ],
                "created_at": d.created_at.isoformat(),
            }
            for d in datasets
        ]
    }


@router.patch("/datasets/{dataset_id}/columns")
async def update_dataset_columns(
    workspace_id: uuid.UUID,
    dataset_id: uuid.UUID,
    body: PatchColumnsRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="editor")
    cols = list(
        (
            await db.execute(
                select(DatasetColumn).where(
                    DatasetColumn.dataset_id == dataset_id, DatasetColumn.workspace_id == workspace_id
                )
            )
        ).scalars().all()
    )
    by_name = {c.column_name: c for c in cols}
    for patch in body.columns:
        col = by_name.get(patch.column_name)
        if col and patch.description is not None:
            col.description = patch.description
    await db.commit()
    return {"ok": True}


@router.get("/sql-executions")
async def list_sql_executions(
    workspace_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    rows = list(
        (
            await db.execute(
                select(SqlExecution)
                .where(SqlExecution.workspace_id == workspace_id)
                .order_by(SqlExecution.created_at.desc())
                .limit(50)
            )
        ).scalars().all()
    )
    return {
        "items": [
            {
                "id": str(r.id),
                "question": r.question,
                "generated_sql": r.generated_sql,
                "validated_sql": r.validated_sql,
                "decision": r.decision,
                "rule_triggered": r.rule_triggered,
                "explain_cost": r.explain_cost,
                "duration_ms": r.duration_ms,
                "row_count": r.row_count,
                "explanation": r.explanation,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


@router.post("/sql-executions")
async def run_sql_question(
    workspace_id: uuid.UUID,
    body: RunSqlQuestionRequest,
    request: Request,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    outcome = await answer_data_question(
        db,
        workspace_id=workspace_id,
        user_id=auth.user.id,
        question=body.question,
        ip_address=request.client.host if request.client else None,
    )
    return {
        "id": str(outcome.execution_id),
        "decision": outcome.decision,
        "generated_sql": outcome.generated_sql,
        "validated_sql": outcome.validated_sql,
        "rule_triggered": outcome.rule_triggered,
        "explain_cost": outcome.explain_cost,
        "duration_ms": outcome.duration_ms,
        "columns": outcome.columns,
        "rows": outcome.rows,
        "row_count": outcome.row_count,
        "explanation": outcome.explanation,
        "error_message": outcome.error_message,
    }


@router.get("/sql-executions/{execution_id}/export.csv")
async def export_sql_csv(
    workspace_id: uuid.UUID,
    execution_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth),
    db: AsyncSession = Depends(get_db_session),
) -> PlainTextResponse:
    """Export SQL result rows as formula-injection-neutralized CSV."""
    await get_workspace_membership(db, workspace_id=workspace_id, user_id=auth.user.id, min_role="viewer")
    rec = (
        await db.execute(
            select(SqlExecution).where(SqlExecution.id == execution_id, SqlExecution.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if rec is None:
        raise AppError(404, "Execution Not Found", "SQL execution not found.", code="sql_execution_not_found")
    preview = rec.result_preview_json or {}
    cols = preview.get("columns") or []
    rows = preview.get("rows") or []

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([neutralize_csv_cell(c) for c in cols])
    for r in rows:
        writer.writerow([neutralize_csv_cell(r.get(c)) for c in cols])
    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="query_{execution_id}.csv"'},
    )

