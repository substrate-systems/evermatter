"""Settle a save that the save core was asked for, so that it happens exactly once.

Each save that may go to the core has a token T. The door writes T into the save's idempotency claim before it
asks the core (`claim`), and the core's commit begins with the unique row `core.outcome.T` = ``saved``. When the
core says nothing, this process inserts the same row as ``cancelled`` (`settle`), so the store decides: either
the core's commit stands, or it can never land. A ``cancelled`` outcome stays: a save that is served here afterwards
has a token of its own (`save_token`), so a kill at any point leaves one provable outcome.

Only the value ``saved`` proves a save. The core's commit also holds `RESULT` + T, the terminal and the
intents of its reply as JSON, from which a lost reply is followed and a retry is answered, and its revision.
A commit here leaves `BY_PYTHON` in that place.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cli_ops import OpError

if TYPE_CHECKING:
    from .writer_lease import IdempotencyStore

logger = logging.getLogger(__name__)

OUTCOME, RESULT = "core.outcome.", "core.result."
SAVED, CANCELLED = "saved", "cancelled"
#: The result of a save that this process made. The core's journal of its own attempt may still lie beside the store,
#: and without this row the daily audit would take the save for one of the core's that lost its result.
BY_PYTHON = '{"terminal": null, "intents": [], "by": "python"}'
#: How long a core may keep this process from the vault boundary before it is killed, and how long another writer may
#: keep it from the store's write lock before the settling is given up for now.
CORE_HOLD_SECONDS = 2.0
_INSERT = "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING"


@dataclass(frozen=True)
class Settled:
    """The outcome of ``token``, which no process can change any more."""

    token: str
    saved: bool
    #: The terminal that the core's commit stored, or None where a commit of this process saved it.
    result: dict[str, Any] | None = None
    #: The work that the core left to the door with it (`save_door.follow_saved`).
    intents: list[dict[str, Any]] = field(default_factory=list)


def _token(token: str) -> str:
    if uuid.UUID(token).hex != token:
        raise ValueError("a save token is 32 lowercase hexadecimal digits")
    return token


def asked_at(token: str) -> float:
    """When ``token`` was made, in seconds: a save's token starts with its time (`save_protocol.new_token`)."""
    return int(token[:12], 16) / 1000


def not_known() -> OpError:
    """The answer about a save that may stand in the store: its claim keeps it, and the caller's retry settles it."""
    return OpError(
        "MUTATION_ACKNOWLEDGEMENT_PENDING",
        "The save's outcome is not known yet, because its store cannot be asked now.",
        "Send the same call again shortly.",
        details={"status": "uncertain", "committed": None},
    )


def settle(vault_root: Path, token: str, made: Sequence[Any] = ()) -> Settled:
    """Cancel ``token`` unless it is saved, and return the outcome that stands.

    A core that keeps the boundary past `CORE_HOLD_SECONDS` is killed, and the settling is tried once more. Any other
    holder lets the core live, which also answers reads. The core takes the store's write lock only inside the
    boundary, so whoever keeps that lock from this process, which has the boundary then, is another writer.

    Raises `not_known` for every failure to decide, and nothing else: another holder, a store that is closed or not
    served here, a lease that is gone, a core that does not die. The core may have saved, so an error that says
    otherwise lets the caller save a second time. The claim stands, and its retry settles.

    ``made`` are the folders that this process made for the files of the save (`save_place.place`). They go with these.
    """
    from . import mutation_lock, save_door

    root = Path(vault_root).resolve()
    _token(token)
    try:
        return _decide(root, token, made)
    except Exception as error:  # noqa: BLE001 - see the docstring
        failure = error
    try:
        if mutation_lock.refused_by_unrecorded_holder(failure) and save_door.kill(root):
            return _decide(root, token, made)
    except Exception as error:  # noqa: BLE001 - a kill that fails decides nothing either
        failure = error
    logger.warning("a save that the core was asked for could not be settled (%s)", _named(failure))
    raise not_known() from failure


def stands(vault_root: Path, token: str) -> bool:
    """Whether the store holds the save of ``token``, by one read, after a core that answered and claims no save.

    A core that refuses a save which it committed breaks its protocol. Python would then refuse the same save for its
    own reason, a page that has moved on for example, and the caller would hear that nothing was saved. A store that
    cannot be read here, such as one that is closed or gives way to files, leaves the core's word: `save_token.prove`
    still keeps the save from landing twice.
    """
    from .vault_store import read

    try:
        with read.snapshot(Path(vault_root).resolve(), join_request=False) as view:
            said = view.connection.execute("SELECT value FROM store_meta WHERE key = ?", (OUTCOME + _token(token),)).fetchone()
    except Exception as error:  # noqa: BLE001 - see the docstring
        logger.info("the store could not be asked for a save that the core refused (%s)", _named(error))
        return False
    return said is not None and said[0] == SAVED


def _named(error: Exception) -> str:
    return str(getattr(error, "code", None) or type(error).__name__)


def _decide(root: Path, token: str, made: Sequence[Any]) -> Settled:
    """Insert ``cancelled`` under the boundary and the store's write lock, and read what stands.

    A core that died after its COMMIT moved the commit generation once, before it. What another writer prepared since,
    from the store as it was before the save, would pass for current, so a save that stands moves the generation here,
    before the boundary is free.
    """
    from . import write_intake, writer_lease
    from .collection_store import connection, preview, runtime
    from .vault_store import projector

    def work(writer: Any) -> Settled:
        manager = writer_lease.active_manager()
        with manager.projection_guard(
            root, operation="save_settle", holder_kind="command", acquire_seconds=CORE_HOLD_SECONDS,
        ):
            raw = writer.connection
            raw.execute(f"PRAGMA busy_timeout={int(CORE_HOLD_SECONDS * 1000)}")
            try:
                with writer.handle.transaction(collection_free=True) as tx:
                    tx.execute(_INSERT, (OUTCOME + token, CANCELLED))
                    found = dict(tx.execute("SELECT key, value FROM store_meta WHERE key IN (?, ?)",
                                            (OUTCOME + token, RESULT + token)))
                    if found[OUTCOME + token] != SAVED:
                        _take_back(root, tx, token, made)
            finally:
                raw.execute(f"PRAGMA busy_timeout={connection.BUSY_TIMEOUT_MS}")
            if found[OUTCOME + token] == SAVED:
                writer_lease._bump_commit_generation(
                    manager.config.state_dir, root, operation="save_settle", own=False)  # the core committed it
        kept = json.loads(found.get(RESULT + token, '{"terminal": null, "intents": []}'))
        return Settled(token, found[OUTCOME + token] == SAVED, kept["terminal"], kept["intents"])

    writer = preview.bound_writer(root)
    if writer is not None:
        return work(writer)
    server = runtime._server(root)
    if server is None:
        raise projector.StoreNotServed("no running service serves this vault's store")
    with write_intake.uncapped():  # the save has spent the cap on the core that went silent
        return server.call(lambda: work(preview.bound_writer(root)), wake_maintenance=False,
                           _accept_until=time.monotonic() + 3 * CORE_HOLD_SECONDS)


def _journal(root: Path, token: str) -> Path:
    """What the core wrote down of the save before it changed anything (`save/journal.rs`)."""
    from . import save_audit
    from .collection_store import connection

    return connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME) / f"{token}.jsonl"


def _take_back(root: Path, tx: sqlite3.Connection, token: str, made: Sequence[Any]) -> None:
    """Remove the files that `save_place` gave their names for a core that then made no commit.

    This is the only place that takes one back, whether the core died, refused, or heard the answer too late, and
    whether only some of the files were placed. It is inside the transaction that cancels the token, so the core cannot
    commit any more, and the save that is served here afterwards finds the names free.

    The core's journal names each file before it is placed. By then the store may have been free for others, so a file
    goes only while it is the staged one, by its number and its bytes, and no row of the store has it. The folders in
    ``made`` go where they are empty. After a process that died, an empty folder may stay.
    """
    from . import held_fs, upload_stage, vault

    try:
        written = _journal(root, token).read_bytes().splitlines()
    except FileNotFoundError:
        return
    placed: dict[str, tuple[str, int | None]] = {}
    for line in written:
        with contextlib.suppress(ValueError):  # a core that died may have left half a line
            entry = json.loads(line)
            if "command" in entry:
                placed.clear()  # the plan before this one was not committed
            elif "original" in entry:
                placed[entry["original"]] = (entry["sha256"], entry.get("inode"))
    if not placed:
        return
    stage = upload_stage._ensure_root(root).relative_to(root).as_posix()
    with (
        held_fs.acquire(root).require() as filesystem,
        filesystem.parent(stage, access="mutate").require() as staging,
    ):
        for path, staged in placed.items():
            if tx.execute("SELECT 1 FROM store_binaries WHERE path = ?", (path,)).fetchone() is None:
                _remove(filesystem, staging, path, staged)
    vault._remove_empty_created_dirs(list(made))


#: The errors of a path on which no placed file is: nothing is there, or a link or another disk, which nothing is placed on.
_NOT_PLACED_THERE = frozenset({"MISSING", "UNSAFE_PATH", "CROSS_DEVICE"})


def _nothing_placed(error: Any) -> bool:
    """Whether ``error`` proves that no file was placed at its path. A name that is too long comes without a code of its own."""
    return error is not None and (error.code in _NOT_PLACED_THERE
                                  or (error.cause is not None and error.cause.errno == errno.ENAMETOOLONG))


def _is_staged(file: Any, staged: tuple[str, int | None]) -> bool:
    """Whether ``file`` has the hash and the number of ``staged``."""
    if file.identity.inode != staged[1]:
        return False
    with os.fdopen(os.dup(file.descriptor), "rb") as held:
        return hashlib.file_digest(held, "sha256").hexdigest() == staged[0]


def _remove(filesystem: Any, staging: Any, path: str, staged: tuple[str, int | None]) -> None:
    """Remove the file at ``path`` if it has the hash and the number of ``staged``. A link is never followed.

    Someone may edit or replace the file while it is looked at. So it first goes to the private stage, where no other
    program finds it, and is looked at again. A file that is another one by then gets its name back. If that name is
    taken once more, the file stays in the stage, which removes no part without a lock.

    A file that cannot be looked at now, for want of a descriptor or a right, raises: the token stays open then, and a
    later settling takes the file back.
    """
    from . import held_fs, upload_stage

    folder, name = held_fs.split_relative(path)
    above = filesystem.parent(folder, access="mutate")
    if _nothing_placed(above.error):
        return
    with above.require() as parent:
        opened = filesystem.file(parent, name, access="mutate")
        if _nothing_placed(opened.error):
            return
        aside = f"{uuid.uuid4().hex}{upload_stage._PART_SUFFIX}"
        with opened.require() as file:
            if not _is_staged(file, staged):
                return
            filesystem.rename(file, staging, aside, replace=False).require()
        with filesystem.file(staging, aside, access="mutate").require() as file:
            if _is_staged(file, staged):
                filesystem.unlink(file).require()
                return
            kept = filesystem.rename(file, parent, name, replace=False)
        if kept.error is not None and kept.error.code == "DESTINATION_EXISTS":
            logger.warning("a file that changed while its save was cancelled stays in the stage as %s", aside)
        else:
            kept.require()


def claim(store: IdempotencyStore, key: str, digest: str, token: str) -> bool:
    """Write ``token`` into the save's claim, before the core is asked. False when the key has a claim already:
    the worker then serves the call, and settles or replays that claim.

    The claim names no owner, because the token decides it and not the door's life.
    """
    with store._connect() as conn:
        return conn.execute(
            "INSERT INTO mutations(key, digest, state, updated_at, core_token) VALUES (?, ?, 'executing', ?, ?) "
            "ON CONFLICT(key) DO NOTHING", (key, digest, store.clock(), _token(token)),
        ).rowcount == 1


def release(store: IdempotencyStore, key: str, token: str) -> None:
    """Drop the door's claim after the core refused the save before any write."""
    with store._connect() as conn:
        conn.execute("DELETE FROM mutations WHERE key = ? AND core_token = ? AND state = 'executing' "
                     "AND owner IS NULL", (key, token))
