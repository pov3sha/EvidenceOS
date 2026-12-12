# Evidence OS — Threat Model

## 1. Security Posture & Trust Boundaries

Evidence OS is designed for local, air-gappable enterprise deployments where sensitive documents, policies, contracts, and structured datasets are queried by multiple users across isolated workspaces.

### Trust Boundaries
1. **Browser ↔ Reverse Proxy (Edge):** Untrusted user input, session cookies, CSRF tokens, SSE streams, and rendered Markdown/PDFs.
2. **API / Worker ↔ PostgreSQL:** Two distinct database principals:
   - `evidence_app` (application CRUD + migrations via one-shot migration job).
   - `analytics_reader` (read-only NL-to-SQL execution on `security_invoker` views over `FORCE ROW LEVEL SECURITY` tables in `analytics` schema only).
3. **API / Worker ↔ Local Ollama:** Strictly loopback / private Docker host network (`trust_env=False`, `OLLAMA_NO_CLOUD=1`). Never exposed publicly; cloud-tagged models rejected.
4. **API / Worker ↔ Uploaded Files / Parsers:** All uploaded binaries, filenames, document text, and spreadsheet cell values are **untrusted input** processed in resource-bounded subprocesses outside the web root.

## 2. STRIDE Analysis & Mitigations

| Threat | Attack Vector | Mitigation | Residual Risk |
|---|---|---|---|
| **Spoofing** | Credential stuffing, session hijacking, default credentials | Argon2id hashing; first-run owner setup (no defaults); server-side opaque session tokens in `HttpOnly`, `SameSite=Lax`, `Secure` (HTTPS) cookies; per-IP/account login rate throttling | Weak user-chosen passwords mitigated via minimum length/entropy checks |
| **Tampering (SQL / Data)** | Prompt-injected or adversarial NL-to-SQL attempting writes, DDL, stacked queries, CTE writes, `COPY`, `set_config`, or catalog access | **3-Layer Defense**: (1) SQLGlot PostgreSQL AST deny-by-default allowlist + execution of AST-regenerated SQL; (2) Dedicated `analytics_reader` role with SELECT only on approved views, read-only tx, revoked dangerous functions, `FORCE ROW LEVEL SECURITY`, server-set tenant GUC; (3) Runtime EXPLAIN cost gate, row/byte caps, timeouts | Novel PostgreSQL planner edge cases mitigated by DB timeouts + memory/temp-file limits |
| **Tampering (Prompt Injection)** | Malicious instructions inside uploaded PDFs/DOCX/CSV attempting to hijack routing, leak other docs, or forge citations | Evidence wrapped in explicit untrusted delimiters; document text cannot invoke tools, alter routes, or modify ACLs; independent verifier model + deterministic span/entity checks validate citations against permitted chunks only | Prompt injection defenses **reduce risk and do not eliminate it**; measured continuously against adversarial corpus |
| **Repudiation** | Disputed data access, conflict dismissal, or SQL execution | Append-only, SHA-256 hash-chained `audit_events` recording actor, workspace, action, target, SQL decision/rule, and timestamp; logs redact secrets & document content by default | Host-level DB superuser compromise could rewrite the chain unless backups/external log shipping are used |
| **Information Disclosure (Cross-Tenant)** | Cross-workspace data leakage via API, retrieval caches, vector/BM25 search, old citations, or NL-to-SQL | Workspace + ACL filters enforced inside service layer AND inside SQL `WHERE` clauses (BM25, HNSW, RLS); query/retrieval caches keyed by permission scope; permissions re-verified on every turn and citation lookup | Misconfigured workspace membership by an admin |
| **Information Disclosure (XSS / Exfiltration)** | Markdown HTML injection, remote tracking images (`![](https://...)`), `javascript:` links, CSV formula injection (`=CMD|...`) | Markdown rendered with raw HTML disabled, strict link scheme allowlist (`http`, `https`, `mailto`), remote images blocked, strict CSP; spreadsheet exports prefix dangerous leading chars (`=`, `+`, `-`, `@`, `\t`, `\r`) | Browser extensions outside application control |
| **Denial of Service** | Zip bombs (DOCX/XLSX), huge PDFs, Cartesian SQL joins, recursive CTEs, Ollama queue flooding, slowloris | Upload size/page/decompression caps; parser subprocess CPU/RAM/timeout limits; per-model Ollama concurrency semaphores + bounded queues + cancellation + circuit breaker; SQL join/depth/limit/EXPLAIN cost/timeout caps; HTTP request size & rate limits | Large legitimate OCR batches may queue; queue depth surfaced in UI |
| **Elevation of Privilege** | Viewer/Editor calling Admin/Owner endpoints or mutating roles/settings | Explicit role hierarchy check (`owner > admin > editor > viewer`) on every endpoint + automated RBAC security test matrix | None known within tested matrix |
| **Data Exfiltration to Cloud AI** | Accidental use of Ollama Cloud or hosted APIs | `OLLAMA_NO_CLOUD=1`, rejection of `:cloud`/`-cloud` tags, zero external AI SDK dependencies, verified via outbound-network-blocked query test | Operator manually enabling cloud outside documented config |

