"""What the words of a turn find inside Records rows, for recall's `records` block.

OpenSpec find-words-inside-records, decisions 5 to 10, 14 and 15. The rules are `record_words`, the rows they see come
from the derived index (`record_word_index`), and how common a word is on pages comes from the count that recall itself
ranks by. This module joins the three for one caller, the unrestricted owner, and says whether the lookup was done in
full. It reads no row value for the reply: `records_rows.read_matching` does, through the governed read.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import (
    activation_conventions,
    record_word_index,
    record_words,
    records_rows,
    request_budget,
    row_names,
    structured_collections,
)

log = logging.getLogger(__name__)

# How far the lookup came, for `generation.record_words`. UNCOVERED: all that the index covers was looked up, and some
# readable collection is never covered.
# nosemgrep: ep-word-set -- the closed states of this lookup
COMPLETE, INCOMPLETE, UNCOVERED = "complete", "incomplete", "uncovered"
#: The shares of the block's time by which the lookup in the index, and then the choice among its rows, must end. The
#: rest reads the chosen rows. The choice has time of its own, so a lookup that was cut can still give what it found.
LOOKUP_SHARE, SHARE = 0.4, 0.5


@dataclass(frozen=True)
class Found:
    """The matching rows by collection id, in the order the block lists the collections, and how far the lookup came."""

    matches: dict[str, tuple[record_words.Match, ...]] = field(default_factory=dict)
    words: tuple[record_words.Word, ...] = ()
    #: Further collections that words would reach, beyond those the rules list.
    omitted: int = 0
    state: str = COMPLETE
    #: Words that rows hold and no row of `matches` does, and the words of `matches` that are uncommon on pages
    #: (`record_words.Selection`).
    left_out: tuple[str, ...] = ()
    telling: frozenset[str] = frozenset()
    left_in: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    #: The collections that the index may hold otherwise than the store. The lookup is then incomplete.
    behind: frozenset[str] = frozenset()
    names: Mapping[str, Sequence[row_names.Group]] = field(default_factory=dict)
    #: The distinct rows that hold one of `names`, by collection.
    totals: Mapping[str, int] = field(default_factory=dict)


def enabled() -> bool:
    """Whether recall looks for the words of a turn inside Records rows, and the service keeps the index that it needs.

    Off by default: this process then starts no index pass, and recall neither reads that index nor counts pages for it.
    """
    return os.environ.get("EVERMATTER_RECALL_RECORD_WORDS", "off").strip().casefold() == "on"


def applies(root: Path) -> bool:
    """Whether this caller gets the lookup: what is distinctive depends on counts over rows that others may not read."""
    return enabled() and records_rows.edits_whole(root)


def find(root: Path, texts: Sequence[str], *, named: Collection[str], store, seconds: float) -> Found:
    """The rows that the words of `texts` find, the first text first. `named` holds the ids of the collections that the
    turn reached by another strong route, and `store` is the request's open store connection. A failure of the lookup is
    an incomplete one, never the request's."""
    started = time.monotonic()
    until, end = started + seconds * LOOKUP_SHARE, started + seconds * SHARE
    turn = record_words.words_of(texts, activation_conventions.load_conventions(root).conventions.stopwords)
    if not turn.words:
        return Found()
    uncommon: frozenset[str] | None = frozenset()

    def counted(stems: list[str]) -> frozenset[str]:
        nonlocal uncommon
        uncommon = _uncommon(root, stems, until - time.monotonic())
        return uncommon or frozenset()

    try:
        offer = record_word_index.offered(root, turn.words, named, uncommon=counted, deadline=until, store=store)
        chosen = record_words.select(offer.words, offer.rows, uncommon=uncommon, named=named,
                                     late=lambda: time.monotonic() >= end, doubted=offer.behind)
    except Exception:  # noqa: BLE001 - an optional lookup never breaks an activation
        log.debug("the words of the turn were not looked up in Records", exc_info=True)
        return Found(state=INCOMPLETE)
    if offer.behind:
        record_word_index.request_pass(root)
    if turn.cut or offer.cut or offer.behind or uncommon is None:
        state = INCOMPLETE
    else:
        # A collection with no field to index has nothing that words could find.
        state = UNCOVERED if set(offer.uncovered.values()) - {record_word_index.NO_FIELD} else COMPLETE
    return Found(chosen.matches, offer.words, chosen.omitted, state, chosen.left_out, chosen.telling, chosen.left_in,
                 frozenset(offer.behind))


def _uncommon(root: Path, stems: Sequence[str], seconds: float) -> frozenset[str] | None:
    """The stems that few enough of the caller's pages hold, or None when the pages could not be counted in time."""
    from . import working_set_runtime

    if seconds <= 0:
        return None
    try:
        with request_budget.bound_to(seconds) as budget, request_budget.checking_budget(budget):
            rare, _pages, state = working_set_runtime.rare_turn_terms(root, stems, cap=record_words.page_cap)
    except request_budget.ReadBudgetExhausted:
        return None
    return frozenset(rare) if state == "available" else None


def keeps_file_collections(root: Path) -> bool:
    """Whether a readable Records collection is kept in files, which the index never covers."""
    from . import record_governance
    from .working_set_index import published_collection_manifests, read_token

    token = read_token(root)
    published = published_collection_manifests(root, token[1], token=token) if token is not None else None
    return any(manifest.semantic_profile == "records" and manifest.storage.strategy != structured_collections.SQLITE_STORAGE
               and record_governance.path_released(root, manifest.path) for manifest in published or ())
