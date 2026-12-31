"""The pages that Evermatter's own operations read and write, and what keeps them in place.

A delete or a move asks `refuse_removal`. A save reads such a page through `read_listing`, which builds a missing
one again, so a page that someone removed by hand stops no save. A page counts by the rule that already owns it
(the generated listings, the schema overlay, the shipped schema, a collection manifest), never by a name listed here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

from .held_fs import vault_name_key
from .kbdir import managed_join, managed_split
from .vault import PathGuard, read_guarded_text, relative_posix

log = logging.getLogger(__name__)

NEEDED_PAGE = "NEEDED_PAGE"

_LISTING = "Evermatter keeps its lists on this page, so it cannot be deleted or moved. Edit its text instead."
_SETTINGS = (
    "Evermatter reads its settings from this file, so it cannot be deleted or moved. "
    "For the shipped settings, replace its text with one line: `schema_version: 1`."
)
_INSTRUCTIONS = "Evermatter reads its own instructions here, so this cannot be deleted or moved. Edit the text instead."
_MANIFEST = (
    "This page describes a collection, so it cannot be deleted or moved. "
    "Edit its text instead, or delete the collection's folder to remove the collection."
)
_FOLDER = "This folder holds pages that Evermatter needs, so it cannot be deleted. Delete the other pages in it instead."


def refuse_removal(vault_root: Path, paths: Iterable[str], refusal: Callable[[str, str], Exception]) -> None:
    """Raise `refusal(code, reason)` for the first vault-relative path whose removal takes a needed page away.

    A move and a delete are both a removal; an edit of the page's text never is. No flag of a caller overrides it.
    """
    for rel in paths:
        if (reason := _removal_reason(vault_root, rel)) is not None:
            raise refusal(NEEDED_PAGE, reason)


def _removal_reason(vault_root: Path, rel: str) -> str | None:
    from . import find_corpus, indexes, layout, structured_collections, vault
    from .vault_store import ownership

    name = PurePosixPath(rel).name
    if find_corpus.is_sync_conflict_copy(name):
        return None
    if indexes.generated_listing_kind(vault_root, rel) is not None:
        return _LISTING
    if ownership.is_schema_overlay(rel):
        return _SETTINGS if name.lower().endswith(".yaml") else _INSTRUCTIONS
    shipped = relative_posix(vault.shipped_schema_target(vault_root), vault_root)
    if _within(rel, shipped):
        return _INSTRUCTIONS
    below = managed_split(rel)
    if below is not None and name == structured_collections.MANIFEST_FILENAME and layout.in_collection_layer(below):
        return _MANIFEST
    # The Notes and Entities listings are left out: a folder delete takes them with the pages they list, no save
    # stops without them, and a recovery brings both back. A manifest goes with its collection's folder likewise.
    kept = (shipped, managed_join(vault.SCHEMA_OVERLAY_DIRNAME),
            *(managed_join(page) for page in ("index.md", "log.md", "Sources/index.md")))
    return _FOLDER if any(_within(page, rel) for page in kept) else None


def _within(rel: str, folder: str) -> bool:
    """Whether `rel` is `folder` or lies below it, by the vault's own path identity."""
    path, parent = (vault_name_key(part).strip("/") for part in (rel, folder))
    return path == parent or path.startswith(f"{parent}/")


def read_listing(vault_root: Path, page: Path) -> tuple[str, PathGuard, str | None]:
    """A generated listing's text, the guard for its write, and a warning when the page was missing.

    A missing page starts from its newest copy in the trash, else from the page of a new vault. The guard then binds
    its absence, so the save that builds it writes it in its own batch and of two such saves only one does.
    """
    from . import indexes
    from .vault_store import read as store_read

    rel = relative_posix(page, vault_root)
    if store_read.holds_file(vault_root, rel):
        return (*read_guarded_text(vault_root, page), None)
    guard = PathGuard.capture(vault_root, rel, leaf_policy="absent")
    if (copy := trash_copy(vault_root, rel)) is not None:
        text, day = copy
        return text, guard, f"The page {rel} was missing, so Evermatter put back its copy from the trash of {day}."
    kind = indexes.generated_listing_kind(vault_root, rel)
    if kind is None:
        raise ValueError(f"{NEEDED_PAGE}: {rel} is not a page that Evermatter can build")
    return indexes._scaffold_listing(kind, vault_root), guard, (
        f"The page {rel} was missing, so Evermatter built it again. "
        "Its older entries and your own text on it are not there."
    )


def trash_copy(vault_root: Path, rel: str) -> tuple[str, str] | None:
    """The text and the day of the newest readable trash entry of the page at `rel`, or None."""
    from .list_trash import list_trash

    try:
        entries = list_trash(vault_root, every_entry=True).entries
    except (OSError, ValueError):
        log.warning("the trash could not be listed while a missing page was built", exc_info=True)
        return None
    for entry in entries:
        if entry.kind == "file" and entry.original_path == rel:
            try:
                return read_guarded_text(vault_root, vault_root / entry.trash_path)[0], entry.trashed_at[:10]
            except (OSError, ValueError):
                log.warning("a trash copy of a missing page could not be read", exc_info=True)
    return None
