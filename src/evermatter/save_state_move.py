"""State what a move of a page takes from the vault, as `src/moves/mod.rs` reads it.

The engine decides on the pages itself. It gives back each call that this part says it cannot answer for: an end that is
not a page's own place, a page whose original may be kept away from its path, a name that no file may have, and a file with a
link that the store has not read yet.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from . import access, page_names, reserved_paths, source_taxonomy, vault
from .collection_store import connection
from .vault_store import ownership, targets

#: The operation of the write door that reads this part.
OPERATION = "files.move"


def at(vault_root: Path, call: Mapping[str, Any]) -> dict[str, object]:
    """The part as the vault says it now for this call. It is read for each move, since no mark tells that a file came to
    the vault."""
    arguments = call.get("arguments")
    with closing(connection.open_reader(connection.store_path(vault_root), governed=False)) as store:
        return {**state(vault_root, store), "ends": ends(vault_root, arguments if isinstance(arguments, Mapping) else {})}


def ends(vault_root: Path, arguments: Mapping[str, Any]) -> list[str]:
    """The paths of the move, of its two, at which a page of the vault may stand. The engine moves between these alone."""
    found = []
    try:
        old = page_names.resolve_reference(vault_root, arguments["old_path"])
        for path in (old, arguments["new_path"]):
            if is_place_of_a_page(vault_root, rel := targets.relative(vault_root, path)):
                found.append(rel)
    except (KeyError, ValueError, vault.VaultPathError):  # Python meets the same fault again and words it
        return []
    return found


def is_place_of_a_page(vault_root: Path, path: str) -> bool:
    """Whether a page may leave ``path`` or come to it. Python refuses a reserved place, a place that the store does not
    hold, such as a collection's, and the file of the access rules."""
    return (
        not reserved_paths.classify_logical(path).blocked
        and ownership.classify(path) is ownership.Ownership.PAGE
        and access.rules_refusal(vault_root, path, None) is None
    )


def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
    """What the store does not say. A walk of the vault finds the files beside it, as Python's own move does it."""
    from . import lexstore, originals, preserve
    from .governance import raw_protection

    return {
        "searchable": lexstore._usable(),  # noqa: SLF001
        "original_fields": originals.fields_of_companions(vault_root),
        "notes_suffix": preserve.MARKDOWN_NOTES_SUFFIX,
        "protected": raw_protection.PREFIX,
        "devices": sorted(name.casefold() for name in source_taxonomy._RESERVED_DEVICE_NAMES),  # noqa: SLF001
        "closed": sorted(vault.CURATED_TREES),
        "beside": beside(vault_root, store),
    }


def beside(vault_root: str | os.PathLike[str], store: sqlite3.Connection) -> list[str]:
    """The Markdown files that no row of the store speaks for, so that a link in one is known to nobody
    (`vault_store.targets.inbound_links`)."""
    root = Path(vault_root)
    held = {path for (path,) in store.execute("SELECT path FROM store_pages")}
    files = [vault.relative_posix(file, root)
             for file in vault.walk_vault_md(root, skip=lambda file: vault.relative_posix(file, root) in held)]
    derived = vault.store_inbound_sources(store, files)
    return sorted(path for path in files if path not in derived)
