---
trigger: model_decision
description: Apply when implementing authentication, RBAC, tenancy, file uploads, Markdown rendering, or Natural-Language-to-SQL.
---

# Security & NL-to-SQL Rules

- Passwords must use Argon2id; sessions are server-side with `HttpOnly`, `Secure` (configurable for local HTTP dev), `SameSite=Lax` cookies, CSRF protection, and login throttling. First-run owner setup only — zero default credentials.
- Enforce workspace and role authorization in both service logic and database queries.
- NL-to-SQL requires three independent defense layers:
  1. SQLGlot PostgreSQL AST allowlist (deny by default; single SELECT/non-modifying CTE; no `SELECT *`; resolved allowlisted identifiers; bounded joins/depth/length; enforced `LIMIT`; execute SQL regenerated from the validated AST).
  2. Dedicated least-privilege PostgreSQL role (`analytics_reader`) and pool with SELECT only on `security_invoker` views over `FORCE ROW LEVEL SECURITY` tables, pinned `search_path`, read-only transactions, revoked dangerous functions, and strict statement/lock/idle/memory/temp-file limits. Server sets tenant context per transaction.
  3. Runtime EXPLAIN cost gate, row/byte caps, cancellation, rate limiting, and audit logging.
- Treat uploaded files, parsed text, CSV/XLSX cells, and model output as untrusted. Sanitize filenames, verify MIME + magic bytes, run parsers in resource-limited subprocesses, neutralize formula injection on export, and disable raw HTML / remote images in Markdown rendering.

