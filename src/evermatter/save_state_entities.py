"""State which types of Entity each end of a relation takes, as `src/note/entity.rs` reads it.

`relation_endpoints.fits` gives each answer, for each registered type on its own, so a narrower type and one that the
vault adds stand in the lists by name and the engine follows no chain of types.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from . import entity_types, relation_endpoints, relation_registry
from .vocabulary import instances, registry


def _spellings(types: entity_types.EntityTypeRegistry) -> dict[str, str]:
    """Each name of a type as `normalize_entity_token` leaves it, with the type that `EntityTypeRegistry.resolve` finds.

    A name that two folders share is left out: which of them it means then hangs on how a page spells it.
    """
    owners: dict[str, set[str]] = {}
    for definition in types.by_folder.values():
        owners.setdefault(entity_types.normalize_entity_token(definition.folder), set()).add(definition.id)
    names = {*types.by_id, *types.by_alias, *(name for name, ids in owners.items() if len(ids) == 1)}
    found = {name: types.resolve(name) for name in names if name}
    return {name: definition.id for name, definition in found.items() if definition is not None}


def _taken(tokens: tuple[str, ...], types: entity_types.EntityTypeRegistry) -> dict[str, list[str]]:
    """The types whose pages one end takes, and those of which the registry cannot say it. Any other type does not fit."""
    kinds = {name: relation_endpoints.PageKind(relation_endpoints.ENTITY_ROLE, name) for name in types.active_ids}
    answers = {name: relation_endpoints.fits(tokens, kind, types) for name, kind in kinds.items()}
    return {"fits": sorted(name for name, fits in answers.items() if fits),
            "open": sorted(name for name, fits in answers.items() if fits is None)}


def ends(
    relations: relation_registry.RelationRegistry, types: entity_types.EntityTypeRegistry,
) -> dict[str, dict[str, dict[str, list[str]]]]:
    """What each shipped relation with declared endpoints takes at its two ends."""
    declared = {key: relations.endpoints_of(key) for key in relations.core}
    return {key: {side: _taken(endpoints.side(side), types) for side in relation_endpoints.SIDES}
            for key, endpoints in declared.items() if endpoints is not None}


def stated(vault_root: Path, relations: relation_registry.RelationRegistry) -> dict[str, object] | None:
    """None where the vault's own types cannot be read: Python then knows only the shipped ones."""
    try:
        selected = instances.select(vault_root, entity_types.SPEC)
        held = registry.load(selected, vault_root)
    except registry.RegistryError:
        return None
    text = held.overlay_text
    return {
        "role": relation_endpoints.ENTITY_ROLE,
        "types": _spellings(held.typed),
        "relations": ends(relations, held.typed),
        # The page that adds the vault's own types, by which the engine sees that this is still what it says.
        "overlay": [selected.overlay(vault_root).relative_to(vault_root).as_posix(),
                    None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()],
    }
