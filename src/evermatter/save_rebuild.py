"""Regive Python the derivations of a withdrawn save command.

The watermarks and the page-queue handoff commit in the store itself. The
audit and row history are the work list, so an interrupted handoff needs
neither the engine's journals nor a second queue.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing, contextmanager
from contextvars import Context
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TYPE_CHECKING

from . import mode
from .cli_ops import OpError
from .collection_store import connection
from .vault_store import derivation, write
from .vault_store import mode as vault_mode

if TYPE_CHECKING:
    from .collection_store.runtime import StoreServer
    from .collection_store.writer import CollectionWriter

log = logging.getLogger(__name__)

_PREFIX = "save_rebuild:"
_PREFIX_END = "save_rebuild;"
_SWITCH_EPOCHS = "save_core_epochs"
PAGE_BATCH = 32
TURN_SECONDS = 0.1
_OPEN_WAIT_SECONDS = 0.25
_STORE_WAIT_MS = 25


def change_switch(config: dict, commands: Iterable[str], value: str, *, key: str) -> None:
    """Keep an off/on cycle visible even if the worker did not run between its switches."""
    old = config.get(key)
    switches = dict(old) if isinstance(old, Mapping) else {}
    old_epochs = config.get(_SWITCH_EPOCHS)
    epochs = dict(old_epochs) if isinstance(old_epochs, Mapping) else {}
    for command in commands:
        if switches.get(command) != value:
            epochs[command] = uuid.uuid4().hex
        switches[command] = value
    config[key], config[_SWITCH_EPOCHS] = switches, epochs


def activation(command: str) -> str | None:
    """Return the identity of the published switch that currently permits a save."""
    from . import save_route

    if not save_route.is_on(command):
        return None
    config = mode.read_config_if_valid()
    if config is None:
        return None
    epochs = config.get(_SWITCH_EPOCHS, {})
    return str(epochs.get(command, "")) if isinstance(epochs, Mapping) else None


@dataclass
class Window:
    epoch: str
    opened_at: str
    audit_start: int
    txn_start: int
    collection_start: dict[str, int]
    audit_through: int
    row_after: int
    ordinal_after: int = -1
    rows_done: bool = False
    audit_end: int | None = None
    txn_end: int | None = None
    withdrawn_at: str | None = None
    vector_through: int | None = None
    vectors_disabled: bool = False
    completed_at: str | None = None
    stopped: str | None = None

    @property
    def state(self) -> str:
        if self.stopped:
            return "blocked"
        if self.completed_at:
            return "completed"
        return "open" if self.withdrawn_at is None else "rebuilding"


def _heads(tx: sqlite3.Connection) -> tuple[int, int]:
    return tuple(tx.execute(
        "SELECT (SELECT coalesce(max(seq), 0) FROM store_audit), "
        "(SELECT coalesce(max(txn_id), 0) FROM txns)"
    ).fetchone())


def _windows(conn: sqlite3.Connection) -> dict[str, Window]:
    return {
        key.removeprefix(_PREFIX): Window(**json.loads(value))
        for key, value in conn.execute(
            "SELECT key, value FROM store_meta WHERE key >= ? AND key < ? ORDER BY key", (_PREFIX, _PREFIX_END)
        )
    }


def _keep(tx: sqlite3.Connection, command: str, window: Window) -> None:
    tx.execute(
        "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_PREFIX + command, json.dumps(asdict(window))),
    )


def open_window(tx: sqlite3.Connection, command: str, epoch: str) -> bool:
    """Record both histories once inside the transaction that admits this opening."""
    previous = _windows(tx).get(command)
    if previous is not None and previous.completed_at is None:
        return previous.state == "open" and previous.epoch == epoch
    if tx.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone() != (vault_mode.STORE_MODE,):
        return False
    audit, txn = _heads(tx)
    collections = dict(tx.execute(
        "SELECT collection_id, coalesce((SELECT max(txn_id) FROM txns AS t "
        "WHERE t.collection_id = c.collection_id), 0) FROM collections AS c"
    ))
    _keep(tx, command, Window(epoch, write.timestamp(), audit, txn, collections, audit, txn))
    return True


@contextmanager
def _short_transaction(writer: CollectionWriter, *, collection_free: bool = True):
    """A competing save gets the store before the next repair turn."""
    raw = writer.connection
    (timeout,) = raw.execute("PRAGMA busy_timeout").fetchone()
    raw.execute(f"PRAGMA busy_timeout={_STORE_WAIT_MS}")
    try:
        with writer.handle.transaction(collection_free=collection_free) as tx:
            yield tx
    finally:
        raw.execute(f"PRAGMA busy_timeout={timeout}")


def admit(root: Path, command: str, epoch: str) -> bool:
    """Open before sending the first request. A failed checkout leaves this save to Python."""
    from . import due_state_queue
    from .collection_store import preview, runtime

    server = runtime._server(root)
    if server is None or server.runtime is None or not due_state_queue.serves(root):
        return False

    def begin() -> bool:
        from .governance.principal import library_scope

        writer = preview.bound_writer(root)
        if writer is None or activation(command) != epoch:
            return False
        with library_scope(), derivation.scope(root), _short_transaction(writer) as tx:
            opened = open_window(tx, command, epoch)
        server._save_rebuild.watch()
        return opened

    try:
        with connection.store_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
            previous = _windows(reader).get(command)
        if previous is not None and previous.completed_at is None:
            return previous.state == "open" and previous.epoch == epoch
        # The checkpoint is a service write. It must not move this request's replay or receipt.
        return Context().run(
            server.call, begin, wake_maintenance=False, _accept_until=time.monotonic() + _OPEN_WAIT_SECONDS
        )
    except (OpError, connection.CollectionStoreError, sqlite3.Error):
        return False


def audit_batch(conn: sqlite3.Connection, after: int, through: int, *, limit: int | None = None):
    return conn.execute(
        f"SELECT seq, path, from_path, {write.RESETS_EVERY_LIFE} FROM store_audit "  # noqa: S608 - fixed store predicate
        "WHERE seq > ? AND seq <= ? ORDER BY seq LIMIT ?",
        (after, through, PAGE_BATCH if limit is None else limit),
    ).fetchall()


def pages(entries) -> list[str]:
    return list(dict.fromkeys(
        path for _seq, current, previous, _resets in entries
        for path in (current, previous) if path is not None
    ))


def _queue(tx: sqlite3.Connection, window: Window) -> None:
    assert window.audit_end is not None
    batch = audit_batch(tx, window.audit_through, window.audit_end)
    if any(resets for _, _, _, resets in batch):
        window.stopped = "store_replaced"
        return
    paths = pages(batch)
    if paths:
        (revision,) = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
        # A normal commit may have queued the very same current bytes with a room reservation or a move intent.
        waiting = dict(tx.execute(
            "SELECT path, operation FROM store_derivation_queue WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(paths),),
        ))
        derivation.enqueue(tx, [path for path in paths if waiting.get(path) != derivation.DERIVE],
                           [], revision, write.timestamp())
    window.audit_through = batch[-1][0] if batch else window.audit_end


def _page_debt(conn: sqlite3.Connection, window: Window) -> bool:
    return conn.execute(
        "SELECT 1 FROM store_audit AS a WHERE a.seq > ? AND a.seq <= ? AND "
        "(EXISTS (SELECT 1 FROM store_derivation_queue AS q WHERE q.path IN (a.path, a.from_path)) "
        "OR EXISTS (SELECT 1 FROM scope_set_queue AS q WHERE q.path IN (a.path, a.from_path)) "
        "OR EXISTS (SELECT 1 FROM graph_name_mention_pass_entities AS q WHERE q.path IN (a.path, a.from_path))) LIMIT 1",
        (window.audit_start, window.audit_end),
    ).fetchone() is not None


def _transaction_needed(
    conn: sqlite3.Connection, command: str, window: Window, current: Callable[[str], str | None]
) -> bool:
    if window.state == "open":
        return current(command) != window.epoch
    if window.state != "rebuilding":
        return False
    return (window.audit_through != window.audit_end or not window.rows_done
            or (window.vector_through is None and not _page_debt(conn, window)))


def stage(writer: CollectionWriter, command: str, current: Callable[[str], str | None] = activation) -> bool:
    """Take one bounded turn. The cursor moves in exactly the transaction that does its work."""
    from . import save_rebuild_rows

    previous = _windows(writer.connection).get(command)
    if previous is None or not _transaction_needed(writer.connection, command, previous, current):
        return False
    rows = previous.audit_end is not None and previous.audit_through == previous.audit_end \
        and not previous.rows_done
    wake = False
    with _short_transaction(writer, collection_free=not rows) as tx:
        window = _windows(tx)[command]
        if window.state == "open":
            if current(command) == window.epoch:
                return False
            window.audit_end, window.txn_end = _heads(tx)
            window.withdrawn_at = write.timestamp()
            if window.audit_end < window.audit_start or window.txn_end < window.txn_start:
                window.stopped = "store_replaced"
        elif window.audit_through != window.audit_end:
            _queue(tx, window)
            wake = True
        elif rows:
            save_rebuild_rows.advance(writer, tx, window)
        else:
            window.vectors_disabled = bool(os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"))
            window.vector_through = window.audit_end if window.vectors_disabled else window.audit_start
        _keep(tx, command, window)
    if wake:
        derivation.owe(writer.root)
    return True


def vector_batches(conn: sqlite3.Connection):
    for command, window in _windows(conn).items():
        if (window.state == "rebuilding" and window.vector_through is not None
                and window.vector_through != window.audit_end):
            yield command, window


def watching(root: Path) -> bool:
    """Whether a served store has had a Rust opening or a rebuild to resume."""
    from .collection_store import runtime

    server = runtime._SERVERS.get(root)
    return server is not None and server._save_rebuild.active


def record_vectors(root: Path, command: str, before: Window, through: int) -> bool:
    from .collection_store import preview, runtime

    server = runtime._server(root)
    if server is None:
        return False

    def keep() -> bool:
        from .governance.principal import library_scope

        writer = preview.bound_writer(root)
        if writer is None:
            return False
        with library_scope(), derivation.scope(root), _short_transaction(writer) as tx:
            window = _windows(tx).get(command)
            if window != before:
                return False
            window.vector_through = through
            _keep(tx, command, window)
        return True

    return server.call(keep, wake_maintenance=False, _accept_until=time.monotonic() + _OPEN_WAIT_SECONDS)


class Worker:
    """Drive the durable handoff between the existing store, vector and due-state workers."""

    def __init__(self) -> None:
        self.active = False
        self.next_at = 0.0
        self.due = None

    def watch(self) -> None:
        self.active, self.next_at = True, 0.0

    def resume(self, server: StoreServer) -> None:
        try:
            with connection.store_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
                self.active = any(window.state in ("open", "rebuilding") for window in _windows(reader).values())
        except (connection.CollectionStoreError, sqlite3.Error, ValueError):
            self.active = True
        self.due, self.next_at = None, 0.0

    def wait(self, now: float) -> float:
        return max(0.0, self.next_at - now) if self.active else float("inf")

    def turn(self, server: StoreServer, now: float) -> None:
        from . import due_state_queue, semantic_drain
        from .collection_store.preview import preview_store
        from .governance.principal import library_scope

        if not self.active or now < self.next_at or server.runtime is None or server._idle_released():
            return
        self.next_at = now + TURN_SECONDS
        try:
            with connection.store_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
                windows = _windows(reader)
                changing = next((command for command, window in windows.items()
                                 if _transaction_needed(reader, command, window, activation)), None)
            if changing is not None:
                with library_scope(), derivation.scope(server.root), preview_store(server.root, server.runtime) as writer:
                    stage(writer, changing)
                semantic_drain.signal(server.root)
                return
            ready = next(((command, window) for command, window in windows.items()
                          if window.state == "rebuilding" and window.vector_through == window.audit_end
                          and window.vector_through is not None), None)
            if ready is not None:
                self._due_turn(server, ready, due_state_queue)
            self.active = any(window.state in ("open", "rebuilding") for window in windows.values())
            self.next_at = now + 1
        except (OpError, connection.CollectionStoreError, sqlite3.OperationalError):
            # A request or a lease handoff can take the checkout first.
            self.next_at = now + 1
        except Exception:  # noqa: BLE001 - canonical saves must continue while a failed rebuild remains pending
            self.next_at = now + 5
            log.warning("save withdrawal rebuild will retry", exc_info=True)

    def _due_turn(self, server, ready, queue) -> None:
        from .collection_store.preview import preview_store
        from .governance.principal import library_scope

        command, window = ready
        projection = queue._held(server.root)
        if projection is None:
            return
        identity = (command, window.opened_at, projection)
        if self.due != identity:
            projection._mark_lost(inline=False)
            self.due = identity
            return
        with projection.lock:
            if projection.lost or projection.rebuilding or projection.saved_payload is not projection.published:
                return
        with library_scope(), derivation.scope(server.root), preview_store(server.root, server.runtime) as writer:
            with _short_transaction(writer) as tx:
                if _windows(tx).get(command) == window:
                    window.completed_at = write.timestamp()
                    _keep(tx, command, window)
        self.due = None


def status(root: Path | None) -> dict:
    """Expose the rebuild's phase and watermarks without collection IDs or paths."""
    if root is None:
        return {}
    path = connection.store_path(root)
    if not path.is_file():
        return {}
    try:
        with closing(connection.open_reader(path, busy_timeout_ms=_STORE_WAIT_MS)) as reader:
            return {command: {"state": window.state, **{
                field.name: getattr(window, field.name) for field in fields(Window)
                if field.name not in ("epoch", "collection_start")
            }, "collections_at_open": len(window.collection_start)}
                for command, window in _windows(reader).items()}
    except (connection.CollectionStoreError, sqlite3.Error, ValueError):
        return {"state": "unavailable"}
