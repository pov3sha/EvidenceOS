"""Layer 2 & Layer 3 NL-to-SQL Execution Engine & Grounded Explanation Pipeline.

Executes ONLY AST-regenerated SQL via the dedicated least-privilege `analytics_reader` pool,
inside a read-only transaction with pinned search_path, server-set tenant RLS context,
strict timeouts/memory limits, EXPLAIN cost gating, row/byte caps, and immutable auditing.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.datasets import get_workspace_dataset_schemas
from app.analytics.validator import validate_and_regenerate_sql
from app.audit.service import record_audit_event
from app.core.config import get_settings
from app.core.interfaces import ChatMessage
from app.core.logging import get_logger
from app.db.models import SqlExecution
from app.db.session import get_analytics_engine
from app.inference.ollama_gateway import get_ollama_gateway

logger = get_logger(__name__)


@dataclass(slots=True)
class SqlExecutionOutcome:
    execution_id: uuid.UUID
    decision: str  # allowed | denied | error
    generated_sql: str
    validated_sql: str | None
    rule_triggered: str | None
    explain_cost: float | None
    duration_ms: float
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    explanation: str
    error_message: str | None = None


async def execute_validated_sql(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID | None,
    question: str,
    raw_sql: str,
    allowed_views: dict[str, set[str]],
    conversation_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
    dataset_id: uuid.UUID | None = None,
    ip_address: str | None = None,
) -> SqlExecutionOutcome:
    """Validate via Layer 1, then execute via Layer 2 (analytics_reader + RLS) and Layer 3 (EXPLAIN + caps)."""
    settings = get_settings()
    t0 = time.perf_counter()

    # Layer 1: AST Allowlist & Regeneration
    val = validate_and_regenerate_sql(raw_sql, allowed_views=allowed_views, max_rows=settings.analytics_max_rows)
    if not val.allowed or not val.validated_sql:
        dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        rec = SqlExecution(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            dataset_id=dataset_id,
            question=question,
            generated_sql=raw_sql,
            validated_sql=None,
            decision="denied",
            rule_triggered=val.rule_triggered,
            duration_ms=dur_ms,
            row_count=0,
            error_message=val.reason,
        )
        db.add(rec)
        await record_audit_event(
            db,
            action="sql.denied",
            resource_type="sql_execution",
            resource_id=str(rec.id),
            workspace_id=workspace_id,
            actor_user_id=user_id,
            ip_address=ip_address,
            details={"rule_triggered": val.rule_triggered, "reason": val.reason},
        )
        await db.commit()
        return SqlExecutionOutcome(
            execution_id=rec.id,
            decision="denied",
            generated_sql=raw_sql,
            validated_sql=None,
            rule_triggered=val.rule_triggered,
            explain_cost=None,
            duration_ms=dur_ms,
            columns=[],
            rows=[],
            row_count=0,
            explanation=f"Query blocked by SQL security policy ({val.rule_triggered}): {val.reason}",
            error_message=val.reason,
        )

    safe_sql = val.validated_sql
    analytics_engine = get_analytics_engine()
    explain_cost: float | None = None

    try:
        async with analytics_engine.connect() as conn:
            async with conn.begin():
                # Layer 2: Strict server-enforced read-only transaction, pinned search_path, timeouts, & RLS tenant GUC
                await conn.execute(text("SET TRANSACTION READ ONLY"))
                await conn.execute(text("SET LOCAL search_path = analytics"))
                await conn.execute(text(f"SET LOCAL statement_timeout = '{int(settings.analytics_statement_timeout_ms)}ms'"))
                await conn.execute(text(f"SET LOCAL lock_timeout = '{int(settings.analytics_lock_timeout_ms)}ms'"))
                await conn.execute(
                    text(f"SET LOCAL idle_in_transaction_session_timeout = '{int(settings.analytics_idle_tx_timeout_ms)}ms'")
                )
                await conn.execute(text("SET LOCAL work_mem = '16MB'"))
                await conn.execute(
                    text("SELECT set_config('app.current_workspace_id', :ws_id, true)"),
                    {"ws_id": str(workspace_id)},
                )

                # Layer 3: EXPLAIN cost threshold gate BEFORE executing
                exp_res = await conn.execute(text(f"EXPLAIN (FORMAT JSON) {safe_sql}"))
                plan_json: Any = exp_res.scalar_one()
                if isinstance(plan_json, str):
                    plan_json = json.loads(plan_json)
                if isinstance(plan_json, list) and plan_json:
                    explain_cost = float((plan_json[0].get("Plan") or {}).get("Total Cost", 0.0))
                if explain_cost is not None and explain_cost > settings.analytics_max_explain_cost:
                    raise PermissionError(
                        f"Query EXPLAIN cost ({explain_cost:.1f}) exceeds threshold ({settings.analytics_max_explain_cost:.1f})."
                    )

                # Execute regenerated SQL strictly!
                result = await conn.execute(text(safe_sql))
                col_names = list(result.keys())
                raw_rows = result.fetchmany(settings.analytics_max_rows)
                rows_out: list[dict[str, Any]] = []
                total_bytes = 0
                for row in raw_rows:
                    row_obj: dict[str, Any] = {}
                    for k, v in zip(col_names, row, strict=True):
                        if isinstance(v, Decimal):
                            row_obj[k] = int(v) if v == int(v) else float(v)
                        elif hasattr(v, "isoformat"):
                            row_obj[k] = v.isoformat()
                        else:
                            row_obj[k] = v
                    encoded_len = len(json.dumps(row_obj, default=str).encode("utf-8"))
                    if total_bytes + encoded_len > settings.analytics_max_bytes:
                        break
                    total_bytes += encoded_len
                    rows_out.append(row_obj)

        dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        rec = SqlExecution(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            dataset_id=dataset_id,
            question=question,
            generated_sql=raw_sql,
            validated_sql=safe_sql,
            decision="allowed",
            rule_triggered=None,
            explain_cost=explain_cost,
            duration_ms=dur_ms,
            row_count=len(rows_out),
            result_preview_json={"columns": col_names, "rows": rows_out[:50]},
        )
        db.add(rec)
        await record_audit_event(
            db,
            action="sql.executed",
            resource_type="sql_execution",
            resource_id=str(rec.id),
            workspace_id=workspace_id,
            actor_user_id=user_id,
            ip_address=ip_address,
            details={"row_count": len(rows_out), "explain_cost": explain_cost, "duration_ms": dur_ms},
        )
        await db.commit()
        return SqlExecutionOutcome(
            execution_id=rec.id,
            decision="allowed",
            generated_sql=raw_sql,
            validated_sql=safe_sql,
            rule_triggered=None,
            explain_cost=explain_cost,
            duration_ms=dur_ms,
            columns=col_names,
            rows=rows_out,
            row_count=len(rows_out),
            explanation="",
        )

    except PermissionError as exc:
        dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        rec = SqlExecution(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            dataset_id=dataset_id,
            question=question,
            generated_sql=raw_sql,
            validated_sql=safe_sql,
            decision="denied",
            rule_triggered="explain_cost_exceeded",
            explain_cost=explain_cost,
            duration_ms=dur_ms,
            row_count=0,
            error_message=str(exc),
        )
        db.add(rec)
        await db.commit()
        return SqlExecutionOutcome(
            execution_id=rec.id,
            decision="denied",
            generated_sql=raw_sql,
            validated_sql=safe_sql,
            rule_triggered="explain_cost_exceeded",
            explain_cost=explain_cost,
            duration_ms=dur_ms,
            columns=[],
            rows=[],
            row_count=0,
            explanation=str(exc),
            error_message=str(exc),
        )
    except Exception as exc:
        dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        rec = SqlExecution(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            dataset_id=dataset_id,
            question=question,
            generated_sql=raw_sql,
            validated_sql=safe_sql,
            decision="error",
            rule_triggered="db_execution_error",
            explain_cost=explain_cost,
            duration_ms=dur_ms,
            row_count=0,
            error_message=str(exc)[:1000],
        )
        db.add(rec)
        await db.commit()
        return SqlExecutionOutcome(
            execution_id=rec.id,
            decision="error",
            generated_sql=raw_sql,
            validated_sql=safe_sql,
            rule_triggered="db_execution_error",
            explain_cost=explain_cost,
            duration_ms=dur_ms,
            columns=[],
            rows=[],
            row_count=0,
            explanation=f"SQL execution failed: {exc}",
            error_message=str(exc),
        )


async def answer_data_question(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID | None,
    question: str,
    conversation_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
    ip_address: str | None = None,
) -> SqlExecutionOutcome:
    """Full NL-to-SQL pipeline: retrieve schema -> generate structured SQL -> validate ->
    up to 2 fully revalidated repair attempts -> execute -> grounded explanation.
    """
    settings = get_settings()
    gateway = get_ollama_gateway()
    datasets, allowed_views, schema_text = await get_workspace_dataset_schemas(db, workspace_id)
    if not datasets:
        return SqlExecutionOutcome(
            execution_id=uuid.uuid4(),
            decision="denied",
            generated_sql="",
            validated_sql=None,
            rule_triggered="no_datasets",
            explain_cost=None,
            duration_ms=0.0,
            columns=[],
            rows=[],
            row_count=0,
            explanation="No structured CSV/XLSX datasets have been uploaded to this workspace yet.",
        )

    sql_schema = {
        "type": "object",
        "properties": {
            "sql": {"type": "string"},
            "notes": {"type": "string"},
        },
        "required": ["sql"],
    }

    system_prompt = (
        "You generate safe, read-only PostgreSQL SELECT queries against the workspace's allowlisted views in schema `analytics`.\n"
        "STRICT RULES:\n"
        "- Exactly ONE SELECT query. No comments (`--` or `/* */`), no semicolons, no `SELECT *`.\n"
        "- Always list explicit column names and qualify views as `analytics.<view_name>`.\n"
        "- Always include a `LIMIT` (<= 500).\n"
        "- Use ONLY the listed views and columns.\n\n"
        f"Available views:\n{schema_text}"
    )

    feedback_history: list[ChatMessage] = [
        ChatMessage(role="system", content=system_prompt),
        ChatMessage(role="user", content=f"Question: {question}"),
    ]

    last_outcome: SqlExecutionOutcome | None = None
    # Initial attempt + at most 2 repair attempts (each fully revalidated!)
    for _attempt in range(3):
        res = await gateway.generate_structured(
            feedback_history, sql_schema, model=settings.default_sql_model, num_ctx=4096, temperature=0.0
        )
        candidate_sql = str(res.get("sql", "")).strip()
        outcome = await execute_validated_sql(
            db,
            workspace_id=workspace_id,
            user_id=user_id,
            question=question,
            raw_sql=candidate_sql,
            allowed_views=allowed_views,
            conversation_id=conversation_id,
            message_id=message_id,
            dataset_id=datasets[0].id if len(datasets) == 1 else None,
            ip_address=ip_address,
        )
        last_outcome = outcome
        if outcome.decision == "allowed":
            break
        # Feed exact validator/DB error back for bounded repair
        feedback_history.append(ChatMessage(role="assistant", content=json.dumps({"sql": candidate_sql})))
        feedback_history.append(
            ChatMessage(
                role="user",
                content=(
                    f"That SQL failed ({outcome.rule_triggered}: {outcome.error_message}). "
                    "Fix it using ONLY allowlisted views and explicit columns, no SELECT *, no comments, and include LIMIT."
                ),
            )
        )

    assert last_outcome is not None
    if last_outcome.decision == "allowed":
        # Generate concise grounded explanation from actual rows ONLY
        preview_json = json.dumps(
            {"columns": last_outcome.columns, "row_count": last_outcome.row_count, "rows": last_outcome.rows[:25]},
            default=str,
        )
        parts: list[str] = []
        try:
            async for ch in gateway.generate_stream(
                [
                    ChatMessage(
                        role="system",
                        content=(
                            "Write a brief, direct 2-4 sentence factual explanation answering the user's question "
                            "using ONLY the exact SQL query result provided. Never invent numbers not present in the result."
                        ),
                    ),
                    ChatMessage(
                        role="user",
                        content=f"Question: {question}\nExecuted SQL: {last_outcome.validated_sql}\nResult JSON: {preview_json}",
                    ),
                ],
                model=settings.default_chat_model,
                num_ctx=4096,
                temperature=0.0,
            ):
                parts.append(ch.token)
            last_outcome.explanation = "".join(parts).strip() or f"Query returned {last_outcome.row_count} row(s)."
        except Exception:
            last_outcome.explanation = f"Query returned {last_outcome.row_count} row(s)."

        # Persist explanation on sql_executions record
        rec = await db.get(SqlExecution, last_outcome.execution_id)
        if rec is not None:
            rec.explanation = last_outcome.explanation
            await db.commit()

    return last_outcome
