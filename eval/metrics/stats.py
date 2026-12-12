"""Statistical evaluation metrics and 95% Wilson/bootstrap confidence intervals."""
from __future__ import annotations

import math
from typing import Sequence


def wilson_ci_95(successes: int, total: int) -> tuple[float, float, float]:
    """Return (rate, lower_95, upper_95) using Wilson score interval."""
    if total <= 0:
        return 0.0, 0.0, 0.0
    z = 1.959963984540054
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return round(p, 4), round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def recall_at_k(retrieved_ids: Sequence[str], gold_ids: set[str], k: int) -> float:
    if not gold_ids:
        return 0.0
    top_k = set(retrieved_ids[:k])
    return len(top_k & gold_ids) / len(gold_ids)


def mrr_score(retrieved_ids: Sequence[str], gold_ids: set[str]) -> float:
    for rank, rid in enumerate(retrieved_ids, start=1):
        if rid in gold_ids:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved_ids: Sequence[str], gold_ids: set[str], k: int = 10) -> float:
    if not gold_ids:
        return 0.0
    dcg = 0.0
    seen: set[str] = set()
    rank = 0
    for rid in retrieved_ids:
        if rid in seen:
            continue
        seen.add(rid)
        rank += 1
        if rank > k:
            break
        if rid in gold_ids:
            dcg += 1.0 / math.log2(rank + 1)
    ideal_hits = min(len(gold_ids), k)
    idcg = sum(1.0 / math.log2(r + 1) for r in range(1, ideal_hits + 1))
    return (dcg / idcg) if idcg > 0 else 0.0


def cohens_kappa(labels_a: Sequence[str], labels_b: Sequence[str]) -> float:
    if not labels_a or len(labels_a) != len(labels_b):
        return 0.0
    n = len(labels_a)
    cats = sorted(set(labels_a) | set(labels_b))
    agree = sum(1 for a, b in zip(labels_a, labels_b, strict=True) if a == b)
    p_o = agree / n
    p_e = sum((labels_a.count(c) / n) * (labels_b.count(c) / n) for c in cats)
    if abs(1.0 - p_e) < 1e-9:
        return 1.0
    return round((p_o - p_e) / (1.0 - p_e), 4)

