"""Full hybrid retrieval pipeline:
Intent classification -> query rewrite & decomposition -> concurrent BM25 + HNSW ->
RRF fusion -> Ollama reranking -> dedup & diversity & parent expansion ->
evidence sufficiency gate (with 1 reformulation retry) -> retrieval trace persistence.
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.interfaces import ChatMessage, RetrievedCandidate
from app.core.logging import get_logger
from app.db.models import (
    Dataset,
    Workspace,
)
from app.db.models import RetrievalCandidate as RetrievalCandidateORM
from app.db.models import RetrievalTrace as RetrievalTraceORM
from app.db.session import get_session_factory
from app.inference.ollama_gateway import count_tokens, get_ollama_gateway
from app.retrieval.cache import (
    embedding_cache,
    normalize_query,
    permission_scope_hash,
    retrieval_cache,
)
from app.retrieval.indexes import PgBm25LexicalIndex, PgVectorHnswIndex

logger = get_logger(__name__)


@dataclass(slots=True)
class QueryPlan:
    route: str  # document | data | both | clarification
    rewritten_query: str
    sub_queries: list[str]
    clarification_prompt: str | None = None


@dataclass(slots=True)
class RetrievalOutcome:
    query_text: str
    rewritten_query: str
    sub_queries: list[str]
    candidates: list[RetrievedCandidate]  # Full ranked list (for trace & constellation)
    selected_evidence: list[RetrievedCandidate]  # Final budgeted context chunks
    embed_ms: float
    bm25_ms: float
    vector_ms: float
    rrf_ms: float
    first_stage_ms: float
    rerank_ms: float
    rerank_method: str
    reranked: bool
    sufficiency_score: float
    abstained: bool
    abstention_reason: str | None = None
    reformulated: bool = False
    cache_hit: bool = False
    rrf_k: int = 60


def fuse_rrf(
    bm25_lists: list[list[RetrievedCandidate]],
    vector_lists: list[list[RetrievedCandidate]],
    *,
    k: int = 60,
) -> list[RetrievedCandidate]:
    """Reciprocal Rank Fusion: score(d) = sum_i 1 / (k + rank_i(d))."""
    by_id: dict[uuid.UUID, RetrievedCandidate] = {}

    for lst in bm25_lists:
        for rank, cand in enumerate(lst, start=1):
            existing = by_id.get(cand.chunk_id)
            if existing is None:
                cand.rrf_score = 1.0 / (k + rank)
                cand.bm25_rank = rank
                by_id[cand.chunk_id] = cand
            else:
                existing.rrf_score += 1.0 / (k + rank)
                if existing.bm25_rank is None or rank < existing.bm25_rank:
                    existing.bm25_rank = rank
                    existing.bm25_score = cand.bm25_score

    for lst in vector_lists:
        for rank, cand in enumerate(lst, start=1):
            existing = by_id.get(cand.chunk_id)
            if existing is None:
                cand.rrf_score = 1.0 / (k + rank)
                cand.vector_rank = rank
                by_id[cand.chunk_id] = cand
            else:
                existing.rrf_score += 1.0 / (k + rank)
                if existing.vector_rank is None or rank < existing.vector_rank:
                    existing.vector_rank = rank
                    existing.vector_score = cand.vector_score

    return sorted(by_id.values(), key=lambda c: c.rrf_score, reverse=True)


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", text.lower()))


def deduplicate_and_budget(
    candidates: list[RetrievedCandidate],
    *,
    max_per_doc: int = 4,
    max_chunks: int = 8,
    token_budget: int = 3500,
    is_single_doc_scoped: bool = False,
) -> list[RetrievedCandidate]:
    """Remove near-duplicates, enforce source diversity, expand to parent sections within budget."""
    selected: list[RetrievedCandidate] = []
    seen_sets: list[set[str]] = []
    doc_counts: dict[uuid.UUID, int] = {}
    used_tokens = 0
    per_doc_cap = max_chunks if is_single_doc_scoped else max_per_doc

    for cand in candidates:
        if len(selected) >= max_chunks:
            break
        if doc_counts.get(cand.document_id, 0) >= per_doc_cap:
            continue
        tset = _token_set(cand.content)
        is_dup = False
        for prev_set in seen_sets:
            if not tset or not prev_set:
                continue
            jaccard = len(tset & prev_set) / max(1, len(tset | prev_set))
            if jaccard >= 0.82:
                is_dup = True
                break
        if is_dup:
            continue

        # Decide whether to include parent section text or chunk text based on token budget
        text_for_budget = cand.parent_content if (cand.parent_content and len(cand.parent_content) <= len(cand.content) * 2.5) else cand.content
        toks = count_tokens(text_for_budget)
        if used_tokens + toks > token_budget:
            toks = count_tokens(cand.content)
            if used_tokens + toks > token_budget and selected:
                continue
            # Clear parent_content on copy if too big for budget
            cand.parent_content = None

        used_tokens += toks
        selected.append(cand)
        seen_sets.append(tset)
        doc_counts[cand.document_id] = doc_counts.get(cand.document_id, 0) + 1

    return selected


async def plan_query(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    question: str,
    history: list[dict[str, str]],
    route_override: str | None = None,
    has_documents: bool = True,
) -> QueryPlan:
    """Classify intent, rewrite follow-up into standalone query, and decompose multi-part queries (<=4)."""
    # Check whether workspace has any structured datasets
    ds_rows = list(
        (
            await db.execute(
                select(Dataset.name, Dataset.description).where(
                    Dataset.workspace_id == workspace_id, Dataset.status == "ready"
                )
            )
        ).all()
    )
    has_datasets = len(ds_rows) > 0

    # Fast deterministic path for straightforward single-turn doc questions when no datasets exist
    if not history and not has_datasets and route_override in (None, "document"):
        # Check for obvious multi-part conjunctions
        parts = [p.strip() for p in re.split(r"\?\s+(?=[A-Z])", question.strip()) if p.strip()]
        sub_qs = [p if p.endswith("?") else p + "?" for p in parts[:4]] if len(parts) > 1 else [question.strip()]
        return QueryPlan(route="document", rewritten_query=question.strip(), sub_queries=sub_qs)

    gateway = get_ollama_gateway()
    settings = get_settings()
    ds_desc = ", ".join(f"{name} ({desc or 'tabular dataset'})" for name, desc in ds_rows) or "None"
    hist_text = "\n".join(f"{m['role']}: {m['content'][:300]}" for m in history[-6:])

    schema = {
        "type": "object",
        "properties": {
            "route": {"type": "string", "enum": ["document", "data", "both", "clarification"]},
            "rewritten_query": {"type": "string"},
            "sub_queries": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
            "clarification_prompt": {"type": "string"},
        },
        "required": ["route", "rewritten_query", "sub_queries"],
    }
    messages = [
        ChatMessage(
            role="system",
            content=(
                "You route enterprise questions and rewrite follow-ups into standalone search queries.\n"
                f"Available structured SQL datasets: {ds_desc}\n"
                f"Workspace has policy/text documents: {has_documents}\n"
                "Rules:\n"
                "- Choose 'data' ONLY when the user asks to aggregate, count, filter, average, sum, or query rows in the listed structured datasets.\n"
                "- Choose 'both' if the user needs both policy rules from documents AND numbers from datasets.\n"
                "- Choose 'clarification' only if the question is completely ambiguous even with history.\n"
                "- Otherwise choose 'document'.\n"
                "- Rewrite pronouns/follow-ups using conversation history so `rewritten_query` is completely standalone.\n"
                "- Split genuinely multi-part questions into at most 4 concise `sub_queries`; otherwise put `[rewritten_query]`."
            ),
        ),
        ChatMessage(
            role="user",
            content=f"Conversation history:\n{hist_text or '(none)'}\n\nLatest user message:\n{question}",
        ),
    ]
    try:
        res = await gateway.generate_structured(
            messages, schema, model=settings.default_chat_model, num_ctx=4096, temperature=0.0
        )
        route = route_override or str(res.get("route", "document"))
        if route in {"data", "both"} and not has_datasets:
            route = "document"
        rewritten = str(res.get("rewritten_query") or question).strip() or question.strip()
        subs = [str(s).strip() for s in (res.get("sub_queries") or []) if str(s).strip()][:4]
        if not subs:
            subs = [rewritten]
        return QueryPlan(
            route=route,
            rewritten_query=rewritten,
            sub_queries=subs,
            clarification_prompt=str(res.get("clarification_prompt") or "") or None,
        )
    except Exception as exc:
        logger.warning("query_plan_fallback", error=str(exc))
        return QueryPlan(
            route=route_override or "document",
            rewritten_query=question.strip(),
            sub_queries=[question.strip()],
        )


async def _run_first_stage_for_queries(
    *,
    workspace_id: UUID,
    permitted_doc_ids: list[UUID],
    scoped_doc_ids: list[UUID] | None,
    sub_queries: list[str],
    index_version: int,
    embedding_model: str,
    embedding_digest: str,
    use_cache: bool = True,
    mode: str = "hybrid",  # bm25_only | vector_only | hybrid
) -> tuple[list[RetrievedCandidate], float, float, float, float, float]:
    """Run query embedding + concurrent BM25 and vector HNSW search + RRF fusion.

    Measures exact server-side timings for embed, bm25, vector, rrf, and total first-stage latency.
    """
    settings = get_settings()
    gateway = get_ollama_gateway()
    factory = get_session_factory()

    t_stage_start = time.perf_counter()

    # 1. Query embeddings (using permission-independent normalized query cache when enabled)
    t_emb0 = time.perf_counter()
    query_vectors: list[list[float]] = []
    if mode in {"vector_only", "hybrid"}:
        missing_indices: list[int] = []
        missing_texts: list[str] = []
        for idx, sq in enumerate(sub_queries):
            ekey = f"{embedding_model}:{embedding_digest}:{normalize_query(sq)}"
            cached_vec = embedding_cache.get(ekey) if use_cache else None
            if cached_vec is not None:
                query_vectors.append(cached_vec)
            else:
                query_vectors.append([])
                missing_indices.append(idx)
                missing_texts.append(sq)
        if missing_texts:
            new_vecs = await gateway.embed_texts(missing_texts, model=embedding_model)
            for idx, sq, vec in zip(missing_indices, missing_texts, new_vecs, strict=True):
                query_vectors[idx] = vec
                if use_cache:
                    ekey = f"{embedding_model}:{embedding_digest}:{normalize_query(sq)}"
                    embedding_cache.set(ekey, vec)
    embed_ms = (time.perf_counter() - t_emb0) * 1000.0

    # 2. Run BM25 and Vector HNSW concurrently on separate async sessions
    bm25_lists: list[list[RetrievedCandidate]] = []
    vector_lists: list[list[RetrievedCandidate]] = []
    bm25_ms = 0.0
    vector_ms = 0.0

    async def _do_bm25() -> None:
        nonlocal bm25_ms
        if mode not in {"bm25_only", "hybrid"}:
            return
        t0 = time.perf_counter()
        async with factory() as s_bm25:
            lex = PgBm25LexicalIndex(s_bm25)
            for sq in sub_queries:
                bm25_lists.append(
                    await lex.search_bm25(
                        sq,
                        workspace_id=workspace_id,
                        permitted_doc_ids=permitted_doc_ids,
                        document_ids=scoped_doc_ids,
                        limit=settings.bm25_top_k,
                    )
                )
        bm25_ms = (time.perf_counter() - t0) * 1000.0

    async def _do_vector() -> None:
        nonlocal vector_ms
        if mode not in {"vector_only", "hybrid"}:
            return
        t0 = time.perf_counter()
        async with factory() as s_vec:
            vec_idx = PgVectorHnswIndex(s_vec)
            for qvec in query_vectors:
                vector_lists.append(
                    await vec_idx.search_vector(
                        qvec,
                        workspace_id=workspace_id,
                        permitted_doc_ids=permitted_doc_ids,
                        index_version=index_version,
                        document_ids=scoped_doc_ids,
                        limit=settings.vector_top_k,
                    )
                )
        vector_ms = (time.perf_counter() - t0) * 1000.0

    await asyncio.gather(_do_bm25(), _do_vector())

    # 3. Reciprocal Rank Fusion
    t_rrf0 = time.perf_counter()
    fused = fuse_rrf(bm25_lists, vector_lists, k=settings.rrf_k)
    rrf_ms = (time.perf_counter() - t_rrf0) * 1000.0
    first_stage_ms = (time.perf_counter() - t_stage_start) * 1000.0

    return fused, embed_ms, bm25_ms, vector_ms, rrf_ms, first_stage_ms


async def retrieve_evidence(
    db: AsyncSession,
    *,
    workspace: Workspace,
    query_text: str,
    rewritten_query: str,
    sub_queries: list[str],
    permitted_doc_ids: list[UUID],
    scoped_doc_ids: list[UUID] | None = None,
    enable_rerank: bool = True,
    use_cache: bool = True,
    mode: str = "hybrid",
    allow_reformulation: bool = True,
    reranker_model: str | None = None,
) -> RetrievalOutcome:
    """Execute full hybrid retrieval with reranking, sufficiency gating, and permission-scoped caching."""
    settings = get_settings()
    gateway = get_ollama_gateway()

    if not permitted_doc_ids:
        return RetrievalOutcome(
            query_text=query_text,
            rewritten_query=rewritten_query,
            sub_queries=sub_queries,
            candidates=[],
            selected_evidence=[],
            embed_ms=0.0,
            bm25_ms=0.0,
            vector_ms=0.0,
            rrf_ms=0.0,
            first_stage_ms=0.0,
            rerank_ms=0.0,
            rerank_method="none",
            reranked=False,
            sufficiency_score=0.0,
            abstained=True,
            abstention_reason="No indexed documents are available in your permitted workspace scope.",
        )

    embed_model = workspace.active_embedding_model or settings.default_embedding_model
    embed_digest = workspace.active_embedding_digest or await gateway.get_model_digest(embed_model)
    perm_hash = permission_scope_hash(workspace.id, permitted_doc_ids, scoped_doc_ids)
    cache_key = (
        f"{workspace.id}:{workspace.active_index_version}:{workspace.corpus_revision}:"
        f"{embed_digest}:{mode}:{enable_rerank}:{perm_hash}:{normalize_query(rewritten_query)}"
    )

    if use_cache:
        cached = retrieval_cache.get(cache_key)
        if cached is not None:
            cached_copy = RetrievalOutcome(
                query_text=query_text,
                rewritten_query=cached.rewritten_query,
                sub_queries=list(cached.sub_queries),
                candidates=list(cached.candidates),
                selected_evidence=list(cached.selected_evidence),
                embed_ms=0.0,
                bm25_ms=0.0,
                vector_ms=0.0,
                rrf_ms=0.0,
                first_stage_ms=0.0,
                rerank_ms=0.0,
                rerank_method=cached.rerank_method,
                reranked=cached.reranked,
                sufficiency_score=cached.sufficiency_score,
                abstained=cached.abstained,
                abstention_reason=cached.abstention_reason,
                reformulated=cached.reformulated,
                cache_hit=True,
                rrf_k=cached.rrf_k,
            )
            return cached_copy

    async def _run_pass(active_query: str, active_subs: list[str]) -> tuple[
        list[RetrievedCandidate], float, float, float, float, float, float, str, bool
    ]:
        fused, e_ms, b_ms, v_ms, r_ms, fs_ms = await _run_first_stage_for_queries(
            workspace_id=workspace.id,
            permitted_doc_ids=permitted_doc_ids,
            scoped_doc_ids=scoped_doc_ids,
            sub_queries=active_subs,
            index_version=workspace.active_index_version,
            embedding_model=embed_model,
            embedding_digest=embed_digest,
            use_cache=use_cache,
            mode=mode,
        )

        rerank_ms = 0.0
        rerank_method = "rrf_fallback"
        reranked = False

        if enable_rerank and fused:
            top_slice = fused[: settings.rerank_top_k]
            rest = fused[settings.rerank_top_k :]
            t_rr0 = time.perf_counter()
            rr_results = await gateway.rerank(
                active_query,
                [c.embedded_text if hasattr(c, "embedded_text") else f"{c.document_title} | {c.heading_path}\n{c.content}" for c in top_slice],
                model=reranker_model or settings.default_reranker_model,
            )
            rerank_ms = (time.perf_counter() - t_rr0) * 1000.0
            if rr_results:
                rerank_method = rr_results[0].method
                reranked = rr_results[0].reranked
                if reranked:
                    reordered: list[RetrievedCandidate] = []
                    for r in rr_results:
                        cand = top_slice[r.index]
                        cand.rerank_score = r.score
                        cand.reranked = True
                        reordered.append(cand)
                    fused = reordered + rest
        return fused, e_ms, b_ms, v_ms, r_ms, fs_ms, rerank_ms, rerank_method, reranked

    fused, e_ms, b_ms, v_ms, r_ms, fs_ms, rr_ms, rr_method, reranked = await _run_pass(rewritten_query, sub_queries)

    def _compute_sufficiency(cands: list[RetrievedCandidate], was_reranked: bool) -> float:
        if not cands:
            return 0.0
        if was_reranked and cands[0].rerank_score is not None:
            return float(cands[0].rerank_score)
        # Fallback sufficiency estimate from vector similarity + BM25 presence
        top_vec = max((c.vector_score or 0.0) for c in cands[:3])
        has_bm25 = any(c.bm25_rank is not None and c.bm25_rank <= 5 for c in cands[:3])
        return min(1.0, top_vec * (1.15 if has_bm25 else 0.9))

    suff_score = _compute_sufficiency(fused, reranked)
    reformulated = False

    # Allow 1 query reformulation retry if below evidence sufficiency threshold
    if allow_reformulation and suff_score < settings.sufficiency_min_score:
        try:
            schema = {
                "type": "object",
                "properties": {"reformulated_query": {"type": "string"}},
                "required": ["reformulated_query"],
            }
            ref_res = await gateway.generate_structured(
                [
                    ChatMessage(
                        role="system",
                        content="Rewrite the search query using broader or alternate terminology to find relevant policy or handbook passages. Return JSON.",
                    ),
                    ChatMessage(role="user", content=f"Original query: {rewritten_query}"),
                ],
                schema,
                model=settings.default_chat_model,
                num_ctx=settings.default_num_ctx,
                temperature=0.0,
            )
            alt_q = str(ref_res.get("reformulated_query", "")).strip()
            if alt_q and normalize_query(alt_q) != normalize_query(rewritten_query):
                reformulated = True
                fused2, e2, b2, v2, r2, fs2, rr2, rr_m2, reranked2 = await _run_pass(alt_q, [alt_q])
                suff2 = _compute_sufficiency(fused2, reranked2)
                if suff2 > suff_score:
                    fused, e_ms, b_ms, v_ms, r_ms, fs_ms, rr_ms, rr_method, reranked, suff_score = (
                        fused2, e2, b2, v2, r2, fs2, rr2, rr_m2, reranked2, suff2
                    )
                    rewritten_query = alt_q
        except Exception:
            pass

    selected = deduplicate_and_budget(
        fused,
        max_chunks=settings.final_evidence_k,
        token_budget=settings.evidence_token_budget,
        is_single_doc_scoped=bool(scoped_doc_ids and len(scoped_doc_ids) == 1),
    )

    abstained = (not selected) or (suff_score < settings.sufficiency_min_score)
    abstention_reason = None
    if abstained:
        abstention_reason = (
            "The retrieved passages do not provide sufficient evidence to answer this question "
            f"(evidence sufficiency score {suff_score:.2f} below threshold {settings.sufficiency_min_score:.2f})."
        )

    outcome = RetrievalOutcome(
        query_text=query_text,
        rewritten_query=rewritten_query,
        sub_queries=sub_queries,
        candidates=fused[:30],
        selected_evidence=selected,
        embed_ms=round(e_ms, 2),
        bm25_ms=round(b_ms, 2),
        vector_ms=round(v_ms, 2),
        rrf_ms=round(r_ms, 2),
        first_stage_ms=round(fs_ms, 2),
        rerank_ms=round(rr_ms, 2),
        rerank_method=rr_method,
        reranked=reranked,
        sufficiency_score=round(suff_score, 4),
        abstained=abstained,
        abstention_reason=abstention_reason,
        reformulated=reformulated,
        cache_hit=False,
        rrf_k=settings.rrf_k,
    )
    if use_cache:
        retrieval_cache.set(cache_key, outcome)
    return outcome


async def persist_retrieval_trace(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    message_id: UUID,
    outcome: RetrievalOutcome,
) -> RetrievalTraceORM:
    trace = RetrievalTraceORM(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        message_id=message_id,
        query_text=outcome.query_text,
        rewritten_query=outcome.rewritten_query,
        sub_queries_json=outcome.sub_queries,
        rrf_k=outcome.rrf_k,
        embed_ms=outcome.embed_ms,
        bm25_ms=outcome.bm25_ms,
        vector_ms=outcome.vector_ms,
        rrf_ms=outcome.rrf_ms,
        first_stage_ms=outcome.first_stage_ms,
        rerank_ms=outcome.rerank_ms,
        rerank_method=outcome.rerank_method,
        reranked=outcome.reranked,
        sufficiency_score=outcome.sufficiency_score,
        abstained=outcome.abstained,
        reformulated=outcome.reformulated,
        cache_hit=outcome.cache_hit,
    )
    db.add(trace)
    await db.flush()

    selected_ids = {c.chunk_id for c in outcome.selected_evidence}
    for idx, cand in enumerate(outcome.candidates, start=1):
        db.add(
            RetrievalCandidateORM(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                trace_id=trace.id,
                chunk_id=cand.chunk_id,
                document_id=cand.document_id,
                document_version_id=cand.document_version_id,
                bm25_rank=cand.bm25_rank,
                bm25_score=cand.bm25_score,
                vector_rank=cand.vector_rank,
                vector_score=cand.vector_score,
                rrf_score=cand.rrf_score,
                rerank_score=cand.rerank_score,
                final_rank=idx,
                included_in_context=cand.chunk_id in selected_ids,
            )
        )
    await db.flush()
    return trace
