"""What a read of one review item, or of the review's settings, reads of the worker beside ``state.read``.

``frame_state`` gives the parts of the frame's ``state`` for one mode, and the names of the files beside the store that
the engine then reads. The mode is the one of ``op_review_memory``, or ``CONTEXT`` for ``op_review_item_context``, which has
no mode of its own. Each value comes from the constant or function that the worker's own read uses, so the two cannot
drift apart; ``native/read-engine/src/review/{dispositions,item,context}.rs`` name what they do with each.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

#: The settings of the review (`op_review_memory`).
DISPOSITIONS = "dispositions"
#: One review item by its reference (`op_review_memory`).
ITEM = "item"
#: What a review item rests on (`op_review_item_context`).
CONTEXT = "item-context"

#: The most bytes that the engine reads of the stored due entries. A larger file stays with Python. An allowance.
MOST_STORED_BYTES = 256 * 1024 * 1024


def frame_state(vault_root: Path, mode: str, ref: Any = None) -> tuple[dict[str, Any], list[str]]:
    """The parts of ``state`` for this mode, and the files that the frame grants for it.

    ``ref`` is the reference that the caller gave. It only spares the parts of another kind of item: the engine tells the
    kind itself, and refuses a frame that does not have its part.
    """
    root = Path(vault_root)
    if mode == DISPOSITIONS:
        part = _dispositions(root)
        return {DISPOSITIONS: part}, [part["sidecar"]["file"]]
    if mode == ITEM:
        from . import read_engine_upkeep_state, review_state, upkeep

        proposal = isinstance(ref, str) and upkeep.is_upkeep_ref(ref)
        parts: dict[str, Any] = {"review_item": {
            "review": review_state.REVIEW_PREFIX, "upkeep": upkeep.UPKEEP_PREFIX, "signals": None if proposal else _signals(root)}}
        if not proposal:
            return parts, []
        parts["upkeep"] = read_engine_upkeep_state.upkeep_frame_state(root)
        return parts, [parts["upkeep"]["sidecar"]["file"]]
    if mode == CONTEXT:
        from . import read_engine_review_state, read_engine_search_state, upkeep

        parts, files = frame_state(root, ITEM, ref)
        parts["review_context"] = _context(root)
        if not (isinstance(ref, str) and upkeep.is_upkeep_ref(ref)):
            parts["search"] = read_engine_search_state.search_frame_state(root)
            parts["review"] = read_engine_review_state.review_frame_state()
        return parts, files
    raise ValueError(f"the read engine has no review item for the mode {mode!r}")


def _stored(root: Path) -> dict[str, Any]:
    """Where the stored due entries are, and whether this process has written what its own readers read."""
    from . import due_state, due_state_queue

    projection = due_state_queue._held(root)  # noqa: SLF001
    written = True
    if projection is not None:
        with projection.lock:
            # Before the first write of a process its payload is the one that it read from the file.
            untouched = projection.saved_payload is None and projection.version <= 1 and projection.publishes == 0
            written = projection.loaded and projection.to_save is None and (
                untouched or projection.published is projection.saved_payload)
    return {
        "main": str(due_state.state_path(root)),
        "side": str(due_state.side_path(root)),
        "covered": str(due_state_queue._covered_path(root)),  # noqa: SLF001
        "version": due_state.SCHEMA_VERSION,
        "side_family": due_state.SIDE_FAMILY,
        "most_bytes": MOST_STORED_BYTES,
        "queued": projection is not None,
        "written": written,
    }


def _signals(root: Path) -> dict[str, Any]:
    """What a finding is checked by on its own page, and what its item says of it."""
    from . import attention, due_state, layout, read_engine_audit_state, read_engine_suggest_state
    from .read_engine_queue_state import _decisions, _queue

    checked = ("prediction_window", "question_aging", *due_state.DELTA_DEFECTS)
    audit = read_engine_audit_state.audit_frame_state(root, checked)
    # `attention` counts days in UTC, and an audit by the local clock.
    audit["common"]["today"] = dt.datetime.now(dt.UTC).date().isoformat()
    order = attention.ATTENTION_CATEGORIES
    return {
        "served": not layout.former_folder(),
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "audit": audit,
        "queue": _queue(order, order, attention._PROPOSED_FIX, None),  # noqa: SLF001
        "decisions": _decisions(root),
        "stored": _stored(root),
        "defects": sorted({defect for defects in due_state.DELTA_DEFECTS.values() for defect in defects}),
    }


def _dispositions(root: Path) -> dict[str, Any]:
    from . import dreamer_store, due_state, envelope, review_state
    from .read_engine_queue_state import _decisions

    _since, now, _stated = review_state.effect_window()
    return {
        "decisions": _decisions(root),
        "stored": _stored(root),
        "sidecar": {"file": dreamer_store.SIDECAR_NAME, "schema": str(dreamer_store.SCHEMA_VERSION)},
        "window": {
            "now": now.isoformat(),
            "default": review_state.EFFECT_WINDOW_DAYS,
            "least": review_state.EFFECT_WINDOW_MIN_DAYS,
            "most": review_state.EFFECT_WINDOW_MAX_DAYS,
        },
        "registered": sorted(review_state.registered_families()),
        "reason_codes": list(review_state.REASON_CODES),
        "family": review_state.FAMILY_PREFIX,
        "counted_empty": due_state.EPISODE_BACKLOG,
        "envelope": json.dumps(envelope.resolved(), ensure_ascii=False, separators=(",", ":")),
    }


def _context(root: Path) -> dict[str, Any]:
    """The bounds of a context, and what each of its sections goes by."""
    import inspect

    from . import commands, dreamer_store, preserve, review_context, upkeep

    bounds = [name for name in inspect.signature(review_context.assemble).parameters if name.startswith("max_")]
    asked = inspect.signature(commands.op_review_item_context).parameters
    # Python bounds a limit inside a function, so ask that function what is left of a limit that is too large.
    most = review_context._limits(**dict.fromkeys(bounds, 2**62))  # noqa: SLF001
    return {
        "limits": {name: {"default": asked[name].default, "most": most[name]} for name in bounds},
        "proposal": {
            "subject_chars": upkeep.CONTEXT_SUBJECT_CHARS,
            "evidence_chars": upkeep.CONTEXT_EVIDENCE_CHARS,
            "evidence": dreamer_store.EVIDENCE_CAP,
        },
        "safe": sorted(review_context._SAFE_FRONTMATTER),  # noqa: SLF001
        "evidence_fields": list(review_context._EVIDENCE_FIELDS),  # noqa: SLF001
        "pointer_field": review_context._ARTIFACT_POINTER_FIELD,  # noqa: SLF001
        "notes_suffix": preserve.MARKDOWN_NOTES_SUFFIX,
        "graph": _graph(root),
    }


def _graph(root: Path) -> dict[str, Any]:
    """Which relations a context follows, in which order, and what a graph row was read from."""
    from . import (
        epistemic_graph,
        relation_registry,
        semantic_index,
        semantic_kinds,
        semantic_language_registry,
        traversal_profiles,
    )

    registry = relation_registry.load_registry(root)
    profiles = traversal_profiles.load_profiles(root, registry=registry)
    # The shipped profile, which no file of the vault can change.
    profile = profiles.resolve(None)
    relations = {}
    for key, definition in {**registry.core, **registry.extensions}.items():
        place, _key = epistemic_graph._edge_priority({"relation_type": key}, profile, registry)  # noqa: SLF001
        relations[key] = {
            "label": relation_registry.display_label(registry, key),
            "place": place,
            "followed": traversal_profiles.relation_allowed(profile, definition),
            # A relation that holds only for some projects or kinds of page: Python decides it.
            "scoped": bool(definition.projects or definition.page_types or definition.source_kinds or definition.target_kinds),
            "origins": sorted(definition.origins),
        }
    language_hash, relation_hash = semantic_index._registry_hashes(  # noqa: SLF001
        semantic_language_registry.core_registry(), relation_registry.core_registry())
    return {
        "relations": relations,
        "unplaced": len(profile.priority),
        "statuses": [status for status in ("core", "alias", "extension", "deprecated", "scope_violation", "unregistered")
                     if relation_registry.traversable_resolution_status(status)],
        "both_ways": profile.direction == "both",
        "most_nodes": min(profile.max_nodes, traversal_profiles.MAX_NODES),
        "most_edges": min(profile.max_edges, traversal_profiles.MAX_EDGES),
        "inspected": epistemic_graph.EDGE_INSPECTION_MULTIPLIER,
        "compact_kind": semantic_kinds.compact_kind(),
        "generation": {
            "schema": semantic_index._GENERATION_SCHEMA,  # noqa: SLF001
            "language_registry_hash": language_hash,
            "relation_registry_hash": relation_hash,
        },
    }
