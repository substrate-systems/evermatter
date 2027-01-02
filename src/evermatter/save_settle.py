"""Settle a save that the save core was asked for, so that it happens exactly once.

Each save that may go to the core has a token T. The door writes T into the save's idempotency claim before it
asks the core (`claim`), and the core's commit begins with the unique row `core.outcome.T` = ``saved``. When the
core says nothing, this process inserts the same row as ``cancelled`` (`settle`), so the store decides: either
the core's commit stands, or it can never land. A save that is served here afterwards turns ``cancelled`` into
``saved`` in the transaction that holds its pages (`turn`), so a kill at any point leaves one provable outcome.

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
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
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
#: How long a core may keep this process from the vault boundary or the store's write lock before it is killed.
CORE_HOLD_SECONDS = 2.0
#: How long a claim is settled from its token. The core drops an outcome row seven days after its commit, and a
#: dropped row would read as a save that never landed, so a claim stops one day earlier.
CLAIM_SECONDS = 6 * 86_400.0
#: How old a token may be when the core commits its save (`FRESH_MS` in the core's `save/token.rs`; a test compares the two).
FRESH_MS = 3_600_000
_INSERT = "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING"
_TURN = _INSERT.replace("NOTHING", f"UPDATE SET value = excluded.value WHERE value = '{CANCELLED}'")


@dataclass(frozen=True)
class Settled:
    """The outcome of ``token``, which no process can change any more, except this save's own commit here."""

    token: str
    saved: bool
    #: The terminal that the core's commit stored, or None where a commit of this process saved it.
    result: dict[str, Any] | None = None
    #: The work that the core left to the door with it (`save_door.follow_saved`).
    intents: list[dict[str, Any]] = field(default_factory=list)
    #: Of a call of several files, each file that the core was asked for, by its place in the call. The call is ``saved``
    #: when every file of it is, and has no result of its own.
    parts: dict[int, Settled] | None = None
    #: The save did not land, and yet these files of it stand in the vault: the service started again before this was settled and
    #: took a file up as one that someone put there, or someone has written in it. Nobody may make the save again, because
    #: the file would be there twice. Its outcome is unknown, as that of a save which this process made and stopped in, and
    #: the person is told which files they are.
    left: tuple[str, ...] = ()


@dataclass
class _Serving:
    token: str
    #: Whether a transaction of this save turned the outcome. Its later transactions then find ``saved``.
    turned: bool = field(default=False)


#: The token that arrived with this request, in a cell that the request's outermost claim empties.
_ARRIVED: ContextVar[list[str] | None] = ContextVar("evermatter_save_token", default=None)
_SERVING: ContextVar[_Serving | None] = ContextVar("evermatter_save_served", default=None)


def _token(token: str) -> str:
    if uuid.UUID(token).hex != token:
        raise ValueError("a save token is 32 lowercase hexadecimal digits")
    return token


def asked_at(token: str) -> float:
    """When ``token`` was made, in seconds: a save's token starts with its time (`save_protocol.new_token`)."""
    return int(token[:12], 16) / 1000


@contextmanager
def arriving(token: str) -> Iterator[None]:
    """Bind the token of a save that the core was asked for to the request that now serves it here."""
    bound = _ARRIVED.set([_token(token)])
    try:
        yield
    finally:
        _ARRIVED.reset(bound)


def arrived() -> str | None:
    """This request's token, once: a mutation inside the save is not the save."""
    cell = _ARRIVED.get()
    return cell.pop() if cell else None


@contextmanager
def serving(token: str | None) -> Iterator[None]:
    """Serve the save of a cancelled ``token`` in the body, whose own commit makes it ``saved``."""
    bound = None if token is None else _SERVING.set(_Serving(token))
    try:
        yield
    finally:
        if bound is not None:
            _SERVING.reset(bound)


def turn(tx: sqlite3.Connection, *, requested: bool = False) -> None:
    """Make the save that this request serves ``saved``, in the open transaction that holds its pages or rows.

    An earlier step of the command does not count unless it is ``requested``: `writer_lease.mutation_step`
    explains the two. A request without a token pays one context lookup.
    """
    save = _SERVING.get()
    if save is None:
        return
    from . import writer_lease

    if writer_lease.in_mutation_step() and not requested:
        return
    if tx.execute(_TURN, (OUTCOME + save.token, SAVED)).rowcount == 1:
        tx.execute(_INSERT, (RESULT + save.token, BY_PYTHON))
        save.turned = True
    elif not save.turned:
        # Someone else saved it. This transaction rolls back, and the claim keeps the token for the next retry.
        raise writer_lease.committed_result_lost()


class Pending(OpError):
    """The claim keeps the save for settlement on retry."""

    def __init__(self) -> None:
        super().__init__(
            "MUTATION_ACKNOWLEDGEMENT_PENDING",
            "The save's outcome is not known yet, because its store cannot be asked now.",
            "Send the same call again shortly.",
            details={"status": "uncertain", "committed": None},
        )


def not_known() -> Pending:
    return Pending()


def settle(vault_root: Path, token: str, made: Sequence[Any] = ()) -> Settled:
    """Cancel ``token`` unless it is saved, and return the outcome that stands.

    A core that keeps the boundary or the store's write lock past `CORE_HOLD_SECONDS` is killed, and the settling
    is tried once more. Raises `not_known` for every failure to decide, and nothing else: another holder, a store
    that is closed or not served here, a lease that is gone, a core that does not die. The core may have saved, so
    an error that says otherwise lets the caller save a second time. The claim stands, and its retry settles.

    ``made`` are the folders that this process made for the files of the save (`save_place.place`). They go with these.
    """
    from . import save_door

    root = Path(vault_root).resolve()
    _token(token)
    try:
        return _decide(root, token, made)
    except Exception as error:  # noqa: BLE001 - see the docstring
        failure = error
    try:
        # No core keeps a store that is not served here from this process, so it lives on.
        if _kept_out(failure) and save_door.kill(root):
            return _decide(root, token, made)
    except Exception as error:  # noqa: BLE001 - a kill that fails decides nothing either
        failure = error
    logger.warning("a save that the core was asked for could not be settled (%s)", _named(failure))
    raise not_known() from failure


def settle_claim(vault_root: Path, named: str) -> Settled:
    """Settle what a claim names (`IdempotencyStore.open_token`): one token, or the files of a call of several."""
    if not named.startswith("["):
        return settle(vault_root, named)
    files = json.loads(named)
    parts = {index: settle(vault_root, file["token"]) for index, file in enumerate(files) if file is not None}
    return Settled(named, len(parts) == len(files) and all(part.saved for part in parts.values()), parts=parts,
                   left=tuple(path for part in parts.values() for path in part.left))


def stands(vault_root: Path, token: str) -> bool:
    """Whether the store holds the save of ``token``, by one read, after a core that answered and claims no save.

    A core that refuses a save which it committed breaks its protocol. Python would then refuse the same save for its
    own reason, a page that has moved on for example, and the caller would hear that nothing was saved. A store that
    cannot be read here, such as one that is closed or gives way to files, leaves the core's word: `turn` still keeps
    the save from landing twice.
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


def _kept_out(error: Exception) -> bool:
    if isinstance(error, sqlite3.Error):
        return getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    return getattr(error, "code", None) == "MUTATION_BUSY" or getattr(error, "store_held", False)


def _decide(root: Path, token: str, made: Sequence[Any]) -> Settled:
    """Insert ``cancelled`` under the boundary and the store's write lock, and read what stands."""
    from . import write_intake, writer_lease
    from .collection_store import connection, preview, runtime
    from .vault_store import projector

    def work(writer: Any) -> Settled:
        manager = writer_lease.active_manager()
        left: tuple[str, ...] = ()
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
                    with writer.handle.transaction(collection_free=True) as tx:
                        left = _take_back(root, tx, token, made)
            finally:
                raw.execute(f"PRAGMA busy_timeout={connection.BUSY_TIMEOUT_MS}")
        kept = json.loads(found.get(RESULT + token, '{"terminal": null, "intents": []}'))
        return Settled(token, found[OUTCOME + token] == SAVED, kept["terminal"], kept["intents"], left=left)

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


def _take_back(root: Path, tx: sqlite3.Connection, token: str, made: Sequence[Any]) -> tuple[str, ...]:
    """Remove the files that `save_place` gave their names for a core that then made no commit.

    This is the only place that takes one back, whether the core died, refused, or heard the answer too late, and
    whether only some of the files were placed. The token is cancelled by a commit before this, so the core cannot commit
    any more, and the save that is served here afterwards finds the names free. A core that was killed in its COMMIT can
    leave a commit that nobody sees until the store is opened anew. The commit of the cancelling replaces that one, so a
    file never goes before it. When this process ends between the two, the next settling takes the files back.

    The core's journal names each file before it is placed. By then the store may have been free for others, so a file
    goes only while it is the staged one, by its number and its bytes, and no row of the store has it. The folders in
    ``made`` go where they are empty. After a process that died, an empty folder may stay.

    Returns the paths of the files that stand all the same (`Settled.left`).
    """
    from . import held_fs, vault

    try:
        written = _journal(root, token).read_bytes().splitlines()
    except FileNotFoundError:
        return ()
    placed: dict[str, tuple[str, int | None]] = {}
    for line in written:
        with contextlib.suppress(ValueError):  # a core that died may have left half a line
            entry = json.loads(line)
            if "command" in entry:
                placed.clear()  # the plan before this one was not committed
            elif "original" in entry:
                placed[entry["original"]] = (entry["sha256"], entry.get("inode"))
    if not placed:
        return ()
    left = []
    with held_fs.acquire(root).require() as filesystem:
        for path, staged in placed.items():
            row = tx.execute("SELECT sha256 FROM store_binaries WHERE path = ?", (path,)).fetchone()
            if _stays(filesystem, path, staged, None if row is None else row[0]):
                left.append(path)
    vault._remove_empty_created_dirs(list(made))
    return tuple(left)


#: The errors of a path on which no placed file is: nothing is there, or a link or another disk, which nothing is placed on.
_NOT_PLACED_THERE = frozenset({"MISSING", "UNSAFE_PATH", "CROSS_DEVICE"})


def _nothing_placed(error: Any) -> bool:
    """Whether ``error`` proves that no file was placed at its path. A name that is too long comes without a code of its own."""
    return error is not None and (error.code in _NOT_PLACED_THERE
                                  or (error.cause is not None and error.cause.errno == errno.ENAMETOOLONG))


def _stays(filesystem: Any, path: str, staged: tuple[str, int | None], row: str | None) -> bool:
    """Remove the file at ``path`` if it has the hash and the number of ``staged`` and no row, and say whether the staged file
    stands there afterwards. ``row`` is the hash that the store has for the path. Where nothing is there, a row with these
    bytes is of a file that the media store took away, and still of this save. A link is never followed.

    A file that cannot be looked at now, for want of a descriptor or a right, raises: the token stays open then, and a
    later settling takes the file back.
    """
    from . import held_fs

    folder, name = held_fs.split_relative(path)
    above = filesystem.parent(folder, access="mutate")
    if _nothing_placed(above.error):
        return row == staged[0]
    with above.require() as parent:
        opened = filesystem.file(parent, name, access="mutate")
        if _nothing_placed(opened.error):
            return row == staged[0]
        with opened.require() as file:
            if file.identity.inode != staged[1]:
                return False  # another one, which someone put there
            if row is not None:
                return True
            with os.fdopen(os.dup(file.descriptor), "rb") as held:
                if hashlib.file_digest(held, "sha256").hexdigest() != staged[0]:
                    return True  # someone has written in it since
            filesystem.unlink(file).require()
        filesystem.flush_directory(parent).require()
    return False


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
