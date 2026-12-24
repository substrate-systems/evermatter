"""State where a caller may put a page of its own, as `src/note/file.rs` reads it.

Each check of `create_file.create_file` that decides by the folder alone runs here once, on a name that no page has. A
folder with any answer but a plain yes is left out, and the engine gives a page there back.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import (
    access,
    entity_candidates,
    homes,
    indexes,
    memory_refs,
    note_types,
    page_fields,
    page_lineage,
    relation_registry,
    sensitivity_classes,
    vault,
    vault_skills,
)
from .governance import connector_boundary
from .kbdir import managed_relative, managed_root_rel
from .reserved_paths import ReservedPathLeafError, inspect_generic_path

#: The name of no page, by which a folder is asked about.
_PROBE = "Page that is not there.md"
#: The keys of a verdict on a page, of a manifest's saved views, and of a row of a collection. The page schema fixes them.
_WORKED_OUT = frozenset({"outcome", "views", "schema_version"})


def on_disk(vault_root: Path) -> tuple[str, ...]:
    """Every folder below the managed root that a page of the caller may stand in, as far as names say.

    A folder of a skill, a hidden one, one that a system owns and one that is a link are left out with all below them,
    and one with a Markdown ending in capitals alone, which no list of the state's other parts has.
    """
    managed = managed_root_rel()
    found, waiting = [], [(managed, vault_root / managed)]
    while waiting:
        rel, folder = waiting.pop()
        try:
            with os.scandir(folder) as entries:
                listed = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
        except OSError:
            continue
        names = [name for name, _is_folder in listed]
        if vault_skills.SKILL_FILE in names:
            continue
        if rel not in ("", ".", managed) and not any(
                name.casefold().endswith(".md") and not name.endswith(".md") for name in names):
            found.append(rel)
        for name, is_folder in listed:
            below = name if rel in ("", ".") else f"{rel}/{name}"
            if is_folder and not name.startswith((".", "_")) and vault.in_append_only_tree(below) is None:
                waiting.append((below, folder / name))
    return tuple(sorted(found))


def _takes(vault_root: Path, folder: str) -> bool:
    """Whether `create_file` files a page there and says nothing about the folder."""
    path = f"{folder}/{_PROBE}"
    if vault.respell_new_path(vault_root, path) != path or access.writable_reason(vault_root, path) is not None \
            or vault.in_curated_tree(path) or vault_skills.in_skill_folder(vault_root, path) \
            or vault.folder_split_warnings(vault_root, vault_root / folder):
        return False
    try:
        connector_boundary.require_create(vault_root, path)
        inspect_generic_path(vault_root, path)
    except ReservedPathLeafError as error:
        return error.code == "MISSING"
    except ValueError:
        return False
    return False


def _counted(folder: str, owners: tuple[indexes._NotesOwner, ...]) -> tuple[str | None, str | None] | None:
    """What the index pages count a page there under: the row of a type, and the folder below that type's own
    (`indexes.compute_subindex_writes`). None for a folder that the index of the notes counts without a type."""
    parent, parts = note_types.compiled_parent(), tuple(managed_relative(f"{folder}/").strip("/").split("/"))
    below = parts[len(parent):]
    if parts[:len(parent)] != parent:
        return None, None
    if not below or (owner := indexes._owner_of(owners, below)) is None:
        return None if parent else (None, None)
    return owner.token, below[1] if len(below) > 1 else None


def folders(vault_root: Path) -> dict[str, tuple[str | None, str | None]]:
    owners = indexes._notes_owners(homes.load(vault_root), vault_root)
    counted = {folder: _counted(folder, owners) for folder in on_disk(vault_root) if _takes(vault_root, folder)}
    return {folder: row for folder, row in counted.items() if row is not None}


def state(vault_root: Path) -> dict[str, object]:
    basis = note_types.Basis(vault_root)
    # A page with one of these is checked, bound or named by its value, whatever the value is.
    kept = {
        *page_lineage.FIELDS, *memory_refs.IDENTITY_KEYS, *vault.EXCLUDED_FRONTMATTER_FIELDS,
        *entity_candidates.alias_fields(), sensitivity_classes.FIELD, *_WORKED_OUT,
    }
    # One of these leads to other pages, and says nothing while it is empty.
    leading = {*page_fields.pointer_fields(vault_root), *relation_registry.load_registry(vault_root).frontmatter_fields()}
    return {
        "folders": folders(vault_root),
        "manifests": sorted(basis.keys(note_types.collection_manifest)),
        "kept": sorted({name.strip().casefold() for name in kept}),
        "leading": sorted({name.strip().casefold() for name in leading}),
    }
