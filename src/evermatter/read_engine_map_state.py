"""The ``state.map`` part of the read engine's frame: what a viewer map reads beside the store.

The engine holds no limit, relation, status or page kind of its own. Each value here comes from the function or
constant that ``viewer_map.op_viewer_map`` uses, so the two cannot drift apart; ``native/read-engine/src/map/mod.rs``
names what it does with each. The engine reads no environment, so the limits are resolved here. A map also needs
``state.read`` and ``state.search``: the engine takes the vault, the overlays and the units' vocabulary from them.
"""

from __future__ import annotations

import inspect
import os
from datetime import UTC
from pathlib import Path
from typing import Any

from .read_engine_search_state import OverlayMoved, _overlays

#: How often the definitions are read again when an overlay changed under the read.
_ATTEMPTS = 3


def _limits() -> dict[str, int]:
    from . import traversal_profiles, viewer_map

    return {
        "pages": int(viewer_map._limit("EVERMATTER_VIEWER_MAP_MAX_INSPECTED_PAGES", viewer_map._MAX_PAGES)),  # noqa: SLF001
        "edges": int(viewer_map._limit("EVERMATTER_VIEWER_MAP_MAX_INSPECTED_EDGES", viewer_map._MAX_EDGES)),  # noqa: SLF001
        "source_bytes": viewer_map._SOURCE_BYTES,  # noqa: SLF001
        "summary_bytes": viewer_map._SUMMARY_BYTES,  # noqa: SLF001
        "preparation_bytes": viewer_map._PREPARATION_BYTES,  # noqa: SLF001
        "max_nodes": traversal_profiles.MAX_NODES,
        "max_edges": traversal_profiles.MAX_EDGES,
    }


def _relations(root: Path) -> dict[str, dict[str, Any]] | None:
    """Each relation as a page of this vault reads it.

    None when no one set of definitions holds for every page: a vocabulary cannot be selected, or the host assigns some
    pages one of their own.
    """
    from . import semantic_index, traversal_profiles
    from .vocabulary import instances

    try:
        if instances.configuration(root) is not None:
            return None
    except instances.AssignmentRequired:
        pass  # Version 1 assigns no vocabulary, so every page reads the public one.
    except (ValueError, OSError):
        return None
    selected = semantic_index.Interpretations(root).snapshots(None)
    if selected is None:
        return None
    registry = selected["snapshots"]["relations"].typed
    profile = traversal_profiles.load_profiles(root, registry=registry).resolve(None)
    return {
        definition.key: {
            "core": definition.core,
            "description": definition.description[:1000],
            "family": definition.family,
            "direction": definition.direction,
            "presentation_role": definition.presentation_role,
            "shown": traversal_profiles.relation_allowed(profile, definition),
            "origins": sorted(definition.origins),
            "source_kinds": sorted(definition.source_kinds),
            "target_kinds": sorted(definition.target_kinds),
            # The engine does not read a page's project, nor its type as the registry compares it.
            "placed": bool(definition.projects or definition.page_types),
        }
        for definition in (*registry.core.values(), *registry.extensions.values())
    }


def map_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.map``. The moment that it takes is the map's ``observed_at``."""
    from . import epistemic_graph, extraction_parts, note_types, semantic_kinds, viewer_map
    from .governance import egress, raw_protection
    from .vocabulary import instances

    root = Path(vault_root)
    observed_at = viewer_map.datetime.now(UTC).isoformat()
    for _attempt in range(_ATTEMPTS):
        overlays = _overlays(root)
        relations = _relations(root)
        if overlays == _overlays(root):
            break
    else:
        raise OverlayMoved("a vocabulary overlay changed during each read")
    defaults = inspect.signature(viewer_map.op_viewer_map).parameters
    return {
        "observed_at": observed_at,
        # The overlays that `relations` was read from. They must be those of `state.search`.
        "overlays": overlays,
        "relations": relations,
        # None: no rule, tombstone or collection can withhold a page from this caller.
        "whole": egress.release_walk_filter(root) is None,
        "limits": _limits(),
        "defaults": {name: defaults[name].default for name in ("max_nodes", "max_edges")},
        "parts": {
            "folder": extraction_parts.FOLDER_SUFFIX,
            "file": extraction_parts._PART_PREFIX,  # noqa: SLF001
            "marked": raw_protection.PREFIX,
        },
        "edges": {
            # The two ways of the graph protocol to say that a page's relation is not one of its registry.
            # nosemgrep: ep-word-set -- the closed outcomes that `relation_registry.resolve` emits
            "refused": ["unregistered", "scope_violation"],
            "candidate_kind": epistemic_graph.CANDIDATE_KIND,
            # A relation that a whole page states resolves as one that a unit states.
            # nosemgrep: ep-word-set -- the graph protocol's names of two producers
            "origins": {"markdown_relation": "semantic_relation"},
            "unit_origin": "semantic_relation",
            "page_kind": "file",
            "line_kind": semantic_kinds.compact_kind(),
        },
        "hubs": sorted(note_types.entity_hub_keys()),
        "instances": {"core": "core", "public": instances.PUBLIC_INSTANCE},
    }
