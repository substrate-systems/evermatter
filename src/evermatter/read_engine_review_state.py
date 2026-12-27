"""The ``state.review`` part of the read engine's frame: what a memory review reads of the worker's constants.

Each value comes from the constant or function that the worker's own review uses, so the two cannot drift apart;
``native/read-engine/src/review/`` names what it does with each. A review also reads ``state.read``.
"""

from __future__ import annotations

from typing import Any


def _walk() -> dict[str, Any]:
    """The names that a walk of the vault takes, and those that the reserved registry holds."""
    from . import find_corpus, kbdir, reserved_paths

    registry = reserved_paths.internal_state_registry()
    # `may_match` answers yes to every path when a descriptor has a matcher that this frame does not carry.
    if reserved_paths._Prefilter.of(registry).everything:  # noqa: SLF001
        raise ValueError("the reserved registry has a matcher that the frame does not carry")

    def patterns(field: str) -> list[str]:
        return sorted({pattern.pattern for descriptor in registry for pattern in getattr(descriptor, field)})

    return {
        "skipped": sorted(find_corpus.EXCLUDED_DIR_NAMES),
        "skipped_prefixes": list(find_corpus.EXCLUDED_DIR_PREFIXES),
        "staging": kbdir.IMPORT_STAGE_DIRNAME,
        "wrapper": reserved_paths._fold(kbdir.managed_root_key(layout=kbdir.Layout.NESTED)),  # noqa: SLF001
        "exact": sorted({path for descriptor in registry for path in descriptor.exact}),
        "trees": sorted({path for descriptor in registry for path in descriptor.trees}),
        "alone": patterns("patterns"),
        "heads": patterns("tree_patterns"),
        "leaves": patterns("leaf_patterns"),
        "components": patterns("component_tree_patterns"),
    }


def _claims() -> dict[str, Any]:
    """The bounds of what a page claims, and the headings that name a claim."""
    from . import context_pack, relation_census

    return {
        "chars": context_pack._DEFAULT_CLAIM_CHARS,  # noqa: SLF001
        "section_lines": context_pack._SECTION_MAX_LINES,  # noqa: SLF001
        "section_chars": context_pack._SECTION_CHARS,  # noqa: SLF001
        "most_sections": context_pack._MAX_SECTIONS,  # noqa: SLF001
        "most_outline": context_pack._MAX_OUTLINE,  # noqa: SLF001
        "sections": sorted(context_pack.RECOGNIZED_SECTIONS),
        "raw": list(relation_census._EVIDENCE_FOLDERS),  # noqa: SLF001
    }


def _evolution() -> dict[str, Any]:
    """The bounds of a timeline, and the words by which ``evolution`` reads the activity log."""
    from . import evolution

    return {
        "max_versions": evolution._int_env(  # noqa: SLF001
            None, "EVERMATTER_EVOLUTION_MAX_VERSIONS", evolution._DEFAULT_MAX_VERSIONS  # noqa: SLF001
        ),
        # `op_review_memory`'s limit without one, and the bounds of `evolution.evolution`'s search.
        "default_chains": 25,
        "per_chain": evolution._OVERFETCH,  # noqa: SLF001
        "least_hits": 25,
        "most_hits": 100,
        "status": "active",
        "log": "log.md",
        "operation": "replace",
        "mention": "supersede",
    }


def review_frame_state() -> dict[str, Any]:
    """The frame's ``state.review``, for the vault that the process is bound to."""
    return {"walk": _walk(), "claims": _claims(), "evolution": _evolution()}
