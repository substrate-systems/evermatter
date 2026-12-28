"""The ``state.graph_context`` part of the read engine's frame: what the owner's question for the neighbourhood of a page
or of units (``commands.op_graph_context``) needs to know.

The engine holds no relation, type, profile, label or bound of its own. Each value here comes from the registry, the
function or the constant that ``epistemic_graph.graph_context`` and what it calls use;
``native/read-engine/src/graph/mod.rs`` names what it does with each. A part that the engine shows whole goes as a text,
because a frame's maps do not keep the order of their keys.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any


def _written(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _relations(registry: Any) -> dict[str, Any]:
    """The relation registry as an edge and a query of the graph resolve in it."""
    from . import relation_registry

    return {
        "core_version": registry.core_version,
        "extension_hash": registry.extension_hash,
        "aliases": dict(registry.aliases),
        "core_prefix": relation_registry.CORE_PREFIX,
        "definitions": {
            key: {
                "family": held.family, "parent": held.parent, "core": held.core, "status": held.status,
                "replaced_by": held.replaced_by, "last": registry.terminal_replacement(key),
                "label": relation_registry.display_label(registry, key),
                "projects": sorted(held.projects), "page_types": sorted(held.page_types),
                "source_kinds": sorted(held.source_kinds), "target_kinds": sorted(held.target_kinds),
                "origins": sorted(held.origins), "predecessors": sorted(registry.predecessors(key)),
            }
            for key, held in {**registry.extensions, **registry.core}.items()
        },
    }


def _entities(root: Path) -> dict[str, Any]:
    """The entity types as a hub page resolves in them."""
    from . import entity_types, note_types

    registry = entity_types.load_entity_types(root)
    tokens: dict[str, str] = {}
    for folder, held in registry.by_folder.items():
        tokens.setdefault(entity_types.normalize_entity_token(folder), held.id)
    names = {token: held.id for of in (registry.by_alias, registry.by_id) for token, held in of.items()}
    folders = {folder: held.id for folder, held in registry.by_folder.items()}
    return {
        "fingerprint": registry.fingerprint,
        "hubs": list(note_types.entity_hub_keys()),
        # An id wins over an alias of the same token.
        "names": names,
        "folders": folders,
        "folder_tokens": tokens,
        "families": {held: registry.family_of(held) for held in sorted({*names.values(), *folders.values()})},
    }


def _labels(language: Any) -> dict[str, dict[str, str]]:
    """The category and the kind that each label names in a query of units. Any other label names itself."""
    from . import semantic_language_registry

    def named(labels: set[str], resolve: Any) -> dict[str, str]:
        found = {label: resolve(label) for label in sorted(labels)}
        return {label: held.resolved or held.key for label, held in found.items()}

    return {
        "categories": named({*language.core_categories, *language.core_category_aliases, *language.categories,
                             *language.category_aliases}, language.resolve_category),
        "kinds": named({*semantic_language_registry._core_heading_aliases(), *language.core_kinds,  # noqa: SLF001
                        *language.kinds, *language.kind_aliases, *language._kind_labels()[1]},  # noqa: SLF001
                       language.resolve_kind),
    }


def _profiles(root: Path, relations: Any) -> dict[str, Any]:
    """Each traversal profile, and the file that states the vault's own."""
    from . import kbdir, traversal_profiles

    held = traversal_profiles.load_profiles(root, registry=relations)
    path = traversal_profiles.profile_path(root)
    return {
        "path": kbdir.managed_join(path.relative_to(kbdir.managed_root(root)).as_posix()),
        # The registry hashes the file as text, which is the hash of its bytes; without a file it says so in a word.
        "sha256": None if held.content_hash == "none" else held.content_hash,
        "hash": held.content_hash,
        "default": held.resolve(None).name,
        "profiles": {
            name: {
                "shown": _written(profile.as_dict()),
                "families": sorted(profile.families),
                "relations": sorted(profile.relations),
                "excluded": sorted(profile.excluded_relations),
                "direction": profile.direction,
                "priority": list(profile.priority),
                "extensions": profile.include_extensions,
                "bounds": [profile.max_depth, profile.max_nodes, profile.max_edges],
            }
            for name, profile in held.profiles.items()
        },
    }


#: The registries of each vault, with the overlays that they were read from.
_KEPT: dict[Path, tuple[list[dict[str, str | None]], dict[str, Any]]] = {}


def _registries(root: Path) -> tuple[list[dict[str, str | None]], dict[str, Any]]:
    from . import read_engine_search_state as search_state
    from . import (
        read_engine_unit_state,
        relation_registry,
        semantic_index,
        semantic_language_registry,
    )

    for _attempt in range(search_state._ATTEMPTS):  # noqa: SLF001
        overlays = search_state._overlays(root)  # noqa: SLF001
        kept = _KEPT.get(root)
        if kept is not None and kept[0] == overlays:
            return kept
        language, relation = semantic_index._registry_hashes(  # noqa: SLF001
            semantic_language_registry.core_registry(), relation_registry.core_registry(),
        )
        read = overlays, {
            "relations": _relations(relation_registry.load_registry(root)),
            "entities": _entities(root),
            "units": read_engine_unit_state.state(root),
            "labels": _labels(semantic_language_registry.load_registry(root)),
            "generation": {
                "schema": semantic_index._GENERATION_SCHEMA,  # noqa: SLF001
                "language_registry_hash": language,
                "relation_registry_hash": relation,
            },
        }
        if overlays == search_state._overlays(root):  # noqa: SLF001
            _KEPT[root] = read
            return read
    raise search_state.OverlayMoved("a vocabulary overlay changed during each read")


def graph_context_frame_state(root: Path) -> dict[str, Any]:
    """The part for a request on the vault at `root`, whose overlays the caller reads for `state.search` too."""
    from . import commands, epistemic_graph, relation_registry, traversal_profiles

    overlays, registries = _registries(root)
    arguments = inspect.signature(commands.op_graph_context).parameters
    return {
        "overlays": overlays,
        "defaults": {name: held.default for name, held in arguments.items() if name != "vault_root"},
        **registries,
        # The profiles have a file of their own, which is no overlay of the vocabulary.
        "traversal": _profiles(root, relation_registry.load_registry(root)),
        "candidate": {"kind": epistemic_graph.CANDIDATE_KIND, "status": epistemic_graph.CANDIDATE_STATUS},
        "bounds": [traversal_profiles.MAX_DEPTH, traversal_profiles.MAX_NODES, traversal_profiles.MAX_EDGES],
        "inspections": epistemic_graph.EDGE_INSPECTION_MULTIPLIER,
        "rows": epistemic_graph._VIEW_ROW_LIMIT,  # noqa: SLF001
    }
