"""Give the files of a save their names in the vault, when the save core asks for it.

The core writes the store, its journal and the staged files (`native/read-engine/src/save/original.rs`), and never a
file in the vault. Its last question before the commit names the moves, and this module makes them. The core still
holds the vault's boundary and the store's write lock then, so nothing here may wait for either of the two.

Who takes a file back is one rule for every failure: `save_settle`, in the transaction that cancels the save's token.
Until then nobody can know that the core did not commit, so neither this module nor the core removes a file that has its
name. The core therefore calls a save unsettled as soon as a part of its files may stand and it does not commit.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from . import held_fs, request_budget, upload_stage, vault

logger = logging.getLogger(__name__)

#: How much of the moves stands. A folder that was made counts as a part.
ALL, SOME, NONE = "all", "some", "none"


class Refused(Exception):
    """A move that is not made, with a name of the core's `save::Refusal`."""


class Move(NamedTuple):
    """One file that the core staged, and the name that it gets."""

    staged: str
    to: str
    #: The staged file when the core had read and synced it (`held_fs.stat_witness`), so that nothing is hashed here.
    witness: tuple[int, ...]


def place(root: Path, made: list[Any], moves: Any, until: float) -> tuple[str, str | None]:
    """Make ``moves``, each only before ``until`` on `time.monotonic`. How much stands, and why not all of it.

    ``made`` gets each folder that was made, for `save_settle.settle`.
    """
    folders, stands = len(made), False
    try:
        wanted = [_read(move) for move in moves]
        for move in wanted:
            if time.monotonic() >= until:
                raise Refused("deadline")
            _place(root, made, move)
            stands = True
        for move in wanted:  # someone may have changed the first file while the last one got its name
            found = os.lstat(root / move.to)
            if held_fs.stat_witness(found)[:4] != move.witness[:4] or found.st_nlink != 1:
                raise Refused("conflict")
    except (Exception, request_budget.ReadBudgetExhausted) as error:  # noqa: BLE001 - the core must hear what stands
        is_refused = isinstance(error, Refused)
        reason = str(error) if is_refused else "store_error"
        logger.warning("the files of a save were not all placed (%s, %s)", reason, type(error).__name__)
        # Only a refusal says that its file has no name yet. After any other error it may have one.
        is_part = stands or len(made) > folders or not is_refused or isinstance(error, _Placed)
        return SOME if is_part else NONE, reason
    return ALL, None


class _Placed(Refused):
    """The file has its name, and a later step failed."""


def _read(move: Any) -> Move:
    """The move of the question, or a refusal of the whole question before its first move.

    ``from`` is a staged file or a path of the vault. ``sha256`` is the file's. ``over`` is the hash of the file that is
    under the new name now, or None where nothing may be. No save moves a file of the vault or replaces one yet.
    """
    match move:
        case {"from": {**source}, "to": str(to), "sha256": str(sha256), "witness": witness, "over": over} if len(move) == 5:
            is_known = _is_hash(sha256) and _is_path(to) and (over is None or _is_hash(over))
        case _:
            raise Refused("bad_frame")
    match source:
        case {"staged": str(staged)} if len(source) == 1:
            name = upload_stage._STAGE_NAME.fullmatch(staged)
            is_known &= name is not None and name["kind"] == upload_stage._PART_SUFFIX
            is_known &= isinstance(witness, list) and [type(part) for part in witness] == [int] * 5
        case {"vault": path} if len(source) == 1:
            is_known &= _is_path(path) and witness is None
        case _:
            is_known = False
    if not is_known:
        raise Refused("bad_frame")
    if over is not None or "vault" in source:
        raise Refused("args_unported")
    return Move(staged, to, tuple(witness))


def _is_hash(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and not value.strip("0123456789abcdef")


def _is_path(value: Any) -> bool:
    """Whether ``value`` is a path below the vault's folder, spelled in the one way that a row has it."""
    if not isinstance(value, str) or "\0" in value:
        return False
    path = PurePosixPath(value)
    return path.as_posix() == value and bool(path.name) and not path.is_absolute() and ".." not in path.parts


def _place(root: Path, made: list[Any], move: Move) -> None:
    """Rename the staged file to its new name, which nothing has, not even in other letters. A link in the path refuses."""
    folder, name = held_fs.split_relative(move.to)
    before = len(made)
    try:
        vault._create_parent_dirs_held(root, root / folder, made)
    except vault.PathGuardError as error:
        raise Refused("case_twin" if error.code == "PATH_VARIANT_EXISTS" else "store_error") from error
    stage = upload_stage.stage_root(root).relative_to(root).as_posix()
    with held_fs.acquire(root).require() as filesystem:
        for created in made[before:]:  # a folder's own name is safe once the folder above it is on the disk
            above, _name = held_fs.split_relative(created.relative_path)
            with filesystem.parent(above, access="flush").require() as parent:
                filesystem.flush_directory(parent).require()
        with (
            filesystem.parent(folder, access="mutate").require() as target,
            filesystem.parent(stage, access="mutate").require() as staging,
        ):
            if held_fs.name_variants(filesystem.iter_names(target), name):
                raise Refused("case_twin")
            opened = filesystem.file(staging, move.staged, access="mutate")
            if not opened.ok:
                raise Refused("conflict")
            with opened.require() as file:
                version = file.version()
                found = (version.identity.device, version.identity.inode, version.size, version.mtime_ns, version.change_time_ns)
                if found != move.witness or version.identity.link_count != 1:
                    raise Refused("conflict")  # not the bytes that the core hashed
                moved = filesystem.rename(file, target, name, replace=False)
            if moved.error is not None:
                taken = moved.error.code == "DESTINATION_EXISTS"
                left = filesystem.file(staging, move.staged, access="identity")
                if not left.ok:  # it has its name, and a folder could not be synced
                    raise _Placed("store_error")
                left.require().close()
                raise Refused("conflict" if taken else "store_error")
            if held_fs.name_variants(filesystem.iter_names(target), name):  # one that came since the names were read
                raise _Placed("case_twin")
