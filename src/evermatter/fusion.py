"""Reciprocal Rank Fusion for merging heterogeneous ranker outputs.

RRF is the standard way to combine BM25 + vector rankings without having
to normalize the underlying scores: each ranker votes purely by rank.
Formula: score(d) = sum over rankers r of 1 / (k + rank_r(d)).

k=60 is the conventional default (Cormack, Clarke, Buettcher 2009).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def reciprocal_rank_fusion(
    result_lists: list[list[str]], k: int = 60
) -> list[tuple[str, float]]:
    """Fuse multiple ranked lists of paths into one ranking.

    Each input list is best-first. Duplicates within one list are ignored
    after the first occurrence (only the best rank in that list counts).
    Returns deduplicated `(path, fused_score)` pairs sorted by score desc,
    with path as a deterministic tie-breaker.
    """
    fused: dict[str, float] = {}
    for ranking in result_lists:
        seen: set[str] = set()
        for rank, path in enumerate(ranking, start=1):
            if path in seen:
                continue
            seen.add(path)
            fused[path] = fused.get(path, 0.0) + 1.0 / (k + rank)
    return sorted(fused.items(), key=lambda t: (-t[1], t[0]))


def reciprocal_rank_fusion_weighted(
    result_lists: list[list[str]], weights: list[float], k: int = 60,
    stand_ins: Mapping[str, int] | None = None,
) -> list[tuple[str, float]]:
    """Weighted RRF: each lane votes `weight_i * 1/(k+rank)` instead of `1/(k+rank)`.

    Identical to `reciprocal_rank_fusion` when every weight is 1.0 — the seam
    the intent-adaptive ranker uses to up-weight the lanes that matter for a
    given query class (e.g. graph for relationship queries, bm25/keyword for
    exact lookups) without disturbing the conceptual default. `weights` must be
    the same length as `result_lists`, aligned positionally.

    `stand_ins` gives paths a rank in the first list. A path that the list lacks gets the vote of that rank, and one
    that it holds the vote of the better of the two. The votes of the other paths stay as they are.
    """
    if len(weights) != len(result_lists):
        raise ValueError(
            f"weights ({len(weights)}) must align with result_lists "
            f"({len(result_lists)})"
        )
    fused: dict[str, float] = {}
    for ranking, weight in zip(result_lists, weights, strict=True):
        seen: set[str] = set()
        for rank, path in enumerate(ranking, start=1):
            if path in seen:
                continue
            seen.add(path)
            if stand_ins:
                rank = min(rank, stand_ins.get(path, rank))
            fused[path] = fused.get(path, 0.0) + weight * (1.0 / (k + rank))
        if stand_ins:
            for path, rank in stand_ins.items():
                if path not in seen:
                    fused[path] = fused.get(path, 0.0) + weight * (1.0 / (k + rank))
            stand_ins = None  # only the first list
    return sorted(fused.items(), key=lambda t: (-t[1], t[0]))


def reciprocal_rank_fusion_scored(
    result_lists: list[list[tuple[Any, float]]], k: int = 60
) -> list[tuple[Any, float]]:
    """RRF over best-first `(key, score)` lists, where equal scores share the better rank.

    Competition ranking gives equal evidence an equal vote, so two keys that every
    list scores alike always fuse to the same value. Keys must be mutually orderable:
    they break ties in the result.
    """
    fused: dict[Any, float] = {}
    for ranking in result_lists:
        seen: set[Any] = set()
        rank, previous = 0, None
        for position, (key, score) in enumerate(ranking, start=1):
            if key in seen:
                continue
            seen.add(key)
            if position == 1 or score != previous:
                rank, previous = position, score
            fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(fused.items(), key=lambda t: (-t[1], t[0]))
