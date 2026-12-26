"""State what a move of a page takes from the vault, as `src/moves/mod.rs` reads it.

The engine decides on the pages itself. It gives back each call that this part says it cannot answer for: a vault where a
file may stand for a page, a name that no file may have, and a file with a link that the store has not read yet.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from . import source_taxonomy, vault
from .collection_store import connection

#: The operation of the write door that reads this part.
OPERATION = "files.move"


def at(vault_root: Path) -> dict[str, object]:
    """The part as the vault says it now. It is read for each move, since no mark tells that a file came to the vault."""
    with closing(connection.open_reader(connection.store_path(vault_root), governed=False)) as store:
        return state(vault_root, store)


def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
    """What the store does not say. A walk of the vault finds the files beside it, as Python's own move does it."""
    from . import lexstore, original_pool, originals, preserve
    from .governance import raw_protection

    return {
        "searchable": lexstore._usable(),  # noqa: SLF001
        "originals_apart": original_pool.enabled(vault_root) or originals.binding_for(vault_root) is not None,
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
