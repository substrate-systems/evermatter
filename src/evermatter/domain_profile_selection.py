"""Which profiles may be related to a turn: retrieval restricted to the caller's profile pages.

`select` is the whole decision, for every client and door: the turn and the profile pages go in, and the pages that
may be related come out, each with the reading that says why. What a reply does with them is not decided here.

A turn that is a profile's name and nothing else selects it. Otherwise two readings score a profile page against the
turn, and one of them selects it. A page that the semantic reading scored is selected by that score alone; a page it
did not score (not yet embedded, or no encoder is resident) is selected by the lexical reading. The semantic reading
searches the recall embedding index with the turn vector the activation pass already holds; it encodes nothing. The
lexical reading is one BM25 query over the same pages, read from the lexical catalogue at the checkpoint the activation
request already holds, so it walks no vault, and it runs only when some page has no semantic score. The semantic floor
belongs to the encoder, and the vault's activation conventions may set another; the lexical floor belongs to the
conventions.
"""

from __future__ import annotations

import logging
import math
import os
import statistics
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import lexstore, request_budget, working_set_runtime

log = logging.getLogger(__name__)

SEMANTIC = "semantic"
LEXICAL = "lexical"
NAMED = "named"
NONE = "none"
#: The stage the request budget names when this selection stops at the deadline: the activation's own profiles stage.
BUDGET_STAGE = "working_set.profiles"
#: The fewest scored pages whose middle one says how near a turn lies to profiles in general.
STANDOUT_MIN_PAGES = 6


@dataclass(frozen=True, slots=True)
class LexicalBasis:
    """The freshness and lexical checkpoint the activation request reads its catalogue at.

    The keyword reading queries the catalogue at exactly this checkpoint. Without one it does not run, and it
    never works one out from the vault.
    """

    freshness: tuple
    checkpoint: Any


@dataclass(frozen=True, slots=True)
class PageReading:
    """The reading that scored one page: `named`, `semantic` or `lexical`, its score and the floor it is held against."""

    route: str
    score: float
    floor: float

    @property
    def strength(self) -> float:
        """The score against its floor, the one scale on which a page selected by meaning and one by words compare.

        A floor of 0 admits every scored page, so the ratio has no value: all such pages rank above the rest, and
        `select` orders them by raw score.
        """
        return self.score / self.floor if self.floor > 0 else math.inf


@dataclass(frozen=True, slots=True)
class Selection:
    """The profile pages the turn selected, strongest first, and the evidence that was read to select them.

    `evidence` is `semantic` when the vector reading scored any profile, `lexical` when only the keyword reading
    or the names alone were read, and `none` when neither ran. `readings` holds the reading of each page in `pages`.
    """

    pages: tuple[str, ...]
    evidence: str
    readings: Mapping[str, PageReading] = field(default_factory=dict)


def spoken(text: str) -> str:
    """The words of `text` in one plain form, for a comparison of names."""
    return " ".join("".join(letter if letter.isalnum() else " " for letter in text.casefold()).split())


def _points_somewhere(scores: Collection[float], margin: float | None) -> bool:
    """Whether the best page lies at least `margin` above the middle one.

    A turn that points to no subject, such as a request to go on, lies about equally near to every profile, so none of
    its scores says more than the others.
    """
    if margin is None or len(scores) < STANDOUT_MIN_PAGES:
        return True
    return max(scores) - statistics.median(scores) >= margin


def select(
    root: Path, paths: Collection[str], turn: str, turn_vector: Any, *,
    semantic_floor: float, lexical_floor: float, restricted: bool, lexical: LexicalBasis | None = None,
    semantic_margin: float | None = None, names: Mapping[str, Collection[str]] | None = None,
) -> Selection:
    """The pages among `paths` that `turn` names or that clear their floor for it: the named ones first, then those
    selected by meaning, each group ranked by score against its floor.

    `names` holds the names of each page's profile. A page is named when the turn is one of them and nothing else.

    A page the vector reading scored is selected only when that score reaches `semantic_floor`, and no such page is
    selected unless the best one lies `semantic_margin` above the middle one (`_points_somewhere`). Its keyword score
    neither selects nor ranks it: BM25 grows with the size of the vault, so one incidental shared word can reach
    `lexical_floor` on a large vault, where a cosine means the same on every vault. A page the vector reading did not
    score is selected when its keyword score reaches `lexical_floor`.

    `paths` are the caller's own profile pages, so neither reading can name a page the caller cannot see. A
    restricted caller's lexical statistics are taken over those pages alone, so a hidden page moves no score.
    """
    pages = set(paths)
    if not pages or not turn.strip():
        return Selection((), NONE)
    semantic = _semantic_scores(root, pages, turn_vector)
    by_meaning = semantic or {}
    keywords = None
    # The keyword reading is a catalogue query, the one read here that can wait on a lock or a cold disk. A vault that
    # the vector reading fully covers never asks it. With less than a stage reserve left it does not start: the
    # selection then stands on the vector reading alone, as it does when the catalogue is not ready, and the budget
    # names the stage.
    if pages.difference(by_meaning):
        budget = request_budget.current()
        if budget is not None and not budget.can_afford(request_budget.ACTIVATION_STAGE_RESERVE_SECONDS):
            budget.note_truncated(BUDGET_STAGE)
        else:
            keywords = _lexical_scores(root, pages, turn, restricted=restricted, basis=lexical)
    said = spoken(turn)
    named = {path for path, known in (names or {}).items() if path in pages and said in map(spoken, known)} if said else set()
    if semantic is None and keywords is None and not named:
        return Selection((), NONE)
    by_words = keywords or {}
    somewhere = _points_somewhere(by_meaning.values(), semantic_margin)
    chosen: dict[str, PageReading] = {}
    for path in pages:
        if path in named:
            reading = PageReading(NAMED, 1.0, 1.0)
        elif path in by_meaning:
            if not somewhere:
                continue
            reading = PageReading(SEMANTIC, by_meaning[path], semantic_floor)
        elif path in by_words:
            reading = PageReading(LEXICAL, by_words[path], lexical_floor)
        else:
            continue
        if reading.score >= reading.floor:
            chosen[path] = reading

    # A page selected by meaning ranks before one selected by words: cosine over its floor is bounded and BM25 over its
    # floor is not, so one scale would let an unembedded page's keyword score push a page the turn is about out of the cap.
    order = (NAMED, SEMANTIC, LEXICAL)
    strongest_first = sorted(chosen, key=lambda path: (
        order.index(chosen[path].route), -chosen[path].strength, -chosen[path].score, path,
    ))
    return Selection(tuple(strongest_first), LEXICAL if semantic is None else SEMANTIC, chosen)


def _semantic_scores(root: Path, pages: set[str], turn_vector: Any) -> dict[str, float] | None:
    """The best chunk score of each page the vector reaches, or None when it scored no profile.

    It scores the profile pages' rows of the resident recall matrix against the turn vector the activation pass
    encoded, so its cost follows the profile pages, not the vault. It never encodes and never loads a matrix on
    this thread.
    """
    if turn_vector is None or os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        return None
    import numpy as np

    from . import embeddings

    try:
        # These two are cheap and start no load, so they run before the scorer reads the store or loads a matrix.
        index = embeddings.peek_embedding_index(root)
        fingerprint = embeddings.activation_fingerprint()
        # The turn vector is the activation encoder's: a sidecar that another encoder wrote holds another space.
        identity = None if index is None else index.identity
        if fingerprint is None or identity is None or identity.fingerprint != fingerprint:
            return None
        query = np.asarray(turn_vector, dtype=np.float32).reshape(-1)
        if not np.all(np.isfinite(query)) or float(np.linalg.norm(query)) == 0.0:
            return None
        scorer = embeddings.resident_page_scorer(root)
        if scorer is None:
            return None
        return scorer.best_scores(query, pages) or None
    except Exception:  # noqa: BLE001 - a failed vector reading leaves the lexical one standing, and the evidence says so
        log.debug("profile vector reading unavailable", exc_info=True)
        return None


def _lexical_scores(
    root: Path, pages: set[str], turn: str, *, restricted: bool, basis: LexicalBasis | None,
) -> dict[str, float] | None:
    """The BM25 score of each page that shares a content word with the turn, or None when the reading did not run.

    The query reads the maintained catalogue at the request's checkpoint (`allow_delta=False`: it applies no
    catch-up and walks nothing). A catalogue that is not ready at that checkpoint, or no checkpoint at all, is a
    reading that did not run, never a walk or a second corpus build.
    """
    if basis is None:
        return None
    words = working_set_runtime.content_words(turn)
    if not words:
        return {}
    try:
        # Stopped at the request's deadline like the activation's other catalogue queries: outside a scope the
        # budget interrupt does nothing, and this query ran to the end on a starved host.
        with lexstore.stopping_at_budget(bound_waits=True):
            result = lexstore.search_bm25_result(
                root, words, len(pages), scope="kb", freshness=basis.freshness, recall_checkpoint=basis.checkpoint,
                allowed_paths=pages, allow_delta=False,
                # A restricted caller's statistics cover the pages it may read only, so a hidden page moves no score.
                admitted_paths=pages if restricted else None,
            )
    except Exception:  # noqa: BLE001 - a failed query leaves the vector reading standing, and the evidence says so
        log.debug("profile lexical reading unavailable", exc_info=True)
        return None
    if result.readiness.status == lexstore.DEADLINE_STATUS:
        request_budget.note_truncated(BUDGET_STAGE)
    if not result.readiness.complete or result.value is None:
        return None
    return {path: float(score) for path, score in result.value}
