# ADR 0004: Three-Layer Natural-Language-to-SQL Security Architecture

- **Status:** Accepted
- **Date:** 2026-12-11

## Context

Evidence OS lets users upload CSV/XLSX datasets and ask natural-language data questions. Generating and executing SQL from LLM output is a classic high-severity injection and data-exfiltration surface.

## Decision

Enforce **three independent defense-in-depth layers** in `backend/app/analytics/`:

### Layer 1 — Deny-by-Default AST Allowlist (`validator.py`)
- Parse LLM-generated SQL strictly with `sqlglot.parse(sql, read="postgres")`.
- Reject parse errors, empty input, multiple statements, and any opaque `exp.Command` or un-allowlisted AST node type.
- Allow ONLY `SELECT`, set operations (`UNION`/`INTERSECT`/`EXCEPT` with `SELECT`), and non-modifying CTEs (`WITH` without `INSERT`/`UPDATE`/`DELETE`/`MERGE` and without `RECURSIVE`).
- Reject `SELECT *` (`exp.Star`), `SELECT INTO`, `CREATE TABLE AS`, row locking (`FOR UPDATE`/`FOR SHARE`), `COPY`, `SET`/`RESET`, `DO`, `CALL`, DDL, DML, and system catalog schemas (`pg_catalog`, `information_schema`, `pg_toast`, `public`).
- Require every table and column reference to resolve explicitly to the workspace's allowlisted dataset views in `analytics`.
- Allowlist only safe scalar/aggregate functions (explicitly denying `pg_sleep`, `pg_read_file`, `lo_*`, `dblink*`, `set_config`, `current_setting`, `pg_terminate_backend`, etc.) and safe operators.
- Enforce bounded join count (≤4), no cross joins / Cartesian joins without explicit ON predicate, bounded subquery nesting depth (≤3), bounded SQL length (≤4000 chars), and mandatory `LIMIT` (injected/clamped to `≤500`).
- **Execute ONLY SQL regenerated from the validated AST (`ast.sql(dialect="postgres")`)**, neutralizing comment/quoting/Unicode obfuscation.

### Layer 2 — Database Isolation (`analytics` schema + `analytics_reader` role)
Must hold **even if Layer 1 is completely bypassed**:
- Uploaded datasets are stored in base tables in `analytics` containing `workspace_id UUID NOT NULL` with `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` using policy `workspace_id = NULLIF(current_setting('app.current_workspace_id', true), '')::uuid`.
- Each dataset exposes a `WITH (security_invoker = true)` view exposing only user-data columns (hiding internal metadata).
- Dedicated PostgreSQL role `analytics_reader` (and separate asyncpg pool):
  - `NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`
  - `REVOKE ALL ON SCHEMA public` and all application tables
  - `REVOKE CREATE, TEMP ON DATABASE`
  - `GRANT USAGE ON SCHEMA analytics` and `GRANT SELECT` ONLY on approved dataset views
  - `REVOKE EXECUTE` on dangerous functions where applicable + `SET ROLE` restrictions
  - Per-transaction enforcement by server code: `BEGIN READ ONLY`, `SET LOCAL search_path = analytics`, `SET LOCAL statement_timeout = '5000ms'`, `SET LOCAL lock_timeout = '1000ms'`, `SET LOCAL idle_in_transaction_session_timeout = '10000ms'`, `SET LOCAL work_mem = '16MB'`, `SET LOCAL temp_file_limit = '32MB'`, and `SELECT set_config('app.current_workspace_id', $1, true)` set strictly by the server from the authenticated session, never from model output.

### Layer 3 — Runtime Guards & Auditing
- Run `EXPLAIN (FORMAT JSON)` on the regenerated query first; reject if estimated total cost exceeds `ANALYTICS_MAX_EXPLAIN_COST` (default `50000`).
- Enforce hard row cap (`500` rows) and serialized byte cap (`1 MiB`), cancellation on client disconnect, per-user rate limiting, and immutable audit logging in `sql_executions` and `audit_events` (question, generated SQL, validated SQL, allow/deny decision, rule triggered, duration, row count).

