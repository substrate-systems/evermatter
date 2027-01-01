"""State what a save of a new Entity takes from the vault, as `src/note/hub/mod.rs` reads it.

The types of Entities, their fields and their folders come from the registry, so none of them stands in the engine. The
rest is what `resolve-entity` reads with, which finds the pages that have a name already.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import (
    entity_types,
    homes,
    indexes,
    kbdir,
    link,
    note_types,
    read_engine_client,
    relation_barrier,
    save_state_notes,
    vault,
    working_set_index,
)
from .governance import connector_boundary
from .vocabulary.registry import RegistryError

if TYPE_CHECKING:
    from .vault_store.read import StoreSnapshot

#: Stands for the name of the page while Python words an answer. No name that the engine takes holds it.
_NAME = "\ue000"


def basis(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The marks of all that `state` reads."""
    from . import save_state

    return (
        *save_state._entity_types(root, view),  # noqa: SLF001
        *save_state._listing(root, view),  # noqa: SLF001
        # A new folder takes the spelling of one that is there.
        save_state_notes.names_in(root, view, kbdir.managed_join(link.ENTITIES_FOLDER)),
        str(working_set_index.WorkingSetIndex(root).path),
        # The way a page is read has no mark of its own, and stating it costs little.
        json.dumps(read_engine_client.read_frame_state(root), sort_keys=True, default=str),
    )


def _rows(vault_root: Path, store: sqlite3.Connection, types: entity_types.EntityTypeRegistry) -> dict[str, tuple[list[str], str]]:
    """The rows of the vault's index that count a page of each type, and the row in the index of the Entities.

    A type is left out where one more page of it would change more than those counts.
    """
    pages = save_state_notes.index_pages(vault_root)
    held = {name: store.execute("SELECT body FROM store_pages WHERE path = ?", (pages[name],)).fetchone()
            for name in ("top", "entities")}
    if None in held.values():
        return {}
    text = {name: bytes(page[0]).decode("utf-8") for name, page in held.items()}
    home_set = homes.load(vault_root)
    owners = indexes._notes_owners(home_set, vault_root)
    areas = indexes._listing_areas(vault_root, owners)
    stored = indexes._stored_index_folders(
        areas.sources, areas.notes, areas.entities, vault_root=vault_root, only=areas.only) or {}
    counts = indexes._listing_counts(vault_root, areas, stored, home_set=home_set, registry=types)
    # Each count gets a number of its own, so that a listing drawn with them shows which rows it drives.
    numbers = itertools.count(10**9)
    marked = replace(counts, entities={name: next(numbers) for name in counts.entities})
    drawn = {name: indexes._render_listing(
        name, text[name], marked, vault_root=vault_root, owners=owners, registry=types).split("\n") for name in text}
    found = {}
    for name in marked.entities:
        top = save_state_notes._rows(text["top"], drawn["top"], marked.entities, name)
        row = _row(text["entities"].split("\n"), drawn["entities"], marked.entities[name])
        if top is not None and row is not None:
            found[name] = top, row
    return found


def _row(lines: list[str], drawn: list[str], number: int) -> str | None:
    """The one row that shows this count, without it. None where there is no such row or more than one."""
    end = f" ({number})"
    rows = [line.removesuffix(end) for line, was in zip(drawn, lines, strict=False) if line != was and line.endswith(end)]
    if len(drawn) != len(lines) or len(rows) != 1:
        return None
    return rows[0] if sum(line.startswith(f"{rows[0]} (") for line in lines) == 1 else None


def _affiliation(*, relations: bool) -> dict[str, object]:
    """What an answer says of an affiliation that is text."""
    return {
        "outcome": relation_barrier.affiliation_text_outcome(preview=False, relations=relations),
        "next": relation_barrier.affiliation_text_next_action(_NAME, relations=relations).split(_NAME),
    }


def _types(
    vault_root: Path, types: entity_types.EntityTypeRegistry, rows: Mapping[str, tuple[list[str], str]],
) -> dict[str, dict[str, Any]]:
    """Each active type whose pages the engine can place, count and describe."""
    found = {}
    for made in types.active_definitions:
        folder = link.entity_folder(vault_root, made)
        # Beside a folder that differs from it by its spelling alone Python steers the page there.
        if made.id not in rows or vault.folder_split_warnings(vault_root, folder):
            continue
        top, row = rows[made.id]
        allowed = {field: types.allowed_values(made.id, field) for field in made.optional_frontmatter}
        found[made.id] = {
            "folder": made.folder,
            "place": folder.relative_to(vault_root).as_posix(),
            "fields": [[field, None if values is None else list(values)] for field, values in allowed.items()],
            "rows": top,
            "row": row,
        }
    return found


def _named(types: entity_types.EntityTypeRegistry) -> dict[str, Any]:
    """The types as `entity_candidates.resolve_entity_candidate` goes by them, which finds the Entities of a name."""
    folder_tokens: dict[str, str] = {}
    for folder, made in types.by_folder.items():
        folder_tokens.setdefault(entity_types.normalize_entity_token(folder), made.id)
    return {
        "root": kbdir.managed_join(link.ENTITIES_FOLDER),
        "hubs": list(note_types.entity_hub_keys()),
        "active": "active",
        "types": [
            {"id": made.id, "folder": made.folder, "family": types.family_of(made.id) or made.id}
            for made in types.active_definitions
        ],
        # An id wins over an alias of the same token.
        "names": {token: made.id for names in (types.by_alias, types.by_id) for token, made in names.items()},
        "folders": {folder: made.id for folder, made in types.by_folder.items()},
        "folder_tokens": folder_tokens,
    }


def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, Any]:
    """Without a type in it the engine gives each call back: for a vault with instances of its registries, or with a
    registry that Python cannot read."""
    try:
        types = entity_types.load_entity_types(vault_root)
        find = _named(types)
        is_public = connector_boundary.read_requirement(vault_root) is None
    except RegistryError:
        return {}
    return {
        "find": find,
        "read": read_engine_client.read_frame_state(vault_root),
        "types": _types(vault_root, types, _rows(vault_root, store, types)) if is_public else {},
        "snapshot": types.fingerprint,
        "aliases": link.MAX_ALIASES,
        "alias_chars": link.MAX_ALIAS_CHARS,
        "names_index": str(working_set_index.WorkingSetIndex(vault_root).path),
        "affiliation": [_affiliation(relations=False), _affiliation(relations=True)],
    }
