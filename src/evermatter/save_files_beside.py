"""The census of the Markdown files that stand beside the store, kept for the next look.

The census (`semantic_contract._disk_page_census`) lists each folder of the vault and judges each name, which takes longer
the larger the vault is, and a save needs it twice. A name comes or goes only in a folder whose own stamp moves. So a later
look lists those folders alone, and takes the marks of the files that the census holds. Whether the store owns a page is
told by its path. Wherever that does not settle it, the census runs again."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import find_corpus, kbdir, semantic_contract, vault
from .governance import artifact_census
from .vault_store import ownership

Census = frozenset[tuple[Any, ...]]

#: For each vault of this process: how it is laid out, the listing of each folder, and the census taken after it.
_HELD: dict[Path, tuple[object, Mapping[str, Any], Census]] = {}


def census(vault_root: Path) -> Census | None:
    """What `semantic_contract._disk_page_census` gives now, None for a tree that it refuses."""
    if not find_corpus.store_serves(vault_root):
        return semantic_contract._disk_page_census(vault_root)  # noqa: SLF001
    layout, held = kbdir.managed_state(), _HELD.get(vault_root)
    # The folders first: a name that comes after them is a new one at the next look.
    folders = artifact_census.vault_listing(vault_root, "").listings
    found = _still(vault_root, folders, held[1], held[2]) if held is not None and held[0] == layout else None
    if found is None:
        found = semantic_contract._disk_page_census(vault_root)  # noqa: SLF001
    if found is None:
        _HELD.pop(vault_root, None)
    else:
        _HELD[vault_root] = layout, folders, found
    return found


def _still(vault_root: Path, folders: Mapping[str, Any], before: Mapping[str, Any], held: Census) -> Census | None:
    """The census with the marks that its files have now, or None where only a walk can tell."""
    owned, taken = ownership.page_classifier(), {entry[0] for entry in held}
    below = f"{key}/" if (key := kbdir.managed_root_key()) else None  # None: the managed folder is the vault itself
    try:
        for folder, listing in folders.items():
            old = before.get(folder)
            if old is listing:
                continue
            if _has_an_alias(vault_root / folder):
                return None
            for name in listing.files:
                # By what the census holds, not by the earlier names: a link that it left out may be a page now.
                path = f"{folder}/{name}" if folder else name
                if path in taken or not semantic_contract._markdown_name(name) or owned(path):  # noqa: SLF001
                    continue
                # The census leaves these out, but only beside the managed folder.
                if below is None or path.startswith(below) \
                        or ".sync-conflict-" not in name and not vault.in_excluded_scan_dir(path):
                    return None
        marks = {entry[0]: (vault_root / entry[0]).lstat() for entry in held}
    except OSError:  # a file or a folder went
        return None
    if not all(map(semantic_contract._lstat_is_page_file, marks.values())):  # noqa: SLF001
        return None
    return frozenset(semantic_contract._file_entry(path, info) for path, info in marks.items())  # noqa: SLF001


def _has_an_alias(folder: Path) -> bool:
    """Whether the folder holds anything but plain files and folders, which a listing leaves out or follows."""
    with os.scandir(folder) as entries:
        return any(
            semantic_contract._listing_is_reparse_folder(entry) if entry.is_dir(follow_symlinks=False)  # noqa: SLF001
            else not entry.is_file(follow_symlinks=False)
            for entry in entries)
