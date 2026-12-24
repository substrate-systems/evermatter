"""The table of the drawers: for each kind of request, what draws it and how each side is asked.

Before a release the engine's replies to drawn requests are compared with Python's on a large store at rest.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    drawn_audit_dates,
    drawn_audit_fields,
    drawn_audit_indexes,
    drawn_audit_links,
    drawn_audit_outcomes,
    drawn_audit_pages,
    drawn_contradictions,
    drawn_curation,
    drawn_review_item,
    drawn_review_queue,
    drawn_review_upkeep,
    drawn_upkeep_duplicates,
)


@dataclass(frozen=True)
class Kind:
    draw: Callable[[random.Random, Path, Path], Iterator[dict[str, Any]]]  # chance, vault, store file: requests without end
    operation: str                                                         # the engine's name of the operation
    function: str                                                          # Python's function in evermatter.commands
    state: dict[str, tuple[str, str]]                                      # part of the frame: (module, function of the vault root)
    follow: Callable[[dict[str, Any], Any], list[dict[str, Any]]] = lambda args, reply: []  # the next pages of a list


KINDS: dict[str, Kind] = {}

# An audit. Each module is a full name to import. The frame's part `read`, which every request has, is not named here.
_AUDIT = "read_conformance.drawn_audit"
# The checks of relations, of contradictions and of names read what a search reads.
_SEARCH = {"search": ("evermatter.read_engine_search_state", "search_frame_state")}
KINDS |= {
    "audit_links": Kind(drawn_audit_links.draw, "audit", "op_audit", {"audit": (_AUDIT, "links_frame")}),
    "audit_dates": Kind(drawn_audit_dates.draw, "audit", "op_audit", {"audit": (_AUDIT, "dates_frame")}),
    "audit_indexes": Kind(drawn_audit_indexes.draw, "audit", "op_audit", {"audit": (_AUDIT, "indexes_frame")}),
    "audit_fields": Kind(drawn_audit_fields.draw, "audit", "op_audit", {"audit": (_AUDIT, "fields_frame"), **_SEARCH}),
    "audit_outcomes": Kind(drawn_audit_outcomes.draw, "audit", "op_audit", {"audit": (_AUDIT, "outcomes_frame")}),
    "audit_pages": Kind(drawn_audit_pages.draw, "audit", "op_audit", {"audit": (_AUDIT, "pages_frame"), **_SEARCH}),
    "audit_contradictions": Kind(
        drawn_contradictions.draw, "audit", "op_audit", {"audit": (_AUDIT, "contradictions_frame"), **_SEARCH}),
}

# The reviews that rank findings, and the list of what the background worker proposes.
_QUEUE = "read_conformance.drawn_review_queue"
_UPKEEP = {"upkeep": ("evermatter.read_engine_upkeep_state", "upkeep_frame_state")}
KINDS |= {
    "review_queue": Kind(drawn_review_queue.draw, "review", "op_review_memory", {
        **_SEARCH, "review": (_QUEUE, "review_state_part"), "queue": (_QUEUE, "queue_state_part")}),
    "review_upkeep": Kind(drawn_review_upkeep.draw, "review", "op_review_memory", _UPKEEP),
    "review_upkeep_duplicates": Kind(drawn_upkeep_duplicates.draw, "review", "op_review_memory", _UPKEEP),
}

# One item of a review by its reference, and the settings of the review. The context of an item is not here: Python's
# function for it takes no mode, and the engine's request has one.
_ITEM = "read_conformance.drawn_review_item"
KINDS["review_item"] = Kind(drawn_review_item.draw, "review", "op_review_memory", {
    **_UPKEEP, "review_item": (_ITEM, "item_part"), "dispositions": (_ITEM, "settings_part")})

# The pages for a plan of a curation, and what became of each run.
KINDS["curation"] = Kind(drawn_curation.draw, "curation", "op_maintain_memory", {
    "curation": ("evermatter.read_engine_curation_state", "curation_frame_state")})
