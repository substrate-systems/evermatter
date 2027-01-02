"""The pages that Evermatter's own operations read and write, and what keeps them in place.

A delete or a move asks `refuse_removal`. A save reads such a page through `read_listing`, which builds a missing
one again, so a page that someone removed by hand stops no save. A page counts by the rule that already owns it
(the generated listings, the list of projects, the shipped schema files, a collection manifest). Every other file in
the schema folders is the owner's, or has a shipped version to fall back on, so it can go.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

from .held_fs import vault_name_key
from .kbdir import managed_join, managed_split
from .vault import PathGuard, PathGuardError, read_guarded_text, relative_posix

log = logging.getLogger(__name__)

NEEDED_PAGE = "NEEDED_PAGE"
VAULT_NOT_CONNECTED = "VAULT_NOT_CONNECTED"

_LISTING = "Evermatter keeps its lists on this page, so it cannot be deleted or moved. Edit its text instead."
_PROJECTS = "Evermatter reads the list of projects from this file, so it cannot be deleted or moved. Edit its text instead."
_INSTRUCTIONS = "Evermatter reads its own instructions here, so this cannot be deleted or moved. Edit the text instead."
_MANIFEST = (
    "This page describes a collection, so it cannot be deleted or moved. "
    "Edit its text instead, or delete the collection's folder to remove the collection."
)
_FOLDER = "This folder holds pages that Evermatter needs, so it cannot be deleted. Delete the other pages in it instead."
_NOT_CONNECTED = (
    "The vault's folder looks empty or not connected, so Evermatter saves nothing in it. "
    "Connect its drive or let its sync finish, then save again. "
    "If its pages were removed by hand, put them back first."
)
_NO_SHIPPED_FILES = (
    "The files that Evermatter ships are missing from the vault's folder, so Evermatter builds no page in it. "
    "Let its sync finish or restart Evermatter, then save again."
)
#: Evermatter lists only its own trash; a page removed in a file manager or in Obsidian lies in another one.
OTHER_TRASH = (
    "If it was removed in another app, it may still be in that app's or the computer's trash, "
    "and you can put it back from there."
)


def refuse_removal(vault_root: Path, paths: Iterable[str], refusal: Callable[[str, str], Exception]) -> None:
    """Raise `refusal(code, reason)` for the first vault-relative path whose removal takes a needed page away.

    A move and a delete are both a removal; an edit of the page's text never is. No flag of a caller overrides it.
    """
    for rel in paths:
        if (reason := _removal_reason(vault_root, rel)) is not None:
            raise refusal(NEEDED_PAGE, reason)


def _removal_reason(vault_root: Path, rel: str) -> str | None:
    from . import indexes, layout, structured_collections

    if indexes.generated_listing_kind(vault_root, rel) is not None:
        return _LISTING
    kept = {
        **dict.fromkeys(_listings(), _LISTING),
        _project_list(vault_root): _PROJECTS,
        **dict.fromkeys(_shipped_files(vault_root), _INSTRUCTIONS),
    }
    for page, reason in kept.items():
        if vault_name_key(page) == vault_name_key(rel):
            return reason
    below = managed_split(rel)
    if (below is not None and PurePosixPath(rel).name == structured_collections.MANIFEST_FILENAME
            and layout.in_collection_layer(below)):
        return _MANIFEST
    # The Notes and Entities listings are left out: a folder delete takes them with the pages they list, no save
    # stops without them, and a recovery brings both back. A manifest goes with its collection's folder likewise.
    return _FOLDER if any(_within(page, rel) for page in kept) else None


def _listings() -> tuple[str, ...]:
    """The lists that a save reads, as vault-relative paths."""
    return tuple(managed_join(page) for page in ("index.md", "log.md", "Sources/index.md"))


def _project_list(vault_root: Path) -> str:
    from .project_keys import registry_relpath

    return registry_relpath(vault_root)


def _shipped_files(vault_root: Path) -> set[str]:
    """Each shipped file where a start reads it, never a file of the owner's beside them."""
    from . import init, vault

    names = [src.relative_to(init._SCAFFOLD / vault.SCHEMA_OVERLAY_DIRNAME) for src in init.shipped_schema_sources()]
    # A vault that never moved to `.exomem/schema/` still reads the older folder.
    folders = {vault.shipped_schema_target(vault_root), vault.shipped_schema_root(vault_root)}
    return {relative_posix(folder / name, vault_root) for folder in folders for name in names}


def a_list_is_here(vault_root: Path) -> bool:
    """Whether the folder holds one of the lists that saves read: the only proof that the vault's content is there.

    Shipped files and the settings, the list of projects included, are in every vault from its first day, and a sync
    can bring their folders first or leave them behind. So they do not count.
    """
    return any((vault_root / rel).is_file() for rel in _listings())


class VaultNotConnected(PathGuardError):
    """A save found a needed page missing in a folder that is no vault at the moment."""


def can_take_entry(vault_root: Path, page: Path) -> bool:
    """Whether an entry can go on this listing: the page is there, or `read_listing` can build it."""
    from .vault_store import read as store_read

    if store_read.holds_file(vault_root, relative_posix(page, vault_root)):
        return True
    try:
        require_vault_here(vault_root)
    except VaultNotConnected:
        return False
    return True


def no_entry(vault_root: Path, page: Path) -> str:
    """What the reply of an operation says when `can_take_entry` is false and the operation went on."""
    return f"The page {relative_posix(page, vault_root)} is missing, so this save has no entry on it."


#: How each sentence about a missing list of projects starts (`project_keys.missing_list_warnings`).
PROJECT_LIST = "The vault's list of projects"


def notices(warnings: object) -> list[str]:
    """Those of `warnings` that say a list was missing: what `read_listing`, `no_entry` and the list of projects say.

    For an operation that saves in steps and answers in its own words, so that the person still hears it.
    """
    starts = (f"{PROJECT_LIST} ", *(f"The page {rel} " for rel in _listings()))
    return [text for text in warnings if isinstance(text, str) and text.startswith(starts)] if isinstance(
        warnings, (list, tuple)) else []


def takes_entry(vault_root: Path, page: Path, warnings: list[str]) -> bool:
    """Whether a save of something new adds its entry to this listing.

    For a save whose own page does not need the listing. In a folder that is no vault at the moment nothing is built.
    Where pages are there, the save goes on without the entry and `warnings` says so; where none is, it is refused.
    """
    if can_take_entry(vault_root, page):
        return True
    refuse_emptied_folder(vault_root)
    warnings.append(no_entry(vault_root, page))
    return False


def refuse_emptied_folder(vault_root: Path) -> None:
    """Raise `VaultNotConnected` for a save of something new in a folder that is no vault now and holds no page.

    An operation on a file that is there, such as a move or a delete, never asks this.
    """
    try:
        require_vault_here(vault_root)
    except VaultNotConnected:
        if not _holds_a_page(vault_root):
            raise


def _holds_a_page(vault_root: Path) -> bool:
    """Whether any page is in the managed root.

    Hidden files and a system's own files do not count, because another app writes them again by itself. Neither do the
    settings folder's, because a change of the settings can be saved in a folder without pages.
    """
    from .vault import SCHEMA_OVERLAY_DIRNAME, kb_root

    root = kb_root(vault_root)
    return any(
        not any(part.startswith(".") or part == SCHEMA_OVERLAY_DIRNAME for part in path.relative_to(root).parts)
        for path in root.rglob("*.md")
    )


#: Files that a system puts in any folder that a person opens.
_SYSTEM_FILES = frozenset({".DS_Store", "desktop.ini", "Thumbs.db"})


def shows_a_vault(vault_root: Path) -> bool:
    """Whether anything says that a vault is or was at this path: this machine's state record, or a file of one.

    Any state record counts, also an unfinished or unreadable one. In the folder, the shipped files, the settings and
    every file or link in `Knowledge Base` count; folders alone do not.
    """
    from . import state_migration, state_paths
    from .kbdir import Layout, managed_root
    from .vault import SCHEMA_OVERLAY_DIRNAME, SHIPPED_SCHEMA_DIRNAME

    root = Path(vault_root)
    wrapper = managed_root(root, layout=Layout.NESTED)
    if wrapper.is_symlink() and not wrapper.exists():
        return True
    return (
        (Path(state_paths.vault_state_dir(root)) / state_migration.MANIFEST_NAME).exists()
        or any((root / name).exists() for name in (SCHEMA_OVERLAY_DIRNAME, SHIPPED_SCHEMA_DIRNAME))
        or any(entry.is_symlink() or not entry.is_dir() and entry.name not in _SYSTEM_FILES for entry in wrapper.rglob("*"))
    )


def emptied_vault(vault_root: Path) -> bool:
    """Whether a vault is or was at this path, and its pages are not there now: an unconnected drive, an unfinished sync."""
    from .vault_store import mode

    return not mode.store_mode_active(vault_root) and shows_a_vault(vault_root) and not _holds_a_page(vault_root)


def require_vault_here(vault_root: Path) -> None:
    """Raise `VaultNotConnected` unless the rest of the vault is there, before a missing page is built again.

    An unmounted drive or an unfinished sync leaves an empty folder at the vault's path, or one with the shipped files
    alone. A page built there would start a second vault beside the real one. So the folder has to pass as a vault and
    hold one of its lists. In the single store the store holds the pages, so it decides.
    """
    from . import vault
    from .vault_store import mode

    if mode.store_mode_active(vault_root):
        return
    if a_list_is_here(vault_root):
        if vault._is_vault(vault_root):
            return
        raise VaultNotConnected(VAULT_NOT_CONNECTED, _NO_SHIPPED_FILES)
    raise VaultNotConnected(VAULT_NOT_CONNECTED, (
        f"The pages {', '.join(_listings())} are all missing, so Evermatter cannot tell that the whole vault is there, "
        "and this was not saved. Let its sync finish or put one of these pages back, then save again."
    ) if _holds_a_page(vault_root) else _NOT_CONNECTED)


def _within(rel: str, folder: str) -> bool:
    """Whether `rel` is `folder` or lies below it, by the vault's own path identity."""
    path, parent = (vault_name_key(part).strip("/") for part in (rel, folder))
    return path == parent or path.startswith(f"{parent}/")


def read_listing(vault_root: Path, page: Path) -> tuple[str, PathGuard, str | None]:
    """A generated listing's text, the guard for its write, and a warning when the page was missing.

    A missing page starts from its newest copy in the trash, else from the page of a new vault. The guard then binds
    its absence, so the save that builds it writes it in its own batch and of two such saves only one does.
    A folder that is no vault at the moment gets no page: `require_vault_here` refuses the save. A save that can do
    without the page asks `takes_entry` first.
    """
    from . import indexes
    from .vault_store import read as store_read

    rel = relative_posix(page, vault_root)
    if store_read.holds_file(vault_root, rel):
        return (*read_guarded_text(vault_root, page), None)
    require_vault_here(vault_root)
    guard = PathGuard.capture(vault_root, rel, leaf_policy="absent")
    if (copy := trash_copy(vault_root, rel)) is not None:
        text, day = copy
        return text, guard, (
            f"The page {rel} was missing, so Evermatter put back its copy from Evermatter's trash of {day}. "
            "Entries after that day are not on it."
        )
    kind = indexes.generated_listing_kind(vault_root, rel)
    if kind is None:
        raise ValueError(f"{NEEDED_PAGE}: {rel} is not a page that Evermatter can build")
    return indexes._scaffold_listing(kind, vault_root), guard, (
        f"The page {rel} was missing, so Evermatter built it again. "
        f"Its older entries and your own text on it are not there. {OTHER_TRASH}"
    )


def trash_copy(vault_root: Path, rel: str) -> tuple[str, str] | None:
    """The text and the day of the newest readable entry in Evermatter's trash of the page at `rel`, or None."""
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
