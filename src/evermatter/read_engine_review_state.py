"""The ``state.review`` part of the read engine's frame: what a memory review reads of the worker's constants.

Each value comes from the constant or function that the worker's own review uses, so the two cannot drift apart;
``native/read-engine/src/review/`` names what it does with each. A review also reads ``state.read``.
"""

from __future__ import annotations

from pathlib import Path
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


def _imports(root: Path) -> dict[str, Any]:
    """Where the runs of the imports are, what a proposal of each kind is about, and what the owner decided on them."""
    import datetime as dt

    from . import adoption_proposals, adoption_run, attention, context_refs, read_engine_queue_state

    compilation, entity, relation, reconciliation, supersession = adoption_proposals.PROPOSAL_KINDS

    def kind(name: str, *paths: str, sources: str | None = None, named: tuple[str, str] | None = None) -> dict[str, Any]:
        return {"name": name, "sources": sources, "named": named and list(named), "paths": list(paths)}

    return {
        "folder": adoption_run.RUNS_DIR,
        "run": "run.json",
        "journal": adoption_run._JOURNAL_FILE,  # noqa: SLF001
        "proposals": "proposals.json",
        "reference": f"{context_refs.SCHEME}://{context_refs.ADOPTION_RUN}",
        "vault": f"{context_refs.SCHEME}://{context_refs.VAULT}",
        "source": f"{context_refs.SCHEME}://{context_refs.SOURCE}",
        "held": attention.HOLD_REVIEW_NAMESPACE,
        "cancelled": "cancelled",
        "invalid": "invalid",
        "applied": "applied",
        # `adoption_proposals._refs_for`.
        "kinds": [
            kind(compilation, sources="sources", named=("compilation/", "title")),
            kind(entity, named=("Entities/", "name")),
            kind(relation, "from", "to"),
            kind(reconciliation, "subject_path", "duplicate_of"),
            kind(supersession, "old_path"),
        ],
        # `op_review_memory`'s limit without one.
        "default_limit": 25,
        # `effective_state` counts days by the local clock where its caller names no day.
        "today": dt.date.today().isoformat(),
        "decisions": read_engine_queue_state._decisions(root),  # noqa: SLF001
    }


def review_frame_state() -> dict[str, Any]:
    """The frame's ``state.review``, for the vault that the process is bound to. Two modes need one more
    part: ``read_engine_relation_queue_state.review_frame_state`` adds that of `relation-queue`, and ``imports_frame_state``
    that of `adoption`."""
    return {"walk": _walk(), "claims": _claims(), "evolution": _evolution()}


def imports_frame_state(vault_root: Path) -> dict[str, Any]:
    """The frame's ``state.review`` for the mode `adoption`, whose decisions only the vault's own path names."""
    return {**review_frame_state(), "imports": _imports(Path(vault_root))}
