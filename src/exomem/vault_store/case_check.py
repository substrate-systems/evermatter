"""The governed commit's check that a path keeps one spelling of its case key (design D15 step 1).

Two stored paths are case twins when their keys (``path_keys.key``) are equal and their spellings differ, a
folder spelling counting as much as a file's: ``Garden/a.md`` beside ``garden/b.md`` is a twin of the folders.
A volume that folds case holds both as one entry on any platform, so the check guards every such volume.

The check reads only what the commit newly occupies, so a twin that the store already holds stays editable.
``plan`` runs before the commit's statements, to find the folder spellings that a new path introduces: after
them the commit's own rows would hide that a spelling is new. ``verify`` runs after them, with the commit's own
rows and its vacated paths gone, so a case-only rename of a page or a folder passes. Each query seeks the key
index, so the work depends on the commit's size and on the depth of its paths, never on the store's size.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from sqlite3 import Connection
from typing import TYPE_CHECKING

from ..cli_ops import OpError
from . import path_keys
from .read import AFTER

if TYPE_CHECKING:
    from .write import StoreChange

COLLISION = "CASE_COLLISION"


@dataclass(frozen=True, slots=True)
class Plan:
    """What a commit newly occupies: its new paths and the folder spellings that they introduce."""

    paths: tuple[str, ...]
    folders: tuple[str, ...]


def plan(tx: Connection, change: StoreChange) -> Plan:
    """The paths that ``change`` newly occupies, and the folders below which the store holds no row yet.

    A put or a binary record of a path the store holds is an edit and is never checked. A move's destination
    and a created page or binary record are new. A folder is a new spelling when no stored path lies below
    that exact spelling; every folder above the deepest one that holds a row is then known.
    """
    created = [*(put.rel for put in change.puts), *(record.rel for record in change.binaries)]
    held = path_keys.held(tx, created)
    paths = tuple(dict.fromkeys((
        *(rel for rel in created if rel not in held),
        *(move.dst for move in change.moves),
        *(move.dst for move in change.binary_moves),
    )))
    return Plan(paths, new_folders(tx, paths))


def new_folders(conn: Connection, paths: Iterable[str]) -> tuple[str, ...]:
    """The folder spellings on the way to ``paths`` that no stored path lies below.

    Each path's folders are walked deepest first, and the walk stops at the first folder that holds a
    row: it and every folder above it are spellings the store already has.
    """
    occupied: dict[str, bool] = {}
    folders: dict[str, None] = {}
    for rel in paths:
        parts = rel.split("/")
        for depth in range(len(parts) - 1, 0, -1):
            folder = "/".join(parts[:depth])
            if folder not in occupied:
                occupied[folder] = _holds_below(conn, folder)
            if occupied[folder]:
                break
            folders[folder] = None
    return tuple(folders)


def _holds_below(conn: Connection, folder: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM store_path_keys WHERE path >= ? AND path < ? LIMIT 1", (f"{folder}/", f"{folder}/{AFTER}"),
    ).fetchone() is not None


def file_twin(conn: Connection, rel: str, vacated: str | None = None) -> str | None:
    """The stored spelling that ``rel`` differs from only by case, a page or a binary, or None.

    ``vacated`` is the path that the caller's own move leaves, which is no twin of its destination.
    """
    for (path,) in conn.execute(
        "SELECT path FROM store_path_keys WHERE path_key = ? AND path <> ? ORDER BY path LIMIT 2",
        (path_keys.key(rel), rel),
    ):
        if path != vacated:
            return path
    return None


def folder_twin(conn: Connection, folder: str, vacated: str | None = None) -> str | None:
    """The stored spelling of ``folder`` that a new spelling of it differs from only by case, or None.

    ``folder`` is a spelling below which the store held no row, so a row in its key range is another
    spelling's, or the caller's own new row. A row outside ``folder/`` names the existing spelling.
    The row of ``vacated``, the path that the caller's own move leaves, names none.
    """
    low = f"{path_keys.key(folder)}/"
    own = f"{folder}/"
    for (path,) in conn.execute(
        "SELECT path FROM store_path_keys WHERE path_key >= ? AND path_key < ? ORDER BY path_key, path",
        (low, f"{low}{AFTER}"),
    ):
        if not path.startswith(own) and path != vacated:
            return "/".join(path.split("/")[: len(folder.split("/"))])
    return None


def twin_of(conn: Connection, rel: str, vacated: str | None = None) -> str | None:
    """What a commit would refuse ``rel`` for, before it is written: the existing spelling it would split.

    The answer is ``rel``'s own stored case twin (a file), or the folder spelling with a trailing ``/``
    that one of its folders would split. A path that the store holds is an edit and has none. A validation
    reads this so that it refuses what the commit then refuses. ``vacated`` is the path that the caller's
    own move leaves, which the commit has gone by the time it checks.
    """
    if path_keys.held(conn, (rel,)):
        return None
    twin = file_twin(conn, rel, vacated)
    if twin is not None:
        return twin
    for folder in new_folders(conn, (rel,)):
        existing = folder_twin(conn, folder, vacated)
        if existing is not None:
            return f"{existing}/"
    return None


def verify(tx: Connection, plan: Plan) -> None:
    """Refuse the commit with ``CASE_COLLISION`` when a new path or a new folder spelling has a twin.

    It runs after the commit's statements. A twin is a remaining row with the new path's key and another
    spelling, or for a new folder spelling, a row in its key range outside that spelling. Rows below the new
    spelling are the commit's own, because the store held none before it, so the scan stays as small as the commit.
    """
    for rel in plan.paths:
        twin = file_twin(tx, rel)
        if twin is not None:
            raise refusal(rel, twin)
    for folder in plan.folders:
        existing = folder_twin(tx, folder)
        if existing is not None:
            raise refusal(f"{folder}/", f"{existing}/")


def refusal(new: str, existing: str) -> OpError:
    """The ``CASE_COLLISION`` error for a new path ``new`` that differs only by case from ``existing``.

    A folder has a closing ``/``. A folder split is mended by writing to the folder spelling that exists. A file
    twin is another file that the person may have meant, so its advice is a different name and never the
    existing spelling, which would write over it. The commit and every validation that reads the same keys
    raise this one error, so the message agrees; an upload carries the message under its taken-name code.
    """
    if existing.endswith("/"):
        return OpError(
            COLLISION,
            f"`{new}` differs only by case from `{existing}`, so one vault cannot hold both. Use `{existing}`.",
            "Write to the existing folder spelling, or rename one of the two by hand.",
        )
    return OpError(
        COLLISION,
        f"`{new}` differs only by case from `{existing}`, a different file, so one vault cannot hold both. "
        "Choose another name.",
        "Name the new file differently, or edit the existing one.",
    )
