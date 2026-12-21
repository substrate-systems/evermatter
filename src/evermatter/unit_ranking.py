"""Bounded vault-wide unit candidates for a full-source recall."""

from __future__ import annotations

import os
import sqlite3
import threading
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from . import bm25, cloud_cell, fusion, lexstore, mode, request_budget

if TYPE_CHECKING:
    import numpy as np

    from .embedding_index import UnitReachMatrix, _UnitBlock
    from .recall_space import SpaceIdentity
    from .semantic_language_registry import SemanticLanguageRegistry

STANDING_TRAIT = "standing"
CANDIDATES = 24
UnitRef = tuple[str, str]
_ENCODE_SLOT = threading.BoundedSemaphore(1)


class CandidateKey(NamedTuple):
    source_hash: str
    path: str
    unit_ref: str


Scored = list[tuple[CandidateKey, float]]


def score_order(candidate: tuple[CandidateKey, float]) -> tuple[bool, float, CandidateKey]:
    key, score = candidate
    return score != score, -score, key


def standing_axes(language: SemanticLanguageRegistry) -> tuple[frozenset[str], frozenset[str]]:
    return language.categories_with(STANDING_TRAIT), language.kinds_with(STANDING_TRAIT)


@dataclass(frozen=True, slots=True)
class Ranked:
    rules: tuple[UnitRef, ...]
    units: tuple[UnitRef, ...]
    search: Literal["meaning", "words"]
    pending: bool


def memory_allowed() -> bool:
    return (
        not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")
        and not cloud_cell.cloud_mode_enabled()
        and not cloud_cell.hosted_mode_enabled()
        and mode.resolve_mode() != "quiet"
    )


def checkpoint() -> None:
    request_budget.checkpoint()
    budget = request_budget.current()
    if budget is not None and budget.remaining() <= 0:
        raise request_budget.ReadBudgetExhausted()


def _words(root: Path, queries: tuple[str, ...]) -> list[tuple[Scored, Scored]]:
    from . import working_set_runtime

    # Use the same stems and unit FTS as the lexical unit reader.
    bound = working_set_runtime.material_term_budget().max_stems
    tokens = [list(dict.fromkeys(bm25.tokenize(query, query=True)))[:bound] for query in queries]
    if not any(tokens):
        return []
    try:
        with lexstore.stopping_at_budget(bound_waits=True):
            result = lexstore.get_store(root).rank_reachable_units(tokens, CANDIDATES)
    except lexstore.CatalogUnavailable as error:
        # A row read that the deadline stopped raises rather than answers; it is still a stop, not a failure.
        if error.readiness.status == lexstore.DEADLINE_STATUS:
            raise request_budget.ReadBudgetExhausted() from error
        raise
    checkpoint()
    if result.readiness.status == lexstore.DEADLINE_STATUS:
        raise request_budget.ReadBudgetExhausted()
    if not result.readiness.complete or result.value is None:
        raise lexstore.CatalogUnavailable(result.readiness)
    return result.value


def _vector(query: str, identity: SpaceIdentity) -> np.ndarray | None:
    from . import embeddings, recall_space, runtime_resources, working_set_runtime

    fingerprint = recall_space.resident_fingerprint(identity.model)
    if identity.fingerprint is not None and fingerprint != identity.fingerprint:
        return None
    shared = identity.model == embeddings.MODEL_NAME
    if shared and embeddings.activation_encoder_is_shared():
        known = working_set_runtime.remembered_turn_vector(query)
        if known is not None:
            return known

    def encode():
        if shared:
            return embeddings.embed_query_if_loaded(query, max_tokens=embeddings.ACTIVATION_TURN_MAX_TOKENS)
        previous = recall_space.previous_resident(identity.model)
        if previous is None:
            return None
        return recall_space.encode_with_previous(identity.model, [query], is_query=True, encoder=previous)[0]

    budget = request_budget.current()
    try:
        if budget is None:
            return encode()
        context = copy_context()
        return request_budget.bounded_blocking_call(
            lambda: context.run(encode),
            remaining=budget.remaining, slots=_ENCODE_SLOT, wait_for_slot=False,
            thread_name="evermatter-unit-query",
        )
    except (runtime_resources.ModelBusyError, recall_space.ServingEncoderCold):
        return None
    except request_budget.BlockingCallTimeout as error:
        if error.phase == "slot":
            return None
        raise request_budget.ReadBudgetExhausted() from error


def _meaning(matrix: UnitReachMatrix, queries: tuple[str, ...]) -> list[tuple[Scored, Scored]] | None:
    import numpy as np

    identity = matrix.identity
    if identity is None or not (matrix.rules or matrix.units):
        return None
    readings = []
    for query in queries:
        checkpoint()
        vector = _vector(query, identity)
        if vector is None:
            return None
        vector = np.asarray(vector, dtype=np.float32).reshape(-1)
        if vector.size != identity.dim or not np.isfinite(vector).all() or not np.any(vector):
            raise ValueError("the query vector does not match the resident unit matrix")
        readings.append((_score(matrix.rules, vector), _score(matrix.units, vector)))
    return readings


def _score(blocks: tuple[_UnitBlock, ...], query: np.ndarray) -> Scored:
    from heapq import nsmallest

    from .embedding_index import _best_with_ties

    def winners():
        for block in blocks:
            checkpoint()
            scores = block.matrix @ query
            for n in _best_with_ties(scores, CANDIDATES):
                ref, path, _generation, source_hash, _version = block.rows[int(n)]
                yield CandidateKey(source_hash, path, ref), float(scores[n])

    return nsmallest(CANDIDATES, winners(), key=score_order)


def _combine(rankings: list[Scored]) -> tuple[UnitRef, ...]:
    ordered = rankings[0] if len(rankings) == 1 else fusion.reciprocal_rank_fusion_scored(rankings)
    return tuple((key.path, key.unit_ref) for key, _score in ordered[:CANDIDATES])


def rank(root: Path, turn: str, focus: str) -> Ranked:
    """Rank each list by its own unit text. The caller admits and releases the hits."""
    checkpoint()
    queries = tuple(dict.fromkeys(text.strip() for text in (turn, focus) if text.strip()))
    if not queries:
        return Ranked((), (), "words", False)
    pending = False
    rankings = None
    if memory_allowed():
        from . import embeddings
        from .embedding_index import RecallSpaceUnread

        index = embeddings.peek_embedding_index(root)
        if index is not None:
            try:
                matrix, pending = index.resident_unit_reach()
            except RecallSpaceUnread:
                # A publication token that cannot be read yet means the matrix is not ready: rank by words.
                matrix = None
            except (OSError, sqlite3.Error):
                checkpoint()
                raise
            if matrix is not None:
                rankings = _meaning(matrix, queries)
    search: Literal["meaning", "words"] = "meaning"
    if rankings is None:
        search = "words"
        rankings = _words(root, queries)
    checkpoint()
    return Ranked(
        _combine([rules for rules, _units in rankings]),
        _combine([units for _rules, units in rankings]),
        search,
        pending,
    )
