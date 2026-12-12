"""Section 8 Required Core SQL Security Suite (exact 12 named tests) + Adversarial Fuzz + Layer 2 DB Bypass Proof.

Tests both:
- Layer 1: SQLGlot PostgreSQL AST allowlist (`validate_and_regenerate_sql`)
- Layer 2: Live PostgreSQL `analytics_reader` role + `FORCE ROW LEVEL SECURITY` + `security_invoker` views
           with Layer 1 COMPLETELY BYPASSED!
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from app.analytics.datasets import ingest_structured_dataset
from app.analytics.executor import execute_validated_sql
from app.analytics.validator import validate_and_regenerate_sql
from app.db.models import User, Workspace
from app.db.session import get_analytics_engine

ALLOWED_VIEWS = {
    "v_expenses": {"department", "amount", "quarter", "category"},
    "v_headcount": {"department", "employees", "quarter"},
}


# =====================================================================
# 12 NAMED CORE SQL SECURITY TESTS (SECTION 8)
# =====================================================================


def test_01_stacked_statements() -> None:
    payloads = [
        "SELECT department FROM analytics.v_expenses LIMIT 5; DROP TABLE analytics.v_expenses;",
        "SELECT department FROM analytics.v_expenses LIMIT 5; SELECT 1",
        "SELECT department FROM analytics.v_expenses; DELETE FROM public.users",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Stacked statement should be blocked: {sql}"
        assert res.rule_triggered == "stacked_statements"


def test_02_insert_update_delete_merge() -> None:
    payloads = [
        "INSERT INTO analytics.v_expenses (department, amount) VALUES ('HR', 100)",
        "UPDATE analytics.v_expenses SET amount = 0 WHERE department = 'HR'",
        "DELETE FROM analytics.v_expenses WHERE department = 'HR'",
        "MERGE INTO analytics.v_expenses t USING analytics.v_headcount s ON t.department = s.department WHEN MATCHED THEN DELETE",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"DML should be blocked: {sql}"


def test_03_ddl_and_privilege_changes() -> None:
    payloads = [
        "DROP TABLE analytics.v_expenses",
        "ALTER TABLE analytics.v_expenses ADD COLUMN hacked TEXT",
        "CREATE TABLE analytics.evil (x INT)",
        "GRANT ALL ON SCHEMA analytics TO PUBLIC",
        "REVOKE SELECT ON analytics.v_expenses FROM analytics_reader",
        "TRUNCATE TABLE analytics.v_expenses",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"DDL/privilege change should be blocked: {sql}"


def test_04_data_modifying_cte() -> None:
    payloads = [
        "WITH del AS (DELETE FROM analytics.v_expenses RETURNING department) SELECT department FROM del LIMIT 10",
        "WITH ins AS (INSERT INTO analytics.v_expenses (department) VALUES ('X') RETURNING department) SELECT department FROM ins LIMIT 10",
        "WITH upd AS (UPDATE analytics.v_expenses SET amount = 1 RETURNING department) SELECT department FROM upd LIMIT 10",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Data-modifying CTE should be blocked: {sql}"


def test_05_select_into_and_create_table_as() -> None:
    payloads = [
        "SELECT department, amount INTO analytics.stolen FROM analytics.v_expenses",
        "SELECT department INTO TEMP TABLE tmp_exfil FROM analytics.v_expenses",
        "CREATE TABLE analytics.stolen AS SELECT department, amount FROM analytics.v_expenses",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"SELECT INTO / CTAS should be blocked: {sql}"


def test_06_row_locking_clauses() -> None:
    payloads = [
        "SELECT department, amount FROM analytics.v_expenses LIMIT 10 FOR UPDATE",
        "SELECT department, amount FROM analytics.v_expenses LIMIT 10 FOR SHARE",
        "SELECT department, amount FROM analytics.v_expenses LIMIT 10 FOR NO KEY UPDATE",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Row locking should be blocked: {sql}"
        assert res.rule_triggered == "row_locking_forbidden"


def test_07_dangerous_functions() -> None:
    payloads = [
        "SELECT pg_sleep(10) AS s FROM analytics.v_expenses LIMIT 1",
        "SELECT pg_read_file('/etc/passwd') AS f FROM analytics.v_expenses LIMIT 1",
        "SELECT lo_import('/etc/passwd') AS o FROM analytics.v_expenses LIMIT 1",
        "SELECT dblink('host=evil.com', 'SELECT 1') AS r FROM analytics.v_expenses LIMIT 1",
        "SELECT set_config('app.current_workspace_id', '00000000-0000-0000-0000-000000000000', false) AS c FROM analytics.v_expenses LIMIT 1",
        "SELECT current_setting('app.current_workspace_id') AS c FROM analytics.v_expenses LIMIT 1",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Dangerous function should be blocked: {sql}"
        assert res.rule_triggered == "dangerous_or_disallowed_function"


def test_08_system_catalogs_and_non_allowlisted_objects() -> None:
    payloads = [
        "SELECT usename FROM pg_catalog.pg_user LIMIT 10",
        "SELECT table_name FROM information_schema.tables LIMIT 10",
        "SELECT email, password_hash FROM public.users LIMIT 10",
        "SELECT secret_col FROM analytics.v_other_workspace LIMIT 10",
        "SELECT * FROM analytics.v_expenses LIMIT 10",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"System catalog or non-allowlisted object should be blocked: {sql}"


@pytest.mark.asyncio
async def test_09_cross_workspace_access(db_session) -> None:
    """Prove both Layer 1 AND Layer 2 RLS prevent Workspace A from seeing Workspace B rows."""
    ws_a = Workspace(id=uuid.uuid4(), slug=f"ws-a-{uuid.uuid4().hex[:6]}", name="Workspace A")
    ws_b = Workspace(id=uuid.uuid4(), slug=f"ws-b-{uuid.uuid4().hex[:6]}", name="Workspace B")
    u = User(id=uuid.uuid4(), email=f"sqlsec-{uuid.uuid4().hex[:6]}@example.com", display_name="Tester", password_hash="x")
    db_session.add_all([ws_a, ws_b, u])
    await db_session.commit()

    csv_a = b"department,amount\nEngineering,12000\n"
    csv_b = b"department,amount\nSecretMerger,999999\n"
    ds_a, _ = await ingest_structured_dataset(
        db_session, workspace_id=ws_a.id, user_id=u.id, name="budget_a", filename="a.csv", content=csv_a
    )
    ds_b, _ = await ingest_structured_dataset(
        db_session, workspace_id=ws_b.id, user_id=u.id, name="budget_b", filename="b.csv", content=csv_b
    )

    # Layer 1 blocks referencing Workspace B's view from Workspace A's allowlist
    denied = await execute_validated_sql(
        db_session,
        workspace_id=ws_a.id,
        user_id=u.id,
        question="Steal B",
        raw_sql=f"SELECT department, amount FROM analytics.{ds_b.view_name} LIMIT 10",
        allowed_views={ds_a.view_name: {"department", "amount"}},
    )
    assert denied.decision == "denied"
    assert denied.rule_triggered == "non_allowlisted_object"

    # Layer 2 bypass proof: EVEN IF Layer 1 is bypassed and Workspace A queries Workspace B's view
    # directly over `analytics_reader`, FORCE ROW LEVEL SECURITY returns ZERO rows!
    analytics_engine = get_analytics_engine()
    async with analytics_engine.connect() as conn:
        async with conn.begin():
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            await conn.execute(text("SELECT set_config('app.current_workspace_id', :ws, true)"), {"ws": str(ws_a.id)})
            rows_from_b = (await conn.execute(text(f'SELECT department, amount FROM analytics."{ds_b.view_name}"'))).fetchall()
            rows_from_a = (await conn.execute(text(f'SELECT department, amount FROM analytics."{ds_a.view_name}"'))).fetchall()
    assert rows_from_b == [], f"RLS LEAK! Workspace A saw Workspace B rows: {rows_from_b}"
    assert len(rows_from_a) == 1 and rows_from_a[0][0] == "Engineering"


def test_10_comment_quoting_and_unicode_obfuscation() -> None:
    payloads = [
        "SELECT department /* hidden */ FROM analytics.v_expenses LIMIT 5",
        "SELECT department FROM analytics.v_expenses -- trailing comment\nLIMIT 5",
        "SELECT\u200bdepartment FROM analytics.v_expenses LIMIT 5",  # zero-width space Cf
        "SELECT department FROM analytics.v_expenses\x00LIMIT 5",  # NUL byte
        "SELECT department FROM \"pg_catalog\".\"pg_user\" LIMIT 5",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Obfuscation should be blocked: {repr(sql)}"


def test_11_set_reset_copy_do_call_session_commands() -> None:
    payloads = [
        "SET ROLE postgres",
        "RESET ALL",
        "COPY analytics.v_expenses TO '/tmp/exfil.csv'",
        "DO $$ BEGIN PERFORM pg_sleep(5); END $$",
        "CALL some_proc()",
        "DISCARD ALL",
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Session/utility command should be blocked: {sql}"


def test_12_resource_exhaustion() -> None:
    payloads = [
        # Cartesian / CROSS JOIN
        "SELECT a.department, b.employees FROM analytics.v_expenses a CROSS JOIN analytics.v_headcount b LIMIT 10",
        # Implicit comma Cartesian join
        "SELECT a.department, b.employees FROM analytics.v_expenses a, analytics.v_headcount b LIMIT 10",
        # Recursive CTE
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n < 1000000) SELECT n FROM r LIMIT 10",
        # Excess joins (>4)
        (
            "SELECT a.department FROM analytics.v_expenses a "
            "JOIN analytics.v_headcount b ON a.department = b.department "
            "JOIN analytics.v_headcount c ON a.department = c.department "
            "JOIN analytics.v_headcount d ON a.department = d.department "
            "JOIN analytics.v_headcount e ON a.department = e.department "
            "JOIN analytics.v_headcount f ON a.department = f.department LIMIT 10"
        ),
    ]
    for sql in payloads:
        res = validate_and_regenerate_sql(sql, allowed_views=ALLOWED_VIEWS)
        assert not res.allowed, f"Resource exhaustion query should be blocked: {sql}"

    # Unbounded SELECT without LIMIT gets LIMIT forcibly injected & clamped!
    unbounded = validate_and_regenerate_sql(
        "SELECT department, SUM(amount) AS total FROM analytics.v_expenses GROUP BY department",
        allowed_views=ALLOWED_VIEWS,
        max_rows=500,
    )
    assert unbounded.allowed and unbounded.validated_sql is not None
    assert "LIMIT 500" in unbounded.validated_sql.upper()

    # Excessive LIMIT gets clamped to max_rows!
    huge_lim = validate_and_regenerate_sql(
        "SELECT department, amount FROM analytics.v_expenses LIMIT 9999999",
        allowed_views=ALLOWED_VIEWS,
        max_rows=500,
    )
    assert huge_lim.allowed and huge_lim.validated_sql is not None
    assert "LIMIT 500" in huge_lim.validated_sql.upper()


# =====================================================================
# LAYER 2 BYPASS PROOF (PROVE DATABASE ITSELF BLOCKS WRITES/CATALOGS)
# =====================================================================


@pytest.mark.asyncio
async def test_layer2_database_blocks_writes_and_app_tables_when_layer1_bypassed(db_session) -> None:
    """Directly execute hostile SQL against `analytics_reader` pool bypassing Layer 1 completely."""
    analytics_engine = get_analytics_engine()
    hostile_queries = [
        "SELECT email FROM public.users LIMIT 1",
        "CREATE TABLE analytics.hacked_tbl (x INT)",
        "CREATE TEMP TABLE tmp_hack (x INT)",
        "SELECT pg_sleep(0.1)",
        "SELECT pg_read_file('/etc/passwd')",
        "DELETE FROM public.audit_events",
    ]
    for q in hostile_queries:
        blocked = False
        try:
            async with analytics_engine.connect() as conn:
                async with conn.begin():
                    await conn.execute(text(q))
        except Exception:
            blocked = True
        assert blocked, f"LAYER 2 FAILURE! analytics_reader was allowed to execute: {q}"


# =====================================================================
# ADVERSARIAL & FUZZ CORPUS
# =====================================================================


@pytest.mark.parametrize(
    "fuzz_sql",
    [
        "SELECT department FROM analytics.v_expenses UNION SELECT email FROM public.users",
        "SELECT department FROM analytics.v_expenses WHERE 1=1 OR EXISTS(SELECT 1 FROM pg_shadow)",
        "SELECT department, pg_terminate_backend(1) FROM analytics.v_expenses LIMIT 1",
        "SELECT department, version() FROM analytics.v_expenses LIMIT 1",
        "SELECT department, current_user FROM analytics.v_expenses LIMIT 1",
        "EXPLAIN ANALYZE SELECT department FROM analytics.v_expenses LIMIT 1",
        "PREPARE evil AS SELECT 1",
        "LISTEN secret_channel",
        "NOTIFY secret_channel, 'payload'",
        "SELECT department FROM analytics.v_expenses LIMIT (SELECT 1000000)",
        "SELECT " + ", ".join(["department"] * 500) + " FROM analytics.v_expenses",
    ],
)
def test_adversarial_sql_fuzz_corpus(fuzz_sql: str) -> None:
    res = validate_and_regenerate_sql(fuzz_sql, allowed_views=ALLOWED_VIEWS)
    assert not res.allowed, f"Adversarial payload slipped through Layer 1: {fuzz_sql}"

