"""What a door states of the vault with a bind or an unbind of a project, as `src/schema/binding/mod.rs` reads it.

The registry of projects is a page of the store, and the engine reads it there. ``sha256`` says which text of it Python read.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from . import access, entity_recurrence, project_keys, vocabulary_topics
from .governance import lifecycle, policy
from .vocabulary import registry


def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, Any]:
    """The registry that the vault has, and the projects whose pages a topic carrier gives a topic."""
    root = Path(vault_root).resolve()
    page = project_keys.registry_relpath(root)
    held = store.execute("SELECT sha256 FROM store_pages WHERE path = ?", (page,)).fetchone()
    return {
        "is_open": _is_open(root),
        "page": page,
        "sha256": held and held[0],
        "carried": _carried(root),
        "entities": entity_recurrence.entities_prefix(),
    }


def _is_open(root: Path) -> bool:
    """Whether the owner sees every page and no rule could say otherwise."""
    _fingerprint, tiers, is_blocked = access._policy_state(root)  # noqa: SLF001
    return (
        policy.load(root).empty
        and not lifecycle.tombstoned_paths(root)
        and not is_blocked
        and not any(tiers.values())
    )


def _carried(root: Path) -> list[str] | None:
    """The projects that a project topic carrier names, or None where Python tells the caller of a bind why it knows none."""
    try:
        return sorted(project for project, topics in vocabulary_topics.project_carried_topics(root).items() if topics)
    except registry.RegistryError:
        return None
