"""What the save core takes from Python to name the Entities that its own save leaves.

A save that makes an Entity page, or changes the header of one, changes which words in other pages mention it. The core
reads the names from the pages that it writes, by the types that stand here (`entity_recurrence.registry_from_facts`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import entity_recurrence, entity_types, note_types
from .governance.principal import owner_local_producer
from .vocabulary import instances
from .vocabulary.registry import RegistryError


def stated(vault_root: Path) -> dict[str, Any] | None:
    """The types of Entities, or None for a vault whose pages may belong to several vocabularies.

    The core gives such a vault's Entities back, as it does a page that names a vocabulary of its own.
    """
    with owner_local_producer(vault_root, "entity_name_mentions"):
        try:
            if instances.configuration(vault_root) is not None:
                return None
        except instances.AssignmentRequired:
            pass  # `instances.page_scope` places every page of such a vault in the public vocabulary.
        try:
            registry = instances.DefinitionsSelection(vault_root, ("entity-types",)).snapshot("entity-types", None).typed
        except RegistryError:
            return None
    folders = {folder: entity_types.normalize_entity_token(folder) for folder in registry.by_folder}
    return {
        "prefix": entity_recurrence.entities_prefix(),
        "folders": sorted({definition.folder for definition in registry.active_definitions}),
        "hubs": sorted(note_types.entity_hub_keys()),
        "tokens": sorted({*registry.by_id, *registry.by_alias, *folders.values()}),
        "names": sorted(registry.by_folder),
        "skip": [entity_types.NAME_MENTIONS_FIELD, entity_types.NAME_MENTIONS_SKIP],
        "scope_field": "registry_scope",
    }
