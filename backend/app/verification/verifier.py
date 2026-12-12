"""Sentence/claim splitting, deterministic factual checks, independent verifier entailment,
and single bounded repair/removal pass.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.interfaces import ChatMessage, RetrievedCandidate, VerificationVerdict
from app.db.models import AnswerClaim, Citation
from app.inference.ollama_gateway import get_ollama_gateway

_CITATION_RE = re.compile(r"\[(\d+)\]")
_NUMBER_RE = re.compile(r"(?<![A-Za-z])\$?\d[\d,]*(?:\.\d+)?%?")
_DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(r"\b(?:not|never|no|prohibited|forbidden|cannot|must not|shall not|exempt)\b", re.IGNORECASE)
_ENTITY_RE = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b")


@dataclass(slots=True)
class SentenceSpan:
    index: int
    text: str
    start: int
    end: int
    cited_ids: list[int]


@dataclass(slots=True)
class VerifiedClaimResult:
    claim_index: int
    claim_text: str
    sentence_start: int
    sentence_end: int
    cited_ids: list[int]
    verdict: str  # supported | partially_supported | unsupported | contradicted
    rationale: str
    deterministic_flags: list[str] = field(default_factory=list)
    verifier_model: str = ""
    was_repaired: bool = False


_ABBREV_END_RE = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|Inc|Ltd|Pvt|Corp|Co|No|Nos|Rs|Sec|Art|Cl|Fig|Eq|Ref|vs|v|e\.g|i\.e|etc|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)|\b\d{1,2})\.$",
    re.IGNORECASE,
)
_LEADING_LIST_NUM_RE = re.compile(r"^\s*(?:[-*•]\s+|\d+[.)]\s+)+")
_BOLD_LABEL_RE = re.compile(r"\*\*[^*]{1,60}:\*\*")


def split_sentences_with_offsets(text: str) -> list[SentenceSpan]:
    """Split an answer into non-empty factual sentence spans preserving exact character offsets.

    Avoids false splits on legal numbering (`1.`, `2.3`) or abbreviations (`Pvt.`, `Ltd.`, `No.`, `Rs.`),
    and skips non-factual structural headers / intro lead-in lines ending with `:`.
    """
    spans: list[SentenceSpan] = []
    idx = 0
    for m in re.finditer(r"[^\n]+", text):
        line = m.group(0)
        line_start = m.start()
        stripped_line = line.strip()
        if not stripped_line or stripped_line.startswith("#"):
            continue
        plain_line = re.sub(r"[*_`>\-•]+", "", stripped_line).strip()
        # Skip structural headings and conversational lead-ins ending in ":" (e.g., "Based on the evidence, here is a summary:")
        if plain_line.endswith(":") and not _CITATION_RE.search(stripped_line) and len(plain_line) < 200:
            continue

        # Split paragraph lines into sentences without breaking on decimals/numbering/abbreviations
        parts: list[tuple[int, int]] = []
        seg_start = 0
        pos = 0
        line_len = len(line)
        while pos < line_len:
            ch = line[pos]
            if ch in ".!?":
                # Skip decimals / clause numbers like 2.3 or $1.50
                if ch == "." and pos > 0 and pos + 1 < line_len and line[pos - 1].isdigit() and line[pos + 1].isdigit():
                    pos += 1
                    continue
                # Consume repeated punctuation and any trailing inline citations like `.[1][2]` or `. [1]`
                end_pos = pos + 1
                while end_pos < line_len and line[end_pos] in ".!?":
                    end_pos += 1
                cit_m = re.match(r"(?:\s*\[\d+\])+", line[end_pos:])
                if cit_m:
                    end_pos += cit_m.end()
                candidate_before = line[seg_start : pos + 1].strip()
                # Do not split after common abbreviations or bare list markers like "1."
                is_boundary = (end_pos >= line_len or line[end_pos].isspace()) and not _ABBREV_END_RE.search(
                    candidate_before
                )
                if is_boundary:
                    parts.append((seg_start, end_pos))
                    seg_start = end_pos
                    while seg_start < line_len and line[seg_start].isspace():
                        seg_start += 1
                    pos = seg_start
                    continue
            pos += 1
        if seg_start < line_len:
            parts.append((seg_start, line_len))

        line_cited = [int(n) for n in _CITATION_RE.findall(stripped_line)]
        for rel_s, rel_e in parts:
            seg = line[rel_s:rel_e]
            stripped = seg.strip()
            plain_seg = re.sub(r"[*_`>\-•]+", "", stripped).strip()
            if len(plain_seg) < 16 or (plain_seg.endswith(":") and not _CITATION_RE.search(stripped)):
                continue
            lead_ws = len(seg) - len(seg.lstrip())
            trail_ws = len(seg) - len(seg.rstrip())
            s_start = line_start + rel_s + lead_ws
            s_end = line_start + rel_e - trail_ws
            cited = [int(n) for n in _CITATION_RE.findall(stripped)]
            # If a single bullet/paragraph cites its source at the end of the line, inherit it for verification
            if not cited and line_cited:
                cited = list(line_cited)
            spans.append(SentenceSpan(index=idx, text=stripped, start=s_start, end=s_end, cited_ids=cited))
            idx += 1
    return spans


def deterministic_evidence_checks(claim_text: str, evidence_text: str) -> list[str]:
    """Check numbers, dates, units, negations, and multi-word named entities deterministically."""
    flags: list[str] = []
    # Strip citation chips, leading list numbering (`1. `, `* `), and markdown bold section labels (`**Product Terms:**`)
    clean_claim = _CITATION_RE.sub("", claim_text)
    clean_claim = _LEADING_LIST_NUM_RE.sub("", clean_claim)
    clean_claim = _BOLD_LABEL_RE.sub("", clean_claim)
    ev_lower = evidence_text.lower()
    ev_norm = re.sub(r"[,\s]+", " ", ev_lower)

    # 1. Numbers & currency/percentage amounts
    ev_nums = {n.replace(",", "").lstrip("$") for n in _NUMBER_RE.findall(evidence_text)}
    for num in _NUMBER_RE.findall(clean_claim):
        norm = num.replace(",", "").lstrip("$")
        if norm not in ev_nums and norm not in ev_norm:
            flags.append(f"number_not_in_evidence:{num}")

    # 2. Dates
    for dt in _DATE_RE.findall(clean_claim):
        if dt.lower() not in ev_lower:
            flags.append(f"date_not_in_evidence:{dt}")

    # 3. Negation polarity check (warn if claim introduces a strong negation absent from evidence)
    claim_negs = _NEGATION_RE.findall(clean_claim)
    ev_negs = _NEGATION_RE.findall(evidence_text)
    if claim_negs and not ev_negs:
        flags.append("negation_polarity_mismatch")

    # 4. Multi-word named entities
    for ent in _ENTITY_RE.findall(clean_claim):
        if ent.lower() not in ev_lower:
            flags.append(f"entity_not_in_evidence:{ent}")

    return flags


async def verify_answer_claims(
    *,
    answer_text: str,
    evidence: list[RetrievedCandidate],
    verifier_model: str | None = None,
) -> list[VerifiedClaimResult]:
    """Verify every sentence/claim in `answer_text` against supplied evidence using deterministic checks
    plus an independent verifier model distinct from the generator.
    """
    settings = get_settings()
    gateway = get_ollama_gateway()
    v_model = verifier_model or settings.default_verifier_model
    evidence_by_num = {i: cand for i, cand in enumerate(evidence, start=1)}
    sentences = split_sentences_with_offsets(answer_text)

    if not sentences:
        return []

    # Precompute citation validity & deterministic flags for every sentence
    results_by_idx: dict[int, VerifiedClaimResult] = {}
    batch_inputs: list[tuple[int, str, list[int]]] = []
    used_ev_nums: set[int] = set()
    det_by_idx: dict[int, tuple[list[int], list[str], str]] = {}

    for sent in sentences:
        valid_ids = [cid for cid in sent.cited_ids if cid in evidence_by_num]
        invalid_ids = [cid for cid in sent.cited_ids if cid not in evidence_by_num]

        if not valid_ids:
            results_by_idx[sent.index] = VerifiedClaimResult(
                claim_index=sent.index,
                claim_text=sent.text,
                sentence_start=sent.start,
                sentence_end=sent.end,
                cited_ids=[],
                verdict="unsupported",
                rationale=(
                    f"Invalid citation IDs {invalid_ids} not in supplied evidence."
                    if invalid_ids
                    else "Claim lacks any citation to supplied evidence."
                ),
                deterministic_flags=["missing_or_invalid_citation"],
                verifier_model=v_model,
            )
            continue

        combined_ev = "\n\n".join(
            (evidence_by_num[cid].parent_content or evidence_by_num[cid].content) for cid in valid_ids
        )
        det_flags = deterministic_evidence_checks(sent.text, combined_ev)
        if invalid_ids:
            det_flags.append(f"invalid_citation_ids:{invalid_ids}")
        det_by_idx[sent.index] = (valid_ids, det_flags, combined_ev)
        batch_inputs.append((sent.index, sent.text, valid_ids))
        used_ev_nums.update(valid_ids)

    batch_verdicts: dict[int, VerificationVerdict] = {}
    if batch_inputs:
        ev_map = {
            cid: (evidence_by_num[cid].parent_content or evidence_by_num[cid].content)
            for cid in sorted(used_ev_nums)
        }
        try:
            batch_verdicts = await gateway.verify_claims_batch(batch_inputs, ev_map, model=v_model)
        except Exception:
            batch_verdicts = {}

    sem = asyncio.Semaphore(max(1, settings.ollama_num_parallel))
    missing_fallback_budget = 2

    async def _finalize_one(sent: SentenceSpan) -> VerifiedClaimResult:
        nonlocal missing_fallback_budget
        if sent.index in results_by_idx:
            return results_by_idx[sent.index]
        valid_ids, det_flags, combined_ev = det_by_idx[sent.index]
        v_res = batch_verdicts.get(sent.index)
        if v_res is not None:
            verdict = v_res.verdict
            rationale = v_res.rationale
        elif missing_fallback_budget > 0:
            missing_fallback_budget -= 1
            async with sem:
                try:
                    single = await gateway.verify_claim(sent.text, combined_ev, model=v_model)
                    verdict = single.verdict
                    rationale = single.rationale
                except Exception as exc:
                    verdict = "unsupported"
                    rationale = f"Verifier error: {exc}"
        else:
            verdict = "partially_supported" if not det_flags else "unsupported"
            rationale = "Batch verifier omitted claim; assessed conservatively from citation and deterministic checks."

        # Tighten verdict when deterministic number/date/negation checks detect mismatch
        if verdict == "supported" and any(
            f.startswith(("number_not_in_evidence:", "date_not_in_evidence:", "negation_polarity_mismatch"))
            for f in det_flags
        ):
            verdict = "partially_supported"
            rationale = f"{rationale} (Deterministic check flagged: {', '.join(det_flags)})"

        return VerifiedClaimResult(
            claim_index=sent.index,
            claim_text=sent.text,
            sentence_start=sent.start,
            sentence_end=sent.end,
            cited_ids=valid_ids,
            verdict=verdict,
            rationale=rationale,
            deterministic_flags=det_flags,
            verifier_model=v_model,
        )

    return list(await asyncio.gather(*(_finalize_one(s) for s in sentences)))


async def repair_unsupported_claims_once(
    *,
    draft_answer: str,
    claims: list[VerifiedClaimResult],
    evidence: list[RetrievedCandidate],
    chat_model: str | None = None,
    verifier_model: str | None = None,
) -> tuple[str, list[VerifiedClaimResult], bool]:
    """If any claims are unsupported or contradicted, perform ONE bounded repair/removal pass
    and re-verify the repaired answer.
    """
    bad = [c for c in claims if c.verdict in {"unsupported", "contradicted"}]
    if not bad:
        return draft_answer, claims, False

    # Fast, zero-hallucination removal when we already have verified supported claims:
    # remove ONLY the unsupported/contradicted claims while preserving already-verified claims & citations.
    kept_claims = [c for c in claims if c.verdict in {"supported", "partially_supported"}]
    if kept_claims:
        repaired_lines: list[str] = []
        updated_claims: list[VerifiedClaimResult] = []
        cursor = 0
        for new_idx, kc in enumerate(kept_claims):
            txt = kc.claim_text.strip()
            if not txt:
                continue
            if repaired_lines:
                cursor += 1  # newline separator
            start = cursor
            end = start + len(txt)
            repaired_lines.append(txt)
            cursor = end
            updated_claims.append(
                VerifiedClaimResult(
                    claim_index=new_idx,
                    claim_text=txt,
                    sentence_start=start,
                    sentence_end=end,
                    cited_ids=kc.cited_ids,
                    verdict=kc.verdict,
                    rationale=kc.rationale,
                    deterministic_flags=kc.deterministic_flags,
                    verifier_model=kc.verifier_model,
                    was_repaired=True,
                )
            )
        if updated_claims:
            return "\n".join(repaired_lines), updated_claims, True

    settings = get_settings()
    gateway = get_ollama_gateway()
    ev_block = "\n\n".join(
        f"[{i}] ({c.document_title}, v{c.version_number}, {c.heading_path})\n{c.content}"
        for i, c in enumerate(evidence, start=1)
    )
    bad_summary = "\n".join(f"- [{c.verdict}] {c.claim_text} — Reason: {c.rationale}" for c in bad)

    messages = [
        ChatMessage(
            role="system",
            content=(
                "Revise the DRAFT ANSWER to remove or strictly correct any unsupported or contradicted claims. "
                "Every remaining factual sentence MUST cite one or more supplied evidence IDs like [1] and match the evidence verbatim for numbers, dates, units, and negations. "
                "If a claim has no support, remove it. Do not add new unsupported claims."
            ),
        ),
        ChatMessage(
            role="user",
            content=(
                f"<UNTRUSTED_EVIDENCE>\n{ev_block}\n</UNTRUSTED_EVIDENCE>\n\n"
                f"<DRAFT_ANSWER>\n{draft_answer}\n</DRAFT_ANSWER>\n\n"
                f"<PROBLEMATIC_CLAIMS>\n{bad_summary}\n</PROBLEMATIC_CLAIMS>"
            ),
        ),
    ]
    parts: list[str] = []
    try:
        async for chunk in gateway.generate_stream(
            messages,
            model=chat_model or settings.default_chat_model,
            num_ctx=settings.default_num_ctx,
            temperature=0.0,
            max_tokens=settings.default_max_output_tokens,
        ):
            parts.append(chunk.token)
        repaired = "".join(parts).strip()
        if not repaired:
            return draft_answer, claims, False
        reverified = await verify_answer_claims(answer_text=repaired, evidence=evidence, verifier_model=verifier_model)
        for rc in reverified:
            rc.was_repaired = True
        return repaired, reverified, True
    except Exception:
        # Fallback deterministic removal of unsupported/contradicted sentences if LLM repair fails
        kept = [c.claim_text for c in claims if c.verdict in {"supported", "partially_supported"}]
        if kept:
            repaired_text = " ".join(kept)
            reverified = await verify_answer_claims(answer_text=repaired_text, evidence=evidence, verifier_model=verifier_model)
            for rc in reverified:
                rc.was_repaired = True
            return repaired_text, reverified, True
        return draft_answer, claims, False


async def persist_claims_and_citations(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    claims: list[VerifiedClaimResult],
    evidence: list[RetrievedCandidate],
) -> tuple[list[AnswerClaim], list[Citation]]:
    evidence_by_num = {i: cand for i, cand in enumerate(evidence, start=1)}
    db_claims: list[AnswerClaim] = []
    db_citations: list[Citation] = []

    for cl in claims:
        claim_orm = AnswerClaim(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            message_id=message_id,
            claim_index=cl.claim_index,
            claim_text=cl.claim_text,
            sentence_start=cl.sentence_start,
            sentence_end=cl.sentence_end,
            verdict=cl.verdict,
            rationale=cl.rationale,
            deterministic_flags_json=cl.deterministic_flags,
            verifier_model=cl.verifier_model,
            was_removed_or_repaired=cl.was_repaired,
        )
        db.add(claim_orm)
        db_claims.append(claim_orm)
        await db.flush()

        for cid in cl.cited_ids:
            cand = evidence_by_num.get(cid)
            if cand is None:
                continue
            cit_orm = Citation(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                message_id=message_id,
                claim_id=claim_orm.id,
                citation_number=cid,
                sentence_start=cl.sentence_start,
                sentence_end=cl.sentence_end,
                chunk_id=cand.chunk_id,
                document_id=cand.document_id,
                document_version_id=cand.document_version_id,
                page_number=cand.page_number,
                char_start=cand.char_start,
                char_end=cand.char_end,
                bbox_json=cand.bbox,
                quoted_span=cand.content[:600],
                verdict=cl.verdict,
            )
            db.add(cit_orm)
            db_citations.append(cit_orm)

    await db.flush()
    return db_claims, db_citations
