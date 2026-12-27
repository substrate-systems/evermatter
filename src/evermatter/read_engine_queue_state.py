"""The ``state.queue`` part of the read engine's frame: what a review of findings reads of the worker.

One part for each mode of ``op_review_memory`` that ranks findings. Each value comes from the constant or function that
the worker's own review uses, so the two cannot drift apart; ``native/read-engine/src/review/`` names what it does with
each. Such a review also reads ``state.read``, ``state.search`` and ``state.review``; one of the audit's own findings
reads ``state.audit`` in the place of the last, by the day of its queue.
"""

from __future__ import annotations

import datetime as dt
import math
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any


def _held(root: Path, part: str) -> bool:
    """Whether a background worker holds a pass, which Python's reply then comes from (`review_pass.view`)."""
    from . import review_pass

    canonical = review_pass._canonical(root)  # noqa: SLF001
    with review_pass._LOCK:  # noqa: SLF001
        worker = review_pass._WORKERS.get(canonical)  # noqa: SLF001
        held = (canonical, part) in review_pass._HELD  # noqa: SLF001
    return held and worker is not None and worker.serving()


def _queue(order: tuple[str, ...], categories: tuple[str, ...], fix: str, namespace: str | None) -> dict[str, Any]:
    from . import attention

    return {
        "order": list(order),
        "k": attention._RRF_K,  # noqa: SLF001
        "severities": sorted(attention._SEVERITY_RANK, key=attention._SEVERITY_RANK.__getitem__),  # noqa: SLF001
        "fix": fix,
        "namespace": namespace,
        # `op_review_memory`'s limit without one.
        "default_limit": 25,
        # Another check's items can carry more than the queue gives (a stance, a pack, an entity's resolution).
        "foreign": [category for category in order if category not in categories],
    }


def _decisions(root: Path) -> dict[str, Any]:
    from . import context_refs, kbdir, memory_refs, review_state

    return {
        "file": str(review_state.state_path(root)),
        "version": review_state.SCHEMA_VERSION,
        "most_bytes": review_state._STATE_READ_LIMIT,  # noqa: SLF001
        "defaults": [list(row) for row in review_state.DEFAULT_DISPOSITIONS.items()],
        "offer_after": review_state.QUIET_OFFER_DISMISSALS,
        "review": review_state.REVIEW_PREFIX,
        "memory": memory_refs.REF_PREFIX,
        "source": f"{context_refs.SCHEME}://{context_refs.SOURCE}",
        "vault": f"{context_refs.SCHEME}://{context_refs.VAULT}",
        "sources": kbdir.managed_join("Sources/"),
    }


def _pages(root: Path) -> dict[str, Any]:
    """The marks of a page that holds a part of a Source, and the lifecycle class of each status."""
    from . import extraction_parts, lifecycle_statuses, read_engine_search_state

    statuses = read_engine_search_state._statuses(root)  # noqa: SLF001
    unknown = "unregistered"
    while unknown in statuses:
        unknown += "-"
    classes = {token: found.lifecycle_class for token, found in statuses.items()}
    return {
        "part_key": "part_of",
        "part_prefix": extraction_parts._PART_PREFIX,  # noqa: SLF001
        "statuses": {token: found for token, found in classes.items() if found is not None},
        "unregistered": lifecycle_statuses.Basis(root).classify(unknown).lifecycle_class,
        "unstated": lifecycle_statuses.canonical_class(None),
    }


def _keys(root: Path, predicate: Callable[[Any], bool]) -> list[str]:
    from . import note_types

    return sorted(note_types.Basis(root).keys(predicate))


def _breadth() -> dict[str, Any]:
    """What tells a page that covers much, which is expected to drift, and the areas that nobody rewrites."""
    from . import access, structure_promotion

    return {
        "suffixes": sorted(structure_promotion.BREADTH_SLUG_SUFFIXES),
        "tags": sorted(structure_promotion.BREADTH_TAGS),
        "append_only": sorted(area.casefold() for area in access.append_only_areas()),
    }


def _backlog(root: Path) -> dict[str, Any]:
    from . import (
        lifecycle_statuses,
        note_types,
        read_engine_suggest_state,
        source_corrections,
        source_coverage,
        source_taxonomy,
    )

    return {
        "category": "unprocessed_source",
        "custody": "custody_source",
        "captured": _keys(root, note_types.captured_source),
        "compiled": _keys(root, note_types.compiled),
        "episode": source_taxonomy.EPISODE_KIND,
        "superseded": "superseded",
        "live": "live",
        # `source_coverage._reason` of a page of each class.
        "reasons": {
            name: source_coverage._reason(name, True)  # noqa: SLF001
            for name in sorted(lifecycle_statuses.CLASSES - {"live"})
        },
        "missing": source_coverage.MISSING,
        "unclaimed": source_coverage.CLAIM_UNRESOLVED,
        # The areas of `source_closure.resolve_reference`.
        "claimed": ["Sources/", "Evidence/"],
        "hops": source_corrections.MAX_HOPS,
        "excerpt_chars": source_coverage.EXCERPT_CHARS,
        "listed": source_coverage.DERIVATIVES_LISTED,
        # The ages of `audit._check_unprocessed_sources`.
        "ages": [30, 90],
        "buckets": ["fresh", "aging", "stale"],
        "severities": ["info", "warn"],
        "coverage": read_engine_suggest_state._coverage(),  # noqa: SLF001
    }


def _uses(today: dt.date) -> dict[str, Any] | None:
    """What the logs say of each page, or None when Python's number for one is none that JSON has."""
    from . import audit

    counts = audit._stale_access_counts()  # noqa: SLF001
    events = audit._stale_access_events(today=today)  # noqa: SLF001
    decay, *_ = audit._stale_activation_params()  # noqa: SLF001
    if events is None:
        return {"counts": counts, "events": None}
    seen: dict[str, Any] = {}
    try:
        for key, uses in events.items():
            whole = audit._activation(uses, decay)  # noqa: SLF001
            if whole is not None and not math.isfinite(whole):
                return None
            seen[key] = [None if whole is None else [whole, round(whole, 4)], len(uses)]
    except (ArithmeticError, ValueError):
        return None
    return {"counts": counts, "events": seen}


def _stale(root: Path, today: dt.date) -> dict[str, Any]:
    from . import audit, note_types

    least_age, most_inbound, most_uses = audit._stale_thresholds()  # noqa: SLF001
    return {
        "category": "stale_review",
        "severity": "info",
        "types": _keys(root, note_types.stale_reviewed),
        # `Classification.recurrence_evidence`.
        "classes": ["live", "abandoned"],
        "listings": ["index.md", "log.md"],
        "catalogue": "Entities/index.md",
        **_breadth(),
        "least_age": least_age,
        "most_inbound": most_inbound,
        "most_uses": most_uses,
        "buckets": ["aging", "stale"],
        "uses": _uses(today),
    }


def _activation(root: Path) -> dict[str, Any]:
    from . import (
        note_types,
        read_engine_search_state,
        relation_registry,
        semantic_language_registry,
    )

    language = semantic_language_registry.load_registry(root)
    relations = relation_registry.load_registry(root)
    kinds = set(read_engine_search_state._units(root)["headings"].values())  # noqa: SLF001

    def asserts(kind: str, *categories: str | None) -> bool:
        return language.unit_has(semantic_language_registry.UnitTypes(kind, categories), "assertion")

    # A kind without the trait, by which a category shows whether it brings the trait itself.
    neutral = next((kind for kind in sorted(kinds) if not asserts(kind)), None)
    labels = {*language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases}
    return {
        "types": _keys(root, note_types.governed_endpoint),
        "live": "live",
        "listings": ["index.md", "log.md"],
        **_breadth(),
        "fields": [
            [field, binding.relation, relations.has(binding.relation, "plain_link")]
            for field, binding in relations.frontmatter_fields().items()
        ],
        "sources": sorted(relations.keys_with("sources")),
        "asserting": sorted(kind for kind in kinds if asserts(kind)),
        "asserting_labels": [] if neutral is None else sorted(
            label for label in labels if asserts(neutral, language.resolve_category(label).resolved)
        ),
    }


#: The modes that review what the audit finds, with the categories that each stands for.
AUDITED: dict[str, tuple[str, ...]] = {
    "relation-debt": ("relation_debt",),
    "contradiction": ("corpus_contradictions",),
}


def queue_day() -> dt.date:
    """The day by which `attention` judges its items and the audit's checks."""
    return dt.datetime.now(dt.UTC).date()


def queue_frame_state(vault_root: str | os.PathLike[str], mode: str) -> dict[str, Any]:
    """The frame's ``state.queue`` for one mode, with the part that the mode reads."""
    from . import activation, attention, layout, read_engine_suggest_state, review_pass

    root = Path(vault_root)
    today = queue_day()
    rules: dict[str, Any] | None
    if mode == "unprocessed-sources":
        name, rules, named = "unprocessed", _backlog(root), ("unprocessed_source",)
    elif mode == "stale":
        name, rules, named = "stale", _stale(root, today), ("stale_review",)
    elif mode == "activation":
        name, rules, named = "activation", _activation(root), activation.ACTIVATION_CATEGORIES
    elif mode in AUDITED:
        name, rules, named = mode.replace("-", "_"), None, AUDITED[mode]
    else:
        raise ValueError(f"the read engine has no queue for the mode {mode!r}")
    order, fix, namespace, part = attention.ATTENTION_CATEGORIES, attention._PROPOSED_FIX, None, review_pass.AUDIT  # noqa: SLF001
    if mode == "activation":
        order, fix, namespace, part = named, attention._ACTIVATION_FIX, "activation", review_pass.ACTIVATION  # noqa: SLF001
        # `effective_state` counts days by the local clock where its caller names no day.
        today = dt.date.today()
    # A page in the folder that a move left behind stands under two paths for the access file.
    served = not _held(root, part) and not layout.former_folder()
    if rules is not None and "uses" in rules:
        served = served and rules["uses"] is not None
        # A part that is not served carries nothing that the engine reads, and still has its shape.
        rules["uses"] = rules["uses"] or {"counts": None, "events": None}
    return {name: {
        "served": served,
        "today": today.isoformat(),
        "named": None if mode == "activation" else list(named),
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "queue": _queue(order, named, fix, namespace),
        "decisions": _decisions(root),
        "pages": _pages(root),
        "rules": rules,
    }}
