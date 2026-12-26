"""The ``pages`` part of ``state.audit`` in the read engine's frame: an audit of a page's size, place, facets and name.

The checks stand in ``native/read-engine/src/audit/pages.rs``. Each value comes from the registry, constant or function
that Python's own check uses, so the engine holds no vocabulary of its own.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from collections.abc import Collection
from pathlib import Path
from typing import Any

#: What ``pages.rs`` answers.
CATEGORIES = frozenset(
    {"note_cohesion", "ownership_review", "entity_facet_unaddressed", "name_drift"}
)

#: The categories that read the units of pages, so that no other audit pays for their vocabulary.
_OF_UNITS = frozenset({"note_cohesion", "entity_facet_unaddressed"})


def pages_state(root: Path, categories: Collection[Any] | None = None) -> dict[str, Any]:
    """The part for the categories of a call, or for all of this group without them."""
    named = CATEGORIES if categories is None else CATEGORIES & set(categories)
    return {
        "rules": _rules(root, units=bool(named & _OF_UNITS)),
        "cohesion": _cohesion() if "note_cohesion" in named else None,
        "ownership": _ownership(root) if "ownership_review" in named else None,
        "facets": _facets(root) if "entity_facet_unaddressed" in named else None,
        "names": _names(root) if "name_drift" in named else None,
    }


def _rules(root: Path, *, units: bool) -> dict[str, Any] | None:
    """What the registries say of a page, beside the digests of their files, or None while one of them has a fault."""
    from . import (
        entity_types,
        find_corpus,
        lifecycle_statuses,
        note_types,
        read_engine_audit_dates_state,
        read_engine_unit_state,
        relation_registry,
        semantic_language_registry,
        structure_promotion,
    )
    from .read_engine_audit_fields_state import _overlays, _steady

    specs = [note_types.SPEC, lifecycle_statuses.SPEC]
    if units:
        specs += [
            semantic_language_registry.CATEGORY_SPEC,
            relation_registry.SPEC,
            entity_types.SPEC,
        ]
    paths = _overlays(root, *specs)
    if paths is None:
        return None

    def build() -> dict[str, Any] | None:
        standing = read_engine_audit_dates_state.dates_state(root, ())
        vocabulary = read_engine_unit_state.state(root) if units else None
        if standing["statuses"] is None or (units and vocabulary is None):
            return None
        basis = note_types.Basis(root)
        return {
            "standing": standing,
            "compiled": sorted(
                key
                for key in basis.keys(note_types.compiled)
                if basis.selects(key, note_types.compiled)
            ),
            "navigation": sorted(find_corpus.NAVIGATION_BASENAMES),
            "breadth": sorted(structure_promotion.BREADTH_TAGS),
            "units": vocabulary,
        }

    return _steady(root, paths, build)


def _cohesion() -> dict[str, Any]:
    from . import note_cohesion

    return {
        "base": note_cohesion.BASE_STEP_UNITS,
        "factor": note_cohesion.STEP_FACTOR,
        "question": note_cohesion.QUESTION,
    }


def _ownership(root: Path) -> dict[str, Any]:
    """The question, and the ledger of the asked pages with what this process holds of it.

    The process reads each line of the ledger once. The engine reads the whole file, so it needs to know that the file
    still says what the process holds.
    """
    from . import ownership_review, ownership_rotation

    file = str(ownership_rotation.asked_path(root))
    ownership_rotation.asked(root)
    # A later read puts another record in this place and never changes this one.
    ledger = ownership_rotation._LEDGERS.get(file)  # noqa: SLF001
    held = None
    if ledger is not None:
        told = "".join(f"{key}\0{day.isoformat()}\n" for key, day in ledger.asked.items())
        held = {
            "inode": ledger.inode,
            "offset": ledger.offset,
            "sha256": hashlib.sha256(told.encode("utf-8", "surrogatepass")).hexdigest(),
        }
    return {
        "file": file,
        "held": held,
        "question": ownership_review.question(keep=ownership_review.keep_call()),
    }


def _facets(root: Path) -> dict[str, Any] | None:
    """Which pages are entities and what a unit is, or None while the registry of the page types has a fault."""
    import unicodedata

    from . import note_types, semantic_kinds, semantic_units
    from .read_engine_audit_fields_state import _overlays, _steady

    paths = _overlays(root, note_types.SPEC)
    if paths is None:
        return None

    def build() -> dict[str, Any]:
        basis = note_types.Basis(root)
        return {
            "entities": sorted(
                key
                for key in basis.keys(note_types.entity_role)
                if basis.selects(key, note_types.entity_role)
            ),
            # `audit.entity_facet_claims` compares the folded heading with this word.
            "apart": "observations",
            "unicode": unicodedata.unidata_version,
            "compact_kind": semantic_kinds.compact_kind(),
            "max_categories": semantic_units.MAX_CATEGORIES,
        }

    return _steady(root, paths, build)


def _names(root: Path) -> dict[str, Any]:
    """What a scan of the names takes, the minute of the scan, and the file of the refusals that it remembers.

    The frame that carries it has ``state.search`` too, by whose digests the engine proves the types of the pages.
    """
    from . import name_drift, read_engine_drift_state

    refusals = name_drift._refusals_path(root)  # noqa: SLF001
    # Taken before the refusals are read, so a file that changes meanwhile is not the one that the engine finds.
    try:
        held = os.stat(refusals)
        was = [held.st_dev, held.st_ino, held.st_size, held.st_mtime_ns, held.st_ctime_ns]
    except OSError:
        was = None
    return {
        "drift": read_engine_drift_state.drift_frame_state(root),
        # As `name_drift.finding` writes it.
        "scanned_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "batch": name_drift.BATCH_PAGES,
        "refusals": str(refusals),
        "was": was,
    }
