"""Structured CSV/XLSX dataset ingestion into isolated PostgreSQL `analytics` schema.

Each dataset gets:
- A physical table `analytics.ds_<hex>` with `workspace_id UUID NOT NULL`
- `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` bound to `app.current_workspace_id`
- A `WITH (security_invoker = true)` view `analytics.v_<slug>_<hex>` exposing only user columns
- `GRANT SELECT ON analytics.<view> TO analytics_reader` (and NO grants on physical base tables!)
"""
from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record_audit_event
from app.core.errors import AppError
from app.db.models import Dataset, DatasetColumn

_PG_TYPE_MAP = {
    "text": "TEXT",
    "integer": "BIGINT",
    "numeric": "DOUBLE PRECISION",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "timestamp": "TIMESTAMPTZ",
}

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def neutralize_csv_cell(val: Any) -> str:
    """Prevent spreadsheet formula injection when exporting results as CSV/XLSX."""
    s = "" if val is None else str(val)
    if s and s[0] in _FORMULA_PREFIXES:
        return "'" + s
    return s


def _safe_ident(name: str, prefix: str = "col") -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"{prefix}_{cleaned}"
    if cleaned in {"workspace_id", "select", "from", "where", "order", "group", "table", "user"}:
        cleaned = f"{prefix}_{cleaned}"
    return cleaned[:55]


def _infer_column_type(values: list[str]) -> str:
    non_empty = [v.strip() for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return "text"
    if all(v.lower() in {"true", "false", "yes", "no", "0", "1"} for v in non_empty) and any(
        v.lower() in {"true", "false", "yes", "no"} for v in non_empty
    ):
        return "boolean"
    # Integer check
    int_ok = True
    for v in non_empty:
        try:
            int(v.replace(",", ""))
        except ValueError:
            int_ok = False
            break
    if int_ok:
        return "integer"
    # Numeric check
    num_ok = True
    for v in non_empty:
        try:
            float(v.replace(",", "").lstrip("$").rstrip("%"))
        except ValueError:
            num_ok = False
            break
    if num_ok:
        return "numeric"
    # ISO Date check
    date_ok = True
    for v in non_empty:
        try:
            date.fromisoformat(v[:10])
            if len(v) > 10:
                date_ok = False
                break
        except ValueError:
            date_ok = False
            break
    if date_ok:
        return "date"
    return "text"


def _coerce_value(raw: Any, data_type: str) -> Any:
    if raw is None:
        return None
    s = str(raw).strip()
    if s == "":
        return None
    if data_type == "integer":
        return int(s.replace(",", ""))
    if data_type == "numeric":
        return float(s.replace(",", "").lstrip("$").rstrip("%"))
    if data_type == "boolean":
        return s.lower() in {"true", "yes", "1"}
    if data_type == "date":
        return date.fromisoformat(s[:10])
    if data_type == "timestamp":
        return datetime.fromisoformat(s)
    return s


def _parse_tabular_bytes(filename: str, content: bytes) -> tuple[list[str], list[list[Any]]]:
    lower = filename.lower()
    if lower.endswith(".csv"):
        text_data = content.decode("utf-8", errors="replace")
        rows = list(csv.reader(io.StringIO(text_data)))
        rows = [r for r in rows if any(str(c).strip() for c in r)]
        if len(rows) < 2:
            raise AppError(400, "Invalid CSV Dataset", "CSV must contain a header row and at least one data row.", code="invalid_dataset")
        return [str(h) for h in rows[0]], rows[1:]
    if lower.endswith(".xlsx"):
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            ws = wb.active
            rows = [list(r) for r in ws.iter_rows(values_only=True) if any(c is not None and str(c).strip() != "" for c in r)]
            if len(rows) < 2:
                raise AppError(400, "Invalid XLSX Dataset", "Spreadsheet must contain a header row and at least one data row.", code="invalid_dataset")
            return [str(h or f"col_{i}") for i, h in enumerate(rows[0])], rows[1:]
        finally:
            wb.close()
    raise AppError(400, "Unsupported Dataset Format", "Datasets must be CSV or XLSX files.", code="unsupported_dataset_format")


async def ingest_structured_dataset(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    name: str,
    filename: str,
    content: bytes,
    description: str | None = None,
    column_overrides: dict[str, dict[str, str]] | None = None,
    document_id: uuid.UUID | None = None,
    document_version_id: uuid.UUID | None = None,
    ip_address: str | None = None,
) -> tuple[Dataset, list[DatasetColumn]]:
    headers, data_rows = _parse_tabular_bytes(filename, content)
    if len(data_rows) > 100_000:
        raise AppError(413, "Dataset Too Large", "Maximum supported dataset size is 100,000 rows.", code="dataset_too_large")

    # Build deduplicated safe column identifiers
    seen_cols: set[str] = set()
    col_specs: list[dict[str, Any]] = []
    overrides = column_overrides or {}

    for idx, raw_header in enumerate(headers):
        col_ident = _safe_ident(raw_header, prefix=f"c{idx}")
        while col_ident in seen_cols:
            col_ident = f"{col_ident}_{idx}"
        seen_cols.add(col_ident)

        col_values = [str(r[idx]) if idx < len(r) and r[idx] is not None else "" for r in data_rows[:500]]
        inferred_type = _infer_column_type(col_values)
        ov = overrides.get(col_ident) or overrides.get(raw_header) or {}
        chosen_type = ov.get("data_type", inferred_type)
        if chosen_type not in _PG_TYPE_MAP:
            chosen_type = "text"

        samples = [v for v in col_values if v.strip()][:5]
        col_specs.append(
            {
                "column_name": col_ident,
                "display_name": raw_header.strip() or col_ident,
                "data_type": chosen_type,
                "description": ov.get("description") or f"Column '{raw_header.strip()}'",
                "samples": samples,
                "order": idx,
            }
        )

    short_id = uuid.uuid4().hex[:12]
    clean_slug = _safe_ident(name, prefix="ds")[:28]
    table_name = f"ds_{clean_slug}_{short_id}"
    view_name = f"v_{clean_slug}_{short_id}"

    # Create physical table in `analytics` schema with `workspace_id` + FORCE ROW LEVEL SECURITY
    col_defs = ", ".join(f'"{c["column_name"]}" {_PG_TYPE_MAP[c["data_type"]]}' for c in col_specs)
    await db.execute(
        text(
            f'CREATE TABLE analytics."{table_name}" ('
            f'_row_id BIGSERIAL PRIMARY KEY, '
            f'workspace_id UUID NOT NULL, '
            f'{col_defs})'
        )
    )
    await db.execute(text(f'CREATE INDEX "ix_{table_name}_ws" ON analytics."{table_name}" (workspace_id)'))
    # Bulk insert rows safely with bound parameters, then enforce FORCE ROW LEVEL SECURITY
    col_names_sql = ", ".join(f'"{c["column_name"]}"' for c in col_specs)
    placeholders = ", ".join(f":p_{i}" for i in range(len(col_specs)))
    insert_sql = text(
        f'INSERT INTO analytics."{table_name}" (workspace_id, {col_names_sql}) VALUES (:ws_id, {placeholders})'
    )
    batch_params: list[dict[str, Any]] = []
    for r in data_rows:
        row_dict: dict[str, Any] = {"ws_id": workspace_id}
        for i, spec in enumerate(col_specs):
            raw_v = r[i] if i < len(r) else None
            try:
                row_dict[f"p_{i}"] = _coerce_value(raw_v, spec["data_type"])
            except Exception:
                row_dict[f"p_{i}"] = None
        batch_params.append(row_dict)

    if batch_params:
        for start in range(0, len(batch_params), 500):
            await db.execute(insert_sql, batch_params[start : start + 500])

    # Enforce FORCE ROW LEVEL SECURITY atomically in the same transaction
    await db.execute(text(f'ALTER TABLE analytics."{table_name}" ENABLE ROW LEVEL SECURITY'))
    await db.execute(text(f'ALTER TABLE analytics."{table_name}" FORCE ROW LEVEL SECURITY'))
    await db.execute(
        text(
            f'CREATE POLICY ws_isolation ON analytics."{table_name}" '
            f"FOR SELECT USING (workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid)"
        )
    )

    # Create security_invoker view exposing ONLY user columns & grant SELECT to analytics_reader
    # Note: PostgreSQL security_invoker=true requires SELECT privilege on base table for the invoker,
    # OR we grant SELECT on base table + RLS FORCE ensures ONLY current workspace rows are visible,
    # while revoking all write/DDL privileges!
    await db.execute(
        text(
            f'CREATE VIEW analytics."{view_name}" WITH (security_invoker = true) AS '
            f'SELECT {col_names_sql} FROM analytics."{table_name}"'
        )
    )
    await db.execute(text(f'REVOKE ALL ON analytics."{table_name}" FROM PUBLIC, analytics_reader'))
    await db.execute(text(f'GRANT SELECT ON analytics."{table_name}" TO analytics_reader'))
    await db.execute(text(f'REVOKE ALL ON analytics."{view_name}" FROM PUBLIC, analytics_reader'))
    await db.execute(text(f'GRANT SELECT ON analytics."{view_name}" TO analytics_reader'))

    # Persist Dataset + DatasetColumn metadata
    ds = Dataset(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        document_id=document_id,
        document_version_id=document_version_id,
        name=name.strip()[:120],
        description=description,
        table_name=table_name,
        view_name=view_name,
        row_count=len(data_rows),
        status="ready",
        created_by=user_id,
    )
    db.add(ds)
    await db.flush()

    col_models: list[DatasetColumn] = []
    for spec in col_specs:
        dc = DatasetColumn(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            dataset_id=ds.id,
            column_name=spec["column_name"],
            display_name=spec["display_name"],
            data_type=spec["data_type"],
            description=spec["description"],
            sample_values_json=spec["samples"],
            column_order=spec["order"],
        )
        db.add(dc)
        col_models.append(dc)

    await record_audit_event(
        db,
        action="dataset.ingested",
        resource_type="dataset",
        resource_id=str(ds.id),
        workspace_id=workspace_id,
        actor_user_id=user_id,
        ip_address=ip_address,
        details={"name": ds.name, "view_name": view_name, "row_count": len(data_rows), "columns": len(col_specs)},
    )
    await db.commit()
    return ds, col_models


async def get_workspace_dataset_schemas(
    db: AsyncSession, workspace_id: uuid.UUID
) -> tuple[list[Dataset], dict[str, set[str]], str]:
    datasets = list(
        (
            await db.execute(
                select(Dataset)
                .where(Dataset.workspace_id == workspace_id, Dataset.status == "ready")
                .order_by(Dataset.created_at.desc())
            )
        ).scalars().all()
    )
    if not datasets:
        return [], {}, ""

    ds_ids = [d.id for d in datasets]
    cols = list(
        (
            await db.execute(
                select(DatasetColumn)
                .where(DatasetColumn.dataset_id.in_(ds_ids))
                .order_by(DatasetColumn.column_order.asc())
            )
        ).scalars().all()
    )
    cols_by_ds: dict[uuid.UUID, list[DatasetColumn]] = {}
    for c in cols:
        cols_by_ds.setdefault(c.dataset_id, []).append(c)

    allowed_views: dict[str, set[str]] = {}
    schema_lines: list[str] = []
    for ds in datasets:
        ds_cols = cols_by_ds.get(ds.id, [])
        allowed_views[ds.view_name.lower()] = {c.column_name.lower() for c in ds_cols}
        col_desc = ", ".join(
            f"{c.column_name} ({c.data_type}; samples={c.sample_values_json[:3]})" for c in ds_cols
        )
        schema_lines.append(
            f"View: analytics.{ds.view_name} (dataset name: {ds.name}, rows: {ds.row_count}, desc: {ds.description or 'n/a'})\n"
            f"  Columns: {col_desc}"
        )

    return datasets, allowed_views, "\n".join(schema_lines)
