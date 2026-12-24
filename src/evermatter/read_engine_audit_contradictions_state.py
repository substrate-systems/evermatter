"""The ``contradictions`` part of ``state.audit`` in the read engine's frame: pages that contradict each other.

Each value comes from the constant or function that the worker's own check uses, so the two cannot drift apart;
``native/read-engine/src/audit/contradictions.rs`` names what it does with each. The check also reads ``state.read``
and ``state.search``.
"""

from __future__ import annotations

import datetime as dt
import math
import os
from pathlib import Path
from typing import Any

#: What ``contradictions.rs`` answers.
CATEGORIES = frozenset({"corpus_contradictions"})


def _statuses(root: Path) -> dict[str, Any]:
    """Whether a page of each status still holds what it concluded. None where no registry can say."""
    from . import lifecycle_statuses, read_engine_search_state

    classes = read_engine_search_state._statuses(root)  # noqa: SLF001
    # All the spellings in one are a label that no registry has.
    unregistered = lifecycle_statuses.Basis(root).classify("-".join(classes))

    def holds(status: Any) -> bool | None:
        return status.recurrence_evidence if status.lifecycle_class else None

    return {"known": {token: holds(status) for token, status in classes.items()}, "unregistered": holds(unregistered)}


def _opposing(root: Path) -> dict[str, Any]:
    """The relations that oppose two pages, as `EpistemicGraphIndex.relation_edges` matches them."""
    from . import contradiction_stance, epistemic_graph, relation_registry, traversal_profiles

    registry = relation_registry.load_registry(root)
    plan = traversal_profiles.relation_query_plan(
        registry, contradiction_stance._core_keys_with("opposes")  # noqa: SLF001
    )
    definitions = [registry.definition(key) for key in sorted(registry.keys)]
    return {
        # A row whose meaning is fixed has the core's.
        "relations": sorted((plan.exact_keys | plan.replacement_keys) & plan.core_keys),
        "parents": sorted(plan.parent_keys & plan.core_keys),
        # A row whose meaning its page decides is found by what the page wrote.
        "labels": sorted(epistemic_graph._relation_labels(plan, registry, ())),  # noqa: SLF001
        "meanings": [
            known.key for known in definitions
            if plan.matches(known.key, known.parent, "core" if known.core else plan.instance_id)
        ],
    }


def _number(value: float) -> float | None:
    """A number of the environment that a frame can carry."""
    return value if math.isfinite(value) else None


def _sweep(root: Path, today: dt.date) -> dict[str, Any] | None:
    """The band, and what orders the pairs in it. None where Python sweeps nothing: without vectors, or when the band
    is empty."""
    from . import audit, corpus_aware, index_paths

    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
        return None
    floor, ceiling = corpus_aware._contradiction_floor(), corpus_aware._dup_threshold()  # noqa: SLF001
    if floor >= ceiling or not index_paths.sidecar_path(root).exists():
        return None
    return {
        "floor": _number(floor),
        "ceiling": _number(ceiling),
        "weight": _number(audit._contradiction_w_dormancy()),  # noqa: SLF001
        "top": audit._contradiction_top_n(),  # noqa: SLF001
        "decay": _number(audit._stale_activation_params()[0]),  # noqa: SLF001
        # None without a log, which is not the same as a log that names no page.
        "events": audit._stale_access_events(today=today),  # noqa: SLF001
    }


def contradictions_state(root: Path, today: dt.date) -> dict[str, Any]:
    """``today`` is the day that the frame gives every check."""
    from . import audit, note_types, read_engine_suggest_state, sensing
    from .kbdir import managed_join

    return {
        # Sensing adds labels from its ledger and queues work, so Python answers.
        "sensing": sensing.enabled(),
        # A page that nobody may write cannot be reconciled, so a file that makes one read-only refuses.
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "compiled": sorted(note_types.Basis(root).keys(note_types.ranks_as_compiled)),
        "hubs": ["index.md", "log.md"],
        "statuses": _statuses(root),
        "opposing": _opposing(root),
        "sweep": _sweep(root, today),
        "asserted_fix": audit._asserted_fix(),  # noqa: SLF001
        "vault": managed_join(""),
    }
