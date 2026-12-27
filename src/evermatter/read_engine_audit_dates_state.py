"""The ``dates`` part of ``state.audit`` in the read engine's frame: an audit of dates, open questions and recaps.

The checks stand in ``native/read-engine/src/audit/dates.rs``. Each value comes from the registry, constant or function
that Python's own check uses, so the engine holds no vocabulary of its own.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

#: What ``dates.rs`` answers.
CATEGORIES = frozenset(
    {"uncompiled_episode", "unfinished_experiments", "prediction_window", "question_aging", "bridge_review"}
)

#: The categories that read the units of pages, so that no other audit pays for their vocabulary.
_OF_UNITS = frozenset({"prediction_window", "question_aging"})


def dates_state(root: Path, categories: Collection[Any] | None) -> dict[str, Any]:
    from . import access, read_engine_suggest_state, read_engine_unit_state, review_state

    return {
        # A page that nobody may write owes nothing, so a file that makes one read-only refuses.
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "append_only": sorted(area.casefold() for area in access.append_only_areas()),
        "left_out": ["index.md", "log.md"],
        "statuses": read_engine_unit_state.statuses(root),
        "experiments": _experiments(root),
        "episodes": _episodes(root) if review_state.EPISODE_BACKLOG in (categories or ()) else None,
        "statements": _statements(root) if any(category in _OF_UNITS for category in categories or ()) else None,
    }


def _experiments(root: Path) -> dict[str, Any]:
    from . import audit, note_types

    basis = note_types.Basis(root)
    return {
        "types": sorted(key for key in basis.keys(note_types.trial) if basis.selects(key, note_types.trial)),
        "units": dict(audit._DURATION_UNIT_DAYS),  # noqa: SLF001
    }


def _statements(root: Path) -> dict[str, Any] | None:
    """What makes a unit a dated prediction or an open question, or None where the engine cannot tell its units."""
    from . import audit, read_engine_unit_state, relation_registry, semantic_language_registry

    units = read_engine_unit_state.state(root)
    if units is None:
        return None
    language = semantic_language_registry.load_registry(root)
    relations = relation_registry.load_registry(root)

    def bears_on(label: str) -> bool:
        found = relations.resolve(label, origin="semantic_relation").canonical
        return relations.has(found or "", "bears_on")

    return {
        "units": units,
        "dated": audit._CHECK_BY_PREFILTER.pattern,  # noqa: SLF001
        "asking": audit._question_prefilter(language).pattern,  # noqa: SLF001
        "kinds": sorted(kind for kind in {*language.core_kinds, *language.kinds} if language.has(kind, "question")),
        "categories": sorted(language.categories_with("question")),
        "bears_on": sorted(label for label in read_engine_unit_state._relation_labels(relations)  # noqa: SLF001
                           if bears_on(label)),
        "aging_days": audit.QUESTION_AGING_DAYS,
    }


def _episodes(root: Path) -> dict[str, Any]:
    """What tells a recap, its Decided lines and the pages that cite it (``episode_coverage``)."""
    from . import (
        episode_capture,
        episode_coverage,
        note_types,
        read_engine_search_state,
        source_corrections,
        source_coverage,
        source_taxonomy,
    )

    basis = note_types.Basis(root)
    headings = dict(episode_capture._SECTIONS)  # noqa: SLF001
    return {
        "source_type": source_taxonomy.EPISODE_KIND,
        "file": episode_capture.FILENAME_RE.pattern,
        "capture": source_coverage.CAPTURE_HEADING,
        "sections": [*headings.values(), episode_capture._SAID_HEADING],  # noqa: SLF001
        "decided": headings["decided"],
        "most_bytes": episode_capture.MAX_BODY_BYTES,
        "barred": "".join(sorted(episode_capture._REFUSED_FORMAT_CHARS)),  # noqa: SLF001
        "wording": episode_coverage.WORDING,
        "compiled": sorted(key for key in basis.keys(note_types.compiled) if basis.selects(key, note_types.compiled)),
        "most_hops": source_corrections.MAX_HOPS,
        # As `source_closure._eligible_path` has them.
        "sources": ["Sources/", "Evidence/"],
        "passages": read_engine_search_state._passages(),  # noqa: SLF001
    }
