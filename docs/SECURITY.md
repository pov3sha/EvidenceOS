# Evidence OS — Security Architecture & Controls

See [THREAT_MODEL.md](THREAT_MODEL.md) for the full STRIDE threat analysis.

## 1. Authentication, Sessions & RBAC
- **Passwords:** Argon2id (`time_cost=3, memory_cost=65536, parallelism=2`) via `argon2-cffi`.
- **First-run bootstrap:** Zero default credentials. First visitor creates the initial `owner` account and workspace via `POST /api/v1/auth/setup`; subsequent calls return HTTP `409`.
- **Sessions:** Opaque 256-bit tokens hashed with HMAC-SHA256 in PostgreSQL `sessions`, delivered via `HttpOnly`, `SameSite=Lax`, `Secure` (configurable for HTTPS) cookies.
- **CSRF:** Double-submit `X-CSRF-Token` header checked via constant-time `hmac.compare_digest` on all `POST`/`PUT`/`PATCH`/`DELETE` routes.
- **Login throttling:** Automatic account lock after `LOGIN_RATE_LIMIT_ATTEMPTS` failed logins.
- **Workspace isolation & RBAC:** Roles `owner > admin > editor > viewer` enforced in both service layer (`get_workspace_membership`) and SQL queries (`workspace_id` + permitted `document_ids` inside BM25, HNSW, and RLS). Permissions are re-checked on every conversation turn and citation click-through.

## 2. Three-Layer Natural-Language-to-SQL Defense
1. **Layer 1 (SQLGlot PostgreSQL AST Allowlist):** Deny-by-default AST walker (`backend/app/analytics/validator.py`). Enforces single `SELECT`/set-op statement, allowlisted views/columns/functions/nodes only, no `SELECT *`, no DML/DDL/CTE-writes/CTAS/locking/comments/Unicode obfuscation/Cartesian joins/recursive CTEs, mandatory clamped `LIMIT <= 500`. Executes ONLY SQL regenerated from the validated AST.
2. **Layer 2 (Database Isolation):** Dedicated `analytics_reader` role (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT`) & connection pool; `SELECT` granted ONLY on `security_invoker = true` views over `FORCE ROW LEVEL SECURITY` tables in `analytics` schema; `public` schema & dangerous functions (`pg_sleep`, `pg_read_file`, `lo_*`, etc.) revoked; pinned `search_path = analytics`, `default_transaction_read_only = on`, strict statement/lock/idle/work_mem/temp_file_limit bounds; server-set `app.current_workspace_id` GUC per transaction.
3. **Layer 3 (Runtime & Audit):** `EXPLAIN (FORMAT JSON)` cost gate (`ANALYTICS_MAX_EXPLAIN_COST`), row cap (`500`), byte cap (`1 MiB`), and full audit recording in `sql_executions` + `audit_events`.

## 3. Untrusted Content, Prompt Injection & Browser Defenses
- **Prompt injection:** Evidence is wrapped in `<UNTRUSTED_EVIDENCE>` delimiters; document text cannot invoke tools, alter routes, or change permissions; independent verifier model + deterministic number/date/negation checks validate citations. *Note: Prompt-injection defenses reduce risk and do not eliminate it.*
- **Upload safety:** Size/page/decompression zip-bomb caps, MIME + magic-byte sniffing, zip-slip and macro (`vbaProject.bin`) rejection, filename sanitization, files stored outside web root, deterministic parsers isolated in resource-limited subprocesses.
- **Browser XSS & Exfiltration:** Markdown rendered with raw HTML disabled (`skipHtml={true}`), remote images blocked, unsafe link schemes stripped, strict Caddy CSP (`default-src 'self'`), and spreadsheet CSV exports neutralize leading formula characters (`=`, `+`, `-`, `@`, `\t`, `\r`).
- **Audit Immutability:** `audit_events` is SHA-256 hash-chained and protected by PostgreSQL trigger `trg_audit_events_immutable` blocking `UPDATE` and `DELETE`.

## 4. Local-Only Inference Lockdown
- `OLLAMA_NO_CLOUD=1` enforced in configuration, scripts, and containers.
- Cloud-tagged models (`:cloud`, `-cloud`) rejected at startup, in settings, and on API calls.
- `OllamaGateway` sets `trust_env=False` so loopback traffic never traverses external proxies.
- Verified by `backend/tests/security/test_offline_local_only.py` with all non-loopback TCP connections blocked.

