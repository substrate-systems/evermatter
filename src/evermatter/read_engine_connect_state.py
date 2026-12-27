"""The ``state.connect`` part of the read engine's frame: what the owner's reads of ``connect_memory`` need to know.

The engine holds no type, folder, relation or notice of its own. Each value here comes from the function or constant
that ``commands.op_connect_memory`` uses; ``native/read-engine/src/connect/mod.rs`` names what it does with each. The
engine refuses when the ``search`` part of the same request names other overlay files.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any


def _links(root: Path) -> dict[str, Any]:
    """Whose links and mentions `inbound-links` reads, and what it says of a list that is not whole."""
    from . import entity_recurrence, epistemic_graph, kbdir, relation_registry, relayout_record

    return {
        "entities": entity_recurrence.entities_prefix(),
        "mention": relation_registry.NAME_MENTION_ORIGIN,
        "names": f"$.structural.{epistemic_graph._ENTITY_MENTION_NAMES}",  # noqa: SLF001
        "outcomes": dict(epistemic_graph._NAME_MENTIONS_OUTCOMES),  # noqa: SLF001
        "relayout": {
            "path": kbdir.managed_join(f"_Schema/{relayout_record.RECORD_NAME}"),
            "schema": relayout_record._SCHEMA_VERSION,  # noqa: SLF001
        },
    }


def _entities(root: Path) -> dict[str, Any]:
    """The entity types as `resolve-entity` resolves them."""
    from . import entity_types, kbdir, note_types

    registry = entity_types.load_entity_types(root)
    folder_tokens: dict[str, str] = {}
    for folder, definition in registry.by_folder.items():
        folder_tokens.setdefault(entity_types.normalize_entity_token(folder), definition.id)
    return {
        "root": kbdir.managed_join("Entities"),
        "most": 16,
        "hubs": list(note_types.entity_hub_keys()),
        "active": "active",
        "types": [
            {"id": held.id, "folder": held.folder, "family": registry.family_of(held.id) or held.id}
            for held in registry.active_definitions
        ],
        # An id wins over an alias of the same token.
        "names": {token: held.id for names in (registry.by_alias, registry.by_id) for token, held in names.items()},
        "folders": {folder: held.id for folder, held in registry.by_folder.items()},
        "folder_tokens": folder_tokens,
    }


def _written(value: Any) -> str:
    """A part of the reply as a text, because a frame's maps do not keep the order of their keys."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _relations(root: Path) -> dict[str, Any]:
    """The relation registry as `resolve-relation` shows it, and the words that a query is compared with."""
    from . import relation_registry, relation_vocabulary

    registry = relation_registry.load_registry(root)

    def exact(key: str) -> str | None:
        found = relation_vocabulary._exact_matches(registry, key)[0]  # noqa: SLF001
        if found["canonical"] != key:
            return None
        return _written({name: value for name, value in found.items() if name not in {"match", "requested_relation"}})

    def words(definition: relation_registry.RelationDefinition) -> list[tuple[str, list[str]]]:
        # The texts of `relation_vocabulary._candidate`, in its order.
        texts = (
            ("canonical", definition.key), ("description", definition.description), ("parent", definition.parent),
            ("inverse", definition.inverse), ("replacement", definition.replaced_by),
            *(("alias", alias) for alias in definition.aliases),
        )
        return [(source, sorted(set(relation_vocabulary._terms(text)))) for source, text in texts]  # noqa: SLF001

    # What no argument changes comes from a reply of the resolver itself.
    fixed = relation_vocabulary.resolve_relation(registry, query="-", limit=1)
    return {
        **{name: _written(fixed[name]) for name in ("core_vocabulary", "registry", "honest_outcomes")},
        "aliases": dict(registry.aliases),
        "exact": {key: exact(key) for key in (*registry.core, *registry.extensions)},
        "extensions": [
            {
                "canonical": definition.key,
                "definition": _written(relation_vocabulary._definition(registry, definition)),  # noqa: SLF001
                "words": words(definition),
            }
            for _, definition in sorted(registry.extensions.items())
        ],
    }


#: The registries of each vault with the overlays that they were read from, as `read_engine_search_state` keeps its own.
_KEPT: dict[Path, tuple[list[dict[str, str | None]], dict[str, Any], dict[str, Any]]] = {}


def _registries(root: Path) -> tuple[list[dict[str, str | None]], dict[str, Any], dict[str, Any]]:
    """The overlays of the vault with the entity types and the relations that they give."""
    from . import read_engine_search_state as search_state

    for _attempt in range(search_state._ATTEMPTS):  # noqa: SLF001
        overlays = search_state._overlays(root)  # noqa: SLF001
        kept = _KEPT.get(root)
        if kept is not None and kept[0] == overlays:
            return kept
        read = overlays, _entities(root), _relations(root)
        if overlays == search_state._overlays(root):  # noqa: SLF001
            _KEPT[root] = read
            return read
    raise search_state.OverlayMoved("a vocabulary overlay changed during each read")


def _defaults() -> dict[str, Any]:
    """`op_connect_memory`'s own parameters, so an argument that the engine does not read is known by its default."""
    from . import commands

    parameters = inspect.signature(commands.op_connect_memory).parameters
    return {name: held.default for name, held in parameters.items() if name != "vault_root"}


def connect_frame_state(root: Path) -> dict[str, Any]:
    """The part for a request on the vault at `root`, whose overlays the caller reads for `state.search` too."""
    from . import entity_types, relation_registry, relation_vocabulary
    from .vocabulary.contract import selected_admission_refusal

    def admitted(spec: Any, held: dict[str, Any]) -> dict[str, Any] | None:
        """None when this caller may not observe the registry: Python then refuses in its own words."""
        return held if selected_admission_refusal(root, spec) is None else None

    overlays, entities, relations = _registries(root)
    return {
        "overlays": overlays,
        "defaults": _defaults(),
        "limits": [
            relation_vocabulary.RELATION_CANDIDATE_LIMIT_MIN, relation_vocabulary.RELATION_CANDIDATE_LIMIT_MAX,
        ],
        "links": _links(root),
        "entities": admitted(entity_types.SPEC, entities),
        "relations": admitted(relation_registry.SPEC, relations),
    }
