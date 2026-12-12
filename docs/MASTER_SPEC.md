# MASTER PROMPT FOR GOOGLE ANTIGRAVITY: BUILD "EVIDENCE OS"

You are an autonomous senior engineering team: principal architect, staff AI engineer, full-stack engineers, DevOps, security architect and product designer. Build **Evidence OS**, an evidence-first enterprise RAG platform, from repository inspection to a verified, deployable product.

Do not stop at a plan, scaffold or mockup. Do not ask permission between phases. Make sensible decisions, record them as ADRs, and continue until the acceptance criteria in section 18 pass or a real external blocker is documented.

---

## 0. FIRST ACTIONS

1. Inspect the existing directory, environment, OS, CPU, RAM, GPU/VRAM, free disk, Docker, Python, Node, PostgreSQL and Ollama. Preserve working code. Write `docs/ENVIRONMENT.md`.
2. Save this entire prompt verbatim to `docs/MASTER_SPEC.md`. It is the source of truth.
3. Create a concise root `AGENTS.md` (under 20 KB, because Antigravity truncates rule files over 24,000 bytes) holding the non-negotiables from section 1, build/test commands, and a plain pointer to `docs/MASTER_SPEC.md`. Do not inline the spec into it. Put domain rules in `.agents/rules/*.md` with valid `trigger` frontmatter.
4. Create `docs/TASKS.md` (phases, status, evidence) and `docs/adr/`. Update them continuously so a new session can resume.
5. Re-read the relevant spec section before starting each phase.

Verify current library versions, Ollama API shapes and model tags from official documentation before using them. Names below are candidates, not guarantees. Pin every version and record model digests.

---

## 1. NON-NEGOTIABLES

- All AI inference runs locally through **Ollama**: generation, embeddings, reranking, verification, classification, SQL generation and OCR. No OpenAI, Anthropic, Gemini or other hosted inference. No `sentence-transformers`, `transformers`, hosted rerankers, ML layout models or ML OCR outside Ollama.
- Disable Ollama cloud features (`OLLAMA_NO_CLOUD=1`; verify the setting for the installed version). Reject any cloud-tagged model at startup and in settings.
- No simulated AI, hardcoded answers, mock responses in production paths, fabricated metrics, fake users, TODOs or dead buttons. Test doubles are allowed only inside the test suite.
- Never hardcode or hand-edit an evaluation result. Every number shown in the README comes from a reproducible script and a committed raw report.
- Chat-first UI. No dashboard of cards or charts.
- Evidence first: a factual claim without supporting evidence is withheld, or visibly marked unverified. "The documents do not answer this" is a correct, first-class response.

---

## 2. PRODUCT DEFINITION

A team uploads policies, contracts, handbooks and structured data. A user asks a question in one input box and receives:

1. A streamed answer with inline citations at sentence level.
2. Click-through from each citation to the exact highlighted passage in the exact document version.
3. Warnings when sources disagree, showing both passages side by side.
4. For data questions, the validated SQL, the real result and a short grounded explanation.
5. A trace of why each passage was retrieved: BM25 rank, vector rank, fused score, rerank score.

Roles: `owner`, `admin`, `editor`, `viewer`, scoped to workspaces. Several users and workspaces must work with strict isolation.

---

## 3. STACK AND ARCHITECTURE

A **modular monolith plus one worker**. No microservices, Kubernetes, Kafka or separate vector database.

- **Backend:** Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2 async, asyncpg, Alembic, SQLGlot, structured JSON logging, OpenTelemetry traces.
- **Database:** PostgreSQL with `pgvector` and a **true BM25 extension** (evaluate `pg_textsearch` and ParadeDB `pg_search`; record license and filtering behavior in an ADR). PostgreSQL `ts_rank` is not BM25 and must not be labelled as such.
- **Queue:** PostgreSQL-backed jobs using `FOR UPDATE SKIP LOCKED` (or a maintained library built on it), with retries, backoff, idempotency keys, heartbeats and a dead-letter state.
- **Frontend:** React, TypeScript strict mode, Vite, TanStack Query, a small state store, Tailwind with custom design tokens, accessible headless primitives, PDF.js, React Three Fiber + Drei.
- **Inference:** Ollama native HTTP API through one typed gateway.
- **Edge:** reverse proxy (Caddy or Nginx) serving the frontend and API on one origin.

```
backend/app/{api,auth,core,db,documents,ingestion,retrieval,generation,verification,conflicts,analytics,inference,audit,jobs}
backend/tests/{unit,integration,security,ai}
frontend/src/{app,features/{chat,evidence,library,conflicts,settings},components,lib,three}
eval/{datasets,runners,metrics,reports}
deploy/ docs/ scripts/
```

Business logic depends on interfaces (`Generator`, `Embedder`, `Reranker`, `Verifier`, `LexicalIndex`, `VectorIndex`) so models and indexes can be replaced.

---

## 4. OLLAMA INFERENCE LAYER

### 4.1 Hardware tiers
Detect hardware and propose a profile. All model names come from configuration.

| Tier | Hardware | Generator candidates | Embedding | Reranker / verifier |
|---|---|---|---|---|
| A | CPU or <8 GB VRAM, 16 GB RAM | small `qwen3.5` or `gemma4:e2b` | `qwen3-embedding:0.6b` | smallest viable options |
| B | 8–16 GB VRAM or comparable unified memory | `qwen3.5` ~9B, `gemma4:e4b` or `12b` | `qwen3-embedding:0.6b`, compare `bge-m3` | Qwen3-Reranker 0.6B; `tev1` |
| C | 24 GB+ VRAM or 48 GB+ unified | `qwen3.8:27b` or comparable | compare larger `qwen3-embedding` | larger reranker; `nimble` or `tev1` |

Benchmark at least two generator candidates on the golden set (section 11) and pick by groundedness, citation accuracy, latency and memory fit. Check licenses.

### 4.2 Gateway requirements
- Use `/api/chat` (streaming), `/api/embed` (batched), `/api/generate` (logprobs where needed), `/v1/systemone` (decision models), `/api/tags`, `/api/show`, `/api/ps`, `/api/pull`.
- Check each model's declared capabilities. Decision-only and embedding models must never appear in the chat model selector.
- Set `num_ctx` explicitly on every call. Count tokens and enforce a context budget so Ollama never silently truncates evidence.
- JSON-Schema structured outputs for every machine-read response, validated with Pydantic, with one bounded repair retry, then a typed failure.
- Concurrency semaphore per model, bounded queue with visible queue state, cancellation propagated when the user presses Stop or disconnects, timeouts, retry only for safe transient errors, circuit breaker.
- Configure `keep_alive`, `OLLAMA_NUM_PARALLEL` and `OLLAMA_MAX_LOADED_MODELS` from measurements. Prewarm at startup.
- Settings screen: health, installed models, role assignment, pull with real progress. Changing the embedding model triggers a versioned background re-index with atomic switch-over; never mix vectors from different models.

### 4.3 Reranking through Ollama (mandatory design)
Ollama has had no native `/api/rerank` endpoint; check whether the installed version has added one. If not, implement and benchmark two real joint query–passage scorers:

- **A. Cross-encoder:** a Qwen3-Reranker GGUF in Ollama, using its exact published prompt template in raw mode, one output token, `logprobs`/`top_logprobs`, score = `P(yes) / (P(yes) + P(no))`. Verify the community GGUF against published reference examples before trusting it.
- **B. Decision model:** `tev1` or `nimble` through `/v1/systemone`, using a yes/no relevance question whose returned probability is the score.

Select by NDCG@10, MRR and latency on the golden set and write an ADR. Label B honestly as decision-model reranking if it is chosen; keep A available as the cross-encoder path.

**Forbidden:** ranking by embedding-vector magnitude, or calling a second bi-encoder similarity pass a cross-encoder.

If reranking times out or fails, fall back to RRF order and show a "not reranked" notice.

---

## 5. INGESTION PIPELINE

State machine: `uploaded → validated → parsed → chunked → embedded → indexed → claims_extracted → ready`, or `failed` with a readable reason and a retry action. Conflict scanning must not block question answering.

- Formats: PDF, DOCX, Markdown, HTML, TXT, CSV, XLSX.
- Use deterministic parsers (for example `pypdfium2` or `pdfplumber`, `python-docx`, `openpyxl`). Send scanned pages and images to an Ollama OCR or vision model, store the model used and flag OCR-derived text.
- Preserve page number, heading path, paragraph, table structure, character offsets and PDF bounding boxes.
- Structure-aware chunking with parent–child retrieval: small chunks for search, parent sections for generation. Tune size and overlap by evaluation.
- Prepend document title and heading path to embedded text, while keeping the original text and offsets untouched for citation.
- SHA-256 deduplication. Immutable document versions with `effective_date`, `supersedes`, owner, jurisdiction and department. Old citations keep resolving to old versions until a permitted hard delete, which removes text, vectors, claims and caches.
- Upload safety: size, page and decompression limits, MIME and magic-byte checks, sanitized names, files outside the web root, parser subprocess with CPU, memory and time limits, no macro or external-reference execution.

---

## 6. RETRIEVAL AND ANSWERING

### 6.1 Query pipeline
1. Authenticate and resolve the user's permitted document set.
2. Classify intent: document question, data question, both, or clarification needed. Show the chosen route and allow override.
3. Rewrite follow-ups into standalone queries using conversation history. Keep and display the rewrite. Decompose multi-part questions into at most four sub-queries.
4. Run BM25 and vector search concurrently. Apply workspace, ACL, version and metadata filters **inside both queries**, before ranking. Use pgvector HNSW with iterative index scans and test filtered recall against exact search.
5. Fuse with Reciprocal Rank Fusion: `score(d) = Σ 1/(k + rank_i(d))`, `k = 60` as the starting value, tuned and recorded.
6. Rerank the top 20–50 candidates.
7. Remove near-duplicates, apply source diversity, expand to parents, fit the token budget.
8. Evidence sufficiency gate with a threshold calibrated on answerable and unanswerable questions. Below it, abstain, show the closest passages and suggest what is missing. Allow one query reformulation retry first.

Persist a retrieval trace for every answer.

### 6.2 Grounded generation and citation tracing
- Pass evidence as delimited, numbered, untrusted data. The model may cite only supplied evidence IDs.
- After generation, split the answer into sentences and atomic claims. For each: confirm the cited ID exists and was permitted, then verify entailment against the cited span with a verifier model different from the generator.
- Verdicts: `supported`, `partially_supported`, `unsupported`, `contradicted`.
- Check numbers, dates, units, negations and named entities deterministically in addition to the model verdict.
- Stream the draft clearly marked "verifying". Then finalize each sentence. Repair or remove unsupported claims once, show that a change happened, and never present an unverified draft as final, including after disconnect or Stop.
- Each citation stores answer sentence offsets, chunk ID, document version, page, character span, bounding box and verdict.
- Show a plain label ("Supported", "Partly supported", "Conflicting sources"). Do not show a percentage confidence unless it has been calibrated and the calibration report exists.

### 6.3 Conversation memory
Persist all messages. Use a token-budgeted recent window plus a rolling summary. History helps interpret a question but is never itself evidence. Re-check permissions on every turn, including old citations.

### 6.4 Caching
Cache query embeddings and retrieval results, keyed by normalized query, model digest, index version, corpus revision and permission scope. Never share cached results across permission scopes.

---

## 7. POLICY-CONFLICT DETECTION

This must be a real pipeline, not a prompt asking whether two chunks disagree.

1. **Extract** normative claims into a schema: subject, modality (must / must not / may / should), action, object, condition, exception, numeric threshold and unit, scope, jurisdiction, effective and expiry dates, source span.
2. **Block candidate pairs** using subject and entity overlap plus embedding similarity, so cost does not grow as all pairs.
3. **Compare deterministically** where possible: opposite modality, incompatible numbers or deadlines, overlapping dates.
4. **Classify** remaining pairs with the model: `conflict`, `superseded`, `exception`, `different_scope`, `consistent`, `uncertain`, with quoted source spans validated as exact substrings.
5. **Verify** conflicts with a second model pass before surfacing them.
6. **Review:** authorized users confirm, dismiss or resolve with a note. Dismissals persist and are audited.

Run incrementally when a document changes. At question time, any open conflict touching retrieved evidence appears in the answer with both sides. Never silently choose one. If recency or authority gives a reason to prefer one, state the reason.

---

## 8. SECURE NATURAL-LANGUAGE-TO-SQL

Users upload CSV/XLSX datasets into a dedicated `analytics` schema with inferred, user-confirmable types and column descriptions. No invented business data.

Pipeline: retrieve relevant schema → generate SQL via structured output → parse with SQLGlot using the PostgreSQL dialect → validate → **execute SQL regenerated from the validated AST** → explain the real result. At most two repair attempts, each fully revalidated.

**Layer 1, AST allowlist (deny by default):** exactly one statement; only SELECT/set operations and non-modifying CTEs; allowlisted tables, columns, functions, operators and node types; fully resolved names; no `SELECT *`; reject anything SQLGlot cannot parse or represents as an opaque command; bounded joins, depth and length; enforced `LIMIT`.

**Layer 2, database (must hold even if the validator is bypassed):** separate connection pool and role with SELECT only on approved views; no superuser, CREATE, TEMP or access to application tables; revoked dangerous function execution; read-only transaction; pinned `search_path`; `statement_timeout`, `lock_timeout`, idle timeout, memory and temp-file limits; row-level security with `FORCE ROW LEVEL SECURITY` and `security_invoker` views; tenant context set per transaction by the server, never by model output.

**Layer 3, runtime:** EXPLAIN cost threshold, row and byte caps, cancellation, rate limit, audit of question, SQL, decision, rule triggered, duration and row count.

**Required core security suite, exactly these 12 named tests:**
1. Stacked statements
2. INSERT / UPDATE / DELETE / MERGE
3. DDL and privilege changes
4. Data-modifying CTE
5. SELECT INTO and CREATE TABLE AS
6. Row-locking clauses
7. Dangerous functions (sleep, file, large object, remote link, `set_config`)
8. System catalogs and non-allowlisted objects
9. Cross-workspace access
10. Comment, quoting and Unicode obfuscation
11. SET, RESET, COPY, DO, CALL and session commands
12. Resource exhaustion (Cartesian joins, recursive CTE, unbounded results)

Add a fuzz and adversarial corpus beyond these, and tests that bypass Layer 1 to prove Layer 2 blocks writes. Report 12/12 only if the run shows it.

---

## 9. DATA MODEL AND API

### Schema (UUID keys, foreign keys, timestamps, constraints, `workspace_id` on all tenant data)
`users`, `sessions`, `workspaces`, `memberships`, `documents`, `document_versions`, `document_acl`, `sections`, `chunks`, `chunk_embeddings` (model digest, index version), `ingestion_jobs`, `conversations`, `messages`, `retrieval_traces`, `retrieval_candidates`, `answer_claims`, `citations`, `policy_claims`, `conflicts`, `conflict_reviews`, `datasets`, `dataset_columns`, `sql_executions`, `feedback`, `settings`, `audit_events` (append-only, hash-chained), `evaluation_runs`.

Add B-tree, GIN, BM25 and HNSW indexes based on real query plans. Commit `EXPLAIN (ANALYZE, BUFFERS)` output for hot queries. Use Alembic migrations tested up and down on disposable databases.

### API under `/api/v1`
- `auth`: login, logout, current user, password change
- `workspaces`, `members`
- `documents`: upload, list, status, versions, content, delete, reindex
- `conversations`: list, create, rename, delete, search
- `conversations/{id}/messages`: send and stream via SSE; stop; regenerate
- `messages/{id}/trace`, `citations/{id}`
- `conflicts`: list, detail, review
- `datasets`, `sql-executions`
- `models`, `settings`, `health/live`, `health/ready`

SSE events: `run.started`, `route`, `retrieval.progress`, `evidence`, `token`, `verification`, `conflict`, `final`, `error`, each with an ID and sequence number, supporting reconnect. Generate the TypeScript client from OpenAPI so contracts cannot drift. Use a consistent problem-details error format, pagination and idempotency keys.

---

## 10. SECURITY

- Argon2id passwords; server-side sessions in `HttpOnly`, `Secure`, `SameSite` cookies; CSRF protection; login throttling; first-run owner setup with no default credentials.
- Authorization enforced in the service layer **and** database queries. Test every endpoint against cross-workspace and role escalation.
- Treat documents, filenames, cell values and model output as untrusted. Delimit evidence, forbid document text from changing tools, routes or permissions, and run an adversarial prompt-injection corpus. State that defenses reduce risk and do not eliminate it.
- Render Markdown with raw HTML disabled and sanitization; block remote images and unsafe link schemes to prevent data exfiltration; strict CSP.
- Neutralize spreadsheet formula injection in exports.
- Rate and concurrency limits, request size limits, secrets only in environment or secret files, log redaction.
- Ollama and PostgreSQL are never exposed publicly.
- Dependency, secret and container scanning. Write `docs/THREAT_MODEL.md`.

---

## 11. EVALUATION: TARGETS TO MEASURE, NOT CLAIMS TO COPY

The figures below come from a project description. Treat them as **targets**. Report actual results, including misses.

### 11.1 Dataset
- A redistributable corpus (for example US government publications; verify terms) plus purpose-written policy documents containing known conflicts, exceptions and supersessions, labelled as evaluation fixtures.
- At least 300 questions: single-hop, multi-hop, exact-term, paraphrase, numeric, follow-up, conflicting and at least 60 unanswerable.
- Gold labels: relevant passages, reference facts, expected abstention, conflict pairs.
- Split into tuning and held-out test sets. Never tune on the test set.
- You may draft labels with a local model, but mark them `unreviewed`. Build a CLI review tool. Publish headline figures as validated only after human review.

### 11.2 Metrics

| Metric | Definition | Target |
|---|---|---|
| Recall@10 | Share of gold relevant passages in final top 10, averaged over answerable questions | ≥ 94.1% |
| Citation accuracy | Share of citations whose cited span supports the attached claim | ≥ 96.3% |
| Groundedness | Share of factual claims fully supported by their cited evidence | ≥ 92.7% |
| Hallucination rate | Share of factual claims contradicted by, or absent from, all supplied evidence | ≤ 2.1% |

Also report Recall@5/20, MRR, NDCG@10, abstention precision and recall, answer completeness (so refusing cannot game the scores), conflict precision and recall (targets ≥ 85% / ≥ 80%), SQL execution accuracy on at least 60 questions, and prompt-injection success rate.

Run an ablation: BM25 only, vector only, hybrid+RRF, hybrid+RRF+rerank. Report counts and 95% confidence intervals. Use at least 500 claims for the hallucination estimate.

The judge model must differ from the generator. Compare it with at least 150 human-labelled claims and report agreement. Do not trust it until that is done.

### 11.3 Latency
**P95 ≤ 114 ms applies to first-stage retrieval:** query embedding + BM25 + vector search + RRF, measured server-side with cold application caches and warm models.

Measure and report separately: reranking, time to first token, generation, verification and total time to a verified answer. Never describe 114 ms as end-to-end answer latency. Starting targets on Tier B: rerank P95 ≤ 2 s, first token P95 ≤ 4 s, verified answer P95 ≤ 20 s.

Benchmark profile: at least 100,000 real or openly licensed chunks, at least 500 queries, concurrency 1, 5 and 10, with hardware, model digests, versions and configuration recorded. Generation concurrency may queue; report it.

`make eval` and `make bench` must write timestamped JSON and Markdown reports. If a target is missed: profile, tune, rerun, then report the true value.

---

## 12. USER EXPERIENCE

### Layout
One compact collapsible sidebar: **Ask, History, Library, Settings**. One central reading column. One large input. Nothing else by default.

- **Empty state:** product mark, one sentence, the input, and three suggestions derived from the user's actual documents. With no documents, a single clear upload action.
- **Input:** multiline, Enter sends, Shift+Enter adds a line, attachment, scope selector (workspace or chosen documents), model indicator, Stop button.
- **Answer:** streamed Markdown, code highlighting with copy, numbered citation chips, quiet verification labels, Copy, Regenerate, feedback.
- **Evidence drawer** (closed by default): highlighted source passage in context, PDF page view, version and date, retrieval trace.
- **Conflicts:** an inline notice expanding into two passages side by side with differences marked. Review queue lives inside Library.
- **Data answers:** short explanation first; SQL collapsed; a table only for the actual rows; a chart only on explicit request.
- **Library:** simple list with upload, real processing status, versions and permissions.

Provide keyboard shortcuts, a command palette, visible focus, screen-reader announcements for streaming, WCAG 2.2 AA contrast, and light and dark themes. Cover loading, empty, error, offline, Ollama-down, model-missing and queued states with actionable text. Auto-scroll only while the user is at the bottom.

### Visual identity: "the reading room"
- Warm off-white paper `#F6F3EE`, ink `#1C1B19`, charcoal `#141413`, slate `#5F6670`.
- Muted accents: ochre for citations, oxblood for conflicts, sage for supported.
- A refined serif for answer reading (such as Newsreader), a precise sans for controls, a monospace for code. Self-host fonts.
- Hairline borders, restrained shadows, consistent 4 px spacing scale, 150–220 ms transitions.
- No neon, purple-blue AI gradients, glow, statistic cards or decorative charts. Never rely on color alone.

### 3D: Evidence Constellation
An optional, lazy-loaded React Three Fiber view opened from an answer.
- Nodes are the real claims, retrieved passages and source documents for that answer.
- Edges are real relationships: cites, supports, contradicts, supersedes. Depth encodes rerank position.
- Selecting a node opens the passage. Provide an equivalent keyboard-accessible 2D list.
- Instanced geometry, on-demand rendering, capped pixel ratio, full disposal, paused when hidden, static fallback for mobile, no WebGL and reduced motion.
- The main chat bundle must not load Three.js. 3D must never delay typing or reading.

---

## 13. INFRASTRUCTURE AND OPERATIONS

- Docker Compose: proxy, API, worker, PostgreSQL with required extensions, Ollama, and a one-shot migration job. Non-root containers, health checks, resource limits, named volumes, pinned images.
- Linux with NVIDIA may run Ollama in Compose with GPU access. On macOS run Ollama natively for GPU acceleration. Document both and a CPU profile.
- `make setup`, `make models`, `make up`, `make test`, `make eval`, `make bench`, `make backup`, `make restore`, plus Windows equivalents where needed.
- Validate configuration at startup. Provide `.env.example` with every variable explained.
- Structured logs with request and trace IDs, no document content by default. Optional admin-only diagnostics for queue depth, stage latency and errors inside Settings.
- Backup covers database and uploaded files consistently; test a restore into a clean environment.
- Document offline operation after images, packages and models have been downloaded.

---

## 14. EXECUTION PHASES AND GATES

Each phase ends with passing checks, evidence in `docs/TASKS.md` and a commit.

1. **Inspect and design.** Architecture, schema, API contracts, threat model, ADRs.
2. **Prove the risks first.** Spikes for BM25 extension with filtering, pgvector filtered recall, Ollama reranker scoring, verifier quality and latency on this hardware. Do not build around an unproven assumption.
3. **Foundation.** Compose, migrations, auth, RBAC, logging, errors, CI.
4. **Ingestion.** Real files to indexed chunks with correct offsets and highlights.
5. **Retrieval and evaluation harness.** Ablations before UI polish.
6. **Generation, citations, verification, abstention.**
7. **Conflict detection and review.**
8. **NL-to-SQL with all security layers.**
9. **Frontend.** Chat workspace, evidence drawer, library, settings, then 3D.
10. **Hardening.** Security, load, failure recovery, accessibility.
11. **Release.** Clean-clone deployment, backup/restore, documentation.

Build thin end-to-end slices early; do not leave integration until the end.

---

## 15. TESTING

- **Backend:** pytest for unit and integration tests against real PostgreSQL and extensions.
- **API:** contract, validation, auth, tenancy, SSE ordering, cancellation and reconnect.
- **AI:** real-Ollama tests asserting schema validity, citation integrity, abstention and conflict behavior, with tolerance for wording variation.
- **Frontend:** type check, lint, component tests, accessibility checks.
- **End to end:** Playwright flow: first-run setup → upload → processing → ask → stream → open citation → see conflict → follow-up → data question → restart services → history persists.
- **Failure injection:** Ollama stopped, model missing, context overflow, worker killed mid-job, database restart, corrupt file, full queue.
- **Security:** section 8 suite, injection corpus, upload attacks, XSS, CSRF, cross-tenant access.

Use Antigravity's browser tooling to inspect the running UI at desktop and mobile widths, check console errors, and capture screenshots into the walkthrough. Fix what you find.

---

## 16. SELF-REVIEW BEFORE COMPLETION

Search the codebase for `TODO`, `FIXME`, `mock`, `fake`, `placeholder`, `lorem`, hardcoded answers and metric literals. Click every control. Confirm each feature in the UI reaches a real endpoint and persisted data. Run a separate review pass focused on tenant leakage, SQL bypass, unsupported citations and claims in the README that no report supports.

---

## 17. DELIVERABLES

Complete frontend and backend source; migrations; Ollama configuration and model install scripts; Compose and production builds; `.env.example`; OpenAPI documentation; automated tests; evaluation datasets, runners and raw reports; `README.md`; `docs/ARCHITECTURE.md`, `SECURITY.md`, `THREAT_MODEL.md`, `EVALUATION.md`, `DEPLOYMENT.md`, `OPERATIONS.md`, ADRs; and `docs/IMPLEMENTATION_STATUS.md`.

---

## 18. ACCEPTANCE CRITERIA

The project is complete only when all of these are demonstrated:

- [ ] A clean clone starts using only the documented steps.
- [ ] Real documents are ingested, searchable and persistent across restarts.
- [ ] Ollama performs all inference, with no external inference traffic. Prove it by running the query flow with outbound network blocked.
- [ ] BM25, vector search, RRF and Ollama reranking are each real, traceable and measured by ablation.
- [ ] Every citation opens the correct passage in the correct version.
- [ ] Unanswerable questions lead to abstention.
- [ ] Conflict detection finds seeded conflicts and distinguishes supersession and exceptions, with measured precision and recall.
- [ ] The 12 core SQL security tests and database-layer bypass tests pass.
- [ ] Cross-workspace isolation tests pass.
- [ ] The UI is chat-first, responsive and accessible; 3D uses real answer data and has fallbacks.
- [ ] All automated tests and production builds pass.
- [ ] Evaluation and latency reports exist with actual values, shown against targets.
- [ ] Backup and restore have been executed successfully.

`docs/IMPLEMENTATION_STATUS.md` must mark every item `VERIFIED` (with command and output location), `FAILED` or `BLOCKED` (with exact reason and remedy). Never label the project production-ready while a required item is not verified.

**Begin now with section 0, then proceed through the phases without waiting for approval.** Stop only for a destructive action or a blocker that cannot be worked around, and continue all independent work while documenting it.

