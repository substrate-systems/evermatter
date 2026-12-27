"""The ``state.graph_context`` part of the read engine's frame: what the owner's ``graph-context`` and ``context`` reads
of ``connect_memory`` need to know.

The engine holds no relation, type, profile, heading or bound of its own. Each value here comes from the registry, the
function or the constant that ``memory_context.assemble_context`` and what it calls use;
``native/read-engine/src/connect/graph/mod.rs`` and ``connect/context/mod.rs`` name what they do with each. A part that
the engine shows whole goes as a text, because a frame's maps do not keep the order of their keys.
"""

from __future__ import annotations

import json
import os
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
    """The entity types as a hub page and a family filter resolve in them."""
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


#: The registries of each vault with the overlays that they were read from, as `read_engine_connect_state` keeps its own.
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


def _pack() -> dict[str, Any]:
    """The bounds of a context pack, and the headings whose first lines it quotes."""
    from . import context_pack as pack
    from . import semantic_units

    def cap(name: str, default: int) -> int:
        return max(0, pack._resolve_cap(None, f"EVERMATTER_PACK_{name}", default))  # noqa: SLF001

    return {
        "sections": sorted(pack.RECOGNIZED_SECTIONS),
        "rows": list(semantic_units.UNIT_ROW_KEYS),
        "claim_chars": cap("CLAIM_CHARS", pack._DEFAULT_CLAIM_CHARS),  # noqa: SLF001
        "units_per_page": cap("MAX_UNITS_PER_PAGE", pack._DEFAULT_MAX_UNITS_PER_PAGE),  # noqa: SLF001
        "units": cap("MAX_UNITS", pack._DEFAULT_MAX_UNITS),  # noqa: SLF001
        "unit_chars": cap("UNIT_CHARS", pack._DEFAULT_UNIT_CHARS),  # noqa: SLF001
        "total_chars": cap("MAX_UNIT_TOTAL_CHARS", pack._DEFAULT_MAX_UNIT_TOTAL_CHARS),  # noqa: SLF001
        "tags": pack._MAX_UNIT_TAGS,  # noqa: SLF001
        "tag_chars": pack._MAX_UNIT_TAG_CHARS,  # noqa: SLF001
        "context_chars": pack._MAX_UNIT_CONTEXT_CHARS,  # noqa: SLF001
        "row_chars": pack._MAX_UNIT_ROW_CHARS,  # noqa: SLF001
        "relations": pack._MAX_UNIT_RELATIONS,  # noqa: SLF001
        "target_chars": pack._MAX_UNIT_RELATION_TARGET_CHARS,  # noqa: SLF001
        "raw_chars": pack._MAX_UNIT_RELATION_RAW_CHARS,  # noqa: SLF001
        "provenance": pack._MAX_PARENT_PROVENANCE,  # noqa: SLF001
        "provenance_chars": pack._MAX_PARENT_PROVENANCE_CHARS,  # noqa: SLF001
        "metadata": pack._MAX_LEGACY_METADATA,  # noqa: SLF001
        "metadata_key_chars": pack._MAX_LEGACY_METADATA_KEY_CHARS,  # noqa: SLF001
        "metadata_value_chars": pack._MAX_LEGACY_METADATA_VALUE_CHARS,  # noqa: SLF001
        "section_lines": pack._SECTION_MAX_LINES,  # noqa: SLF001
        "section_chars": pack._SECTION_CHARS,  # noqa: SLF001
        "max_sections": pack._MAX_SECTIONS,  # noqa: SLF001
        "outline": pack._MAX_OUTLINE,  # noqa: SLF001
        "lede_chars": pack._NEIGHBOR_LEDE_CHARS,  # noqa: SLF001
    }


def _matrix_waits(root: Path) -> bool:
    """Whether a pack would say that the embedding matrix still loads (`context_pack._tension_pairs`).

    Only the worker's memory knows it. This looks and starts no load.
    """
    from . import cloud_cell, corpus_aware, readiness

    if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS") or not readiness.runtime_managed():
        return False
    if cloud_cell.resource_policy() == "service-v1":
        return False
    if corpus_aware._contradiction_floor() >= corpus_aware._dup_threshold():  # noqa: SLF001
        return False
    try:
        from . import embeddings, recall_policy

        index = embeddings.get_embedding_index(root)
        if not index.path.exists():
            return False
        identity = recall_policy.recall_policy_identity(root)
        return index._serve_resident(identity) is None and index._serve_lagging(identity) is None  # noqa: SLF001
    except Exception:  # noqa: BLE001 -- a worker that cannot tell answers the read itself
        return True


def graph_context_frame_state(root: Path) -> dict[str, Any]:
    """The part for a request on the vault at `root`, whose overlays the caller reads for `state.search` too."""
    from . import (
        epistemic_graph,
        kbdir,
        media_readings,
        preserve,
        relation_registry,
        traversal_profiles,
    )

    overlays, registries = _registries(root)
    return {
        "overlays": overlays,
        **registries,
        # The profiles have a file of their own, which is no overlay of the vocabulary.
        "traversal": _profiles(root, relation_registry.load_registry(root)),
        "candidate": {"kind": epistemic_graph.CANDIDATE_KIND, "status": epistemic_graph.CANDIDATE_STATUS},
        "bounds": [traversal_profiles.MAX_DEPTH, traversal_profiles.MAX_NODES, traversal_profiles.MAX_EDGES],
        "inspections": epistemic_graph.EDGE_INSPECTION_MULTIPLIER,
        "rows": epistemic_graph._VIEW_ROW_LIMIT,  # noqa: SLF001
        "log": kbdir.managed_join("log.md"),
        # A page with one of these can hold the readings of an original, which a context leaves out of its text.
        "readings": ["media_type", media_readings.COUNT_FIELD, preserve.OCR_CONFIDENCE_FIELD],
        "pack": _pack(),
        "matrix_waits": _matrix_waits(root),
    }
