"""Ranking and evidence metrics with explicit denominators and zero-case handling."""

from __future__ import annotations

from math import log2
from statistics import mean


def retrieval_scores(ranked: list[str], relevant: set[str], k: int) -> dict[str, float]:
    if k < 1 or not relevant:
        raise ValueError("Evaluation requires positive K and at least one relevant document.")
    unique = list(dict.fromkeys(ranked))[:k]
    hits = [int(document_id in relevant) for document_id in unique]
    dcg = sum(hit / log2(index + 2) for index, hit in enumerate(hits))
    ideal = sum(1 / log2(index + 2) for index in range(min(len(relevant), k)))
    first = next((index for index, hit in enumerate(hits, 1) if hit), None)
    return {
        "precision_at_k": sum(hits) / k,
        "recall_at_k": sum(hits) / len(relevant),
        "mrr": 1 / first if first else 0.0,
        "ndcg": dcg / ideal,
        "context_relevance": sum(hits) / len(unique) if unique else 0.0,
    }


def average(rows: list[dict[str, float]], keys: tuple[str, ...]) -> dict[str, float]:
    return {key: mean(row[key] for row in rows) if rows else 0.0 for key in keys}
