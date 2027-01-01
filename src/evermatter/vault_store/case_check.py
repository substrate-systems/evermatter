"""The governed commit's check that a path keeps one spelling of its case key (design D15 step 1).

Two stored paths are case twins when their keys (``path_keys.key``) are equal and their spellings differ, a
folder spelling counting as much as a file's: ``Garden/a.md`` beside ``garden/b.md`` is a twin of the folders.
A volume that folds case holds both as one entry on any platform, so the check guards every such volume.

The check reads only what the commit newly occupies, so a twin that the store already holds stays editable,
and a commit that moves both spellings of a pair, as a folder's trash or recovery does, carries it unchanged.
``plan`` runs before the commit's statements, to find the folder spellings that a new path introduces: after
them the commit's own rows would hide that a spelling is new. ``verify`` runs after them, with the commit's own
rows and its vacated paths gone, so a case-only rename of a page or a folder passes. Each query seeks the key
index. Outside an existing split the work depends on the commit's size and the depth of its paths.

A merge of a split (``path_variants``) names the folder that it folds the split into (``folds_into``). The right
spelling can be one that the store holds nothing below yet, and the files come over one at a time, so a new folder
spelling at or below that folder is no twin of the paths in the other spellings, which the merge is emptying. No
other write names one, so no other write opens a split.

A new folder spelling inside a folder pair that the store already holds as a split is no new twin when it differs
from the other spelling only in that pair (``_inside_split``): a merge of the split moves one file at a time into
folders that only the other spelling holds yet. Only then does a check read past the first twin row, over the rows
of the other spelling below the new folder.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING

from .. import access
from ..cli_ops import OpError
from . import path_keys
from .read import AFTER

if TYPE_CHECKING:
    from .write import StoreChange

COLLISION = "CASE_COLLISION"


@dataclass(frozen=True, slots=True)
class Plan:
    """What a commit newly occupies: its new paths, the folder spellings that they introduce, the source of
    each path that a move occupies, and the folder that a merge folds its split into."""

    paths: tuple[str, ...]
    folders: tuple[str, ...]
    moved: Mapping[str, str] = field(default_factory=dict)
    folds_into: str | None = None


def plan(tx: Connection, change: StoreChange) -> Plan:
    """The paths that ``change`` newly occupies, and the folders below which the store holds no row yet.

    A put or a binary record of a path the store holds is an edit and is never checked. A move's destination
    and a created page or binary record are new. A folder is a new spelling when no stored path lies below
    that exact spelling; every folder above the deepest one that holds a row is then known.
    """
    created = [*(put.rel for put in change.puts), *(record.rel for record in change.binaries)]
    held = path_keys.held(tx, created)
    moved = {move.dst: move.src for move in (*change.moves, *change.binary_moves)}
    paths = tuple(dict.fromkeys((*(rel for rel in created if rel not in held), *moved)))
    return Plan(paths, new_folders(tx, paths), moved, change.folds_into)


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


def _spellings(conn: Connection, rel: str) -> Iterator[str]:
    """Every stored path, a page or a binary, that has ``rel``'s key and another spelling."""
    for (path,) in conn.execute(
        "SELECT path FROM store_path_keys WHERE path_key = ? AND path <> ? ORDER BY path", (path_keys.key(rel), rel),
    ):
        yield path


def _beside(conn: Connection, folder: str) -> Iterator[str]:
    """Every stored path in ``folder``'s key range that lies outside that exact spelling of it.

    ``folder`` is a spelling below which the store held no row, so each such path lies below another spelling.
    """
    low = f"{path_keys.key(folder)}/"
    own = f"{folder}/"
    for (path,) in conn.execute(
        "SELECT path FROM store_path_keys WHERE path_key >= ? AND path_key < ? ORDER BY path_key, path",
        (low, f"{low}{AFTER}"),
    ):
        if not path.startswith(own):
            yield path


def _spelling_at(path: str, folder: str) -> str:
    """The spelling that ``path`` gives the folder at ``folder``'s depth."""
    return "/".join(path.split("/")[: folder.count("/") + 1])


def file_twin(conn: Connection, rel: str, vacated: str | None = None) -> str | None:
    """The stored spelling that ``rel`` differs from only by case, a page or a binary, or None.

    ``vacated`` is the path that the caller's own move leaves, which is no twin of its destination.
    """
    return next((path for path in _spellings(conn, rel) if path != vacated), None)


def folder_twin(
    conn: Connection, folder: str, new: Collection[str], vacated: str | None = None, folds_into: str | None = None
) -> str | None:
    """The stored spelling of ``folder`` that a new spelling of it differs from only by case, or None.

    A row outside ``folder/`` in its key range names the existing spelling. The row of ``vacated``, the
    path that the caller's own move leaves, names none, and neither does a spelling inside a split that the
    store already holds (``_inside_split``, with ``new`` the folders that the caller's write opens) or one in a
    spelling that the caller's merge folds into ``folds_into``.
    """
    return next((twin for path, twin in _twins(conn, folder, new, folds_into) if path != vacated), None)


def _twins(
    conn: Connection, folder: str, new: Collection[str], folds_into: str | None
) -> Iterator[tuple[str, str]]:
    """Each stored path beside the new folder spelling ``folder`` (``_beside``), with the spelling that it gives
    the folder, except the paths whose spelling lies inside a split that the store held (``_inside_split``) or in
    one that a merge folds into ``folds_into``."""
    folding = folds_into is not None and f"{folder}/".startswith(f"{folds_into}/")
    inside: set[str] = set()
    for path in _beside(conn, folder):
        twin = _spelling_at(path, folder)
        if twin in inside:
            continue
        if _inside_split(folder, twin, new) or (folding and not twin.startswith(f"{folds_into}/")):
            inside.add(twin)
            continue
        yield path, twin


def _inside_split(folder: str, twin: str, new: Collection[str]) -> bool:
    """Whether the new folder spelling ``folder`` differs from its twin ``twin`` only inside a split that the store held.

    The split is the pair of spellings at the deepest name where the two differ. It lies inside the store when that
    name is above ``folder``'s own and neither spelling of the pair is a folder that the write opens (``new``):
    both held a row before the write. A twin that differs in a name that the write opens is a new split.
    """
    mine, theirs = folder.split("/"), twin.split("/")
    if len(mine) != len(theirs):
        return False
    differ = [index for index, (own, other) in enumerate(zip(mine, theirs, strict=True)) if own != other]
    if not differ or differ[-1] == len(mine) - 1:
        return False
    # The held split already blocks an export and a merge folds both of its spellings: no new split.
    depth = differ[-1] + 1
    return "/".join(mine[:depth]) not in new and "/".join(theirs[:depth]) not in new


def twin_of(
    conn: Connection, rel: str, vacated: str | None = None, folds_into: str | None = None
) -> str | None:
    """What a commit would refuse ``rel`` for, before it is written: the existing spelling it would split.

    The answer is ``rel``'s own stored case twin (a file), or the folder spelling with a trailing ``/``
    that one of its folders would split. A path that the store holds is an edit and has none. A validation
    reads this so that it refuses what the commit then refuses. ``vacated`` is the path that the caller's
    own move leaves, which the commit has gone by the time it checks. ``folds_into`` is the caller's merge.
    """
    if path_keys.held(conn, (rel,)):
        return None
    twin = file_twin(conn, rel, vacated)
    if twin is not None:
        return twin
    folders = new_folders(conn, (rel,))
    for folder in folders:
        existing = folder_twin(conn, folder, folders, vacated, folds_into)
        if existing is not None:
            return f"{existing}/"
    return None


def verify(tx: Connection, plan: Plan, root: Path) -> None:
    """Refuse the commit with ``CASE_COLLISION`` when a new path or a new folder spelling has a twin.

    It runs after the commit's statements. A twin is a remaining row with the new path's key and another
    spelling, or for a new folder spelling, a row in its key range outside that spelling. Rows below the new
    spelling are the commit's own, because the store held none before it.
    A twin that the commit's own moves carry from a pair the store held, as a folder's trash or recovery
    carries one, is no new twin (``_carried``). Neither is one inside a split that the store held
    (``_inside_split``) or in a spelling that a merge folds, whose rows the scan reads past. ``root`` is the
    vault, for ``refusal``.
    """
    for rel in plan.paths:
        depth = rel.count("/") + 1
        for twin in _spellings(tx, rel):
            if not _carried(tx, _source(plan.moved, rel, depth), _source(plan.moved, twin, depth), folder=False):
                raise refusal(rel, twin, root)
    opened = frozenset(plan.folders)
    for folder in plan.folders:
        depth = folder.count("/") + 1
        mine: set[str] | None = None
        carried: set[str] = set()
        for path, spelling in _twins(tx, folder, opened, plan.folds_into):
            theirs = _source(plan.moved, path, depth)
            if theirs in carried:
                continue
            if mine is None:
                own = f"{folder}/"
                mine = {source for dst in plan.moved if dst.startswith(own) and (source := _source(plan.moved, dst, depth))}
            if not any(_carried(tx, source, theirs, folder=True) for source in mine):
                raise refusal(f"{folder}/", f"{spelling}/", root)
            carried.add(theirs)


def _source(moved: Mapping[str, str], path: str, depth: int) -> str | None:
    """The source of the move to ``path``, cut to its first ``depth`` names, or None.

    A move keeps the part of its path below that depth when it carries a folder, so its source ends with the
    same part. None means that no move of this commit occupies ``path``, or that the move changed that part.
    """
    source = moved.get(path)
    below = path.split("/")[depth:]
    if source is None or not below:
        return source
    tail = "/" + "/".join(below)
    return source[: -len(tail)] if source.endswith(tail) else None


def _carried(tx: Connection, mine: str | None, theirs: str | None, *, folder: bool) -> bool:
    """Whether two source spellings were a pair that the store held, which this commit's moves have left.

    Both sources were stored, so equal keys and different spellings make them a pair before the commit.
    A file pair is left by the two moves themselves. A folder pair is left when at most one of its spellings
    still holds a row: a move of one page of each spelling would keep the old pair and add a new one.
    """
    if mine is None or theirs is None or mine == theirs or path_keys.key(mine) != path_keys.key(theirs):
        return False
    return not folder or not (_holds_below(tx, mine) and _holds_below(tx, theirs))


def refusal(new: str, existing: str, root: Path) -> OpError:
    """The ``CASE_COLLISION`` error for a new path ``new`` that differs only by case from ``existing``.

    A folder has a closing ``/``. A folder split is mended by writing to the folder spelling that exists. A file
    twin is another file that the person may have meant, so its advice is a different name and never the
    existing spelling, which would write over it. The commit and every validation that reads the same keys
    raise this one error, so the message agrees; an upload carries the message under its taken-name code.
    A name that `_access.yaml` closes is not told, and a restricted caller is told no name, since it may be hidden from
    them. The name is still taken.
    """
    from ..governance import egress

    if egress.caller_restricted(root) or access.refuse_if_excluded(root, existing.rstrip("/")):
        return OpError(
            COLLISION,
            f"`{new}` differs only by case from a name that is taken, so one vault cannot hold both. Choose another name.",
            "Name the new file or folder differently.",
        )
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
