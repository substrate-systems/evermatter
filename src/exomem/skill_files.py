"""The files in a vault skill's folder, as the current caller may read them.

The `skill` block's `files` and the MCP skills extension's manifest list a skill's files through this one function,
so they name the same files. It goes through the vault's file layer, the layer that `read_page` reads a file through,
so it lists only what the server can serve, in a file-mode and in a store-mode vault.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from . import list_directory, vault_skills


class FolderFile(NamedTuple):
    """One file of a skill's folder."""

    #: The path relative to the skill's folder, in the form a skill's body links it.
    path: str
    #: The vault-relative path, which `read_page` opens.
    ref: str
    size: int
    #: The file's modification time in seconds: its revision for a cache, never shown to an agent.
    modified: float


class FolderFiles(NamedTuple):
    """The files of one folder, at most the asked count, and what the listing left out."""

    files: tuple[FolderFile, ...]
    #: The files the caller may read that are not in `files`; a lower bound when `exact` is False.
    omitted: int
    #: False when the walk stopped at `SCAN_MAX` entries, so `omitted` counts only what the walk reached.
    exact: bool


#: How many files the skill block lists. An agent reads a reference when the body calls for it, so a long list costs more than it helps.
BLOCK_FILES = 50

#: How many visible entries one listing walks before it stops; it bounds a folder that holds a whole tree.
SCAN_MAX = 1000

_NONE = FolderFiles((), 0, True)


def list_files(root: Path, skill_path: str, *, limit: int = BLOCK_FILES) -> FolderFiles:
    """The files below a skill page's folder other than the skill page, in path order, the first `limit` of them.

    A file that egress withholds from the caller is neither listed nor counted, and the folder's own `SKILL.md` is not a
    file of the folder. A skill page at the top of the vault has no folder of its own, so it lists none.
    """
    folder, _, _ = skill_path.rpartition("/")
    if not folder:
        return _NONE
    try:
        listing = list_directory.list_directory(root, path=folder, recursive=True, limit=SCAN_MAX)
    except list_directory.ListDirectoryError:
        # The folder is missing or withheld from this caller, so it holds no file that caller may read.
        return _NONE
    prefix = f"{folder}/"
    found = sorted(
        (
            FolderFile(entry.path.removeprefix(prefix), entry.path, entry.size_bytes or 0, entry.mtime or 0.0)
            for entry in listing.entries
            if entry.type == "file" and entry.path != f"{prefix}{vault_skills.SKILL_FILE}"
        ),
        key=lambda file: (file.path.lower(), file.path),
    )
    return FolderFiles(tuple(found[:limit]), max(len(found) - limit, 0), not listing.truncated)
