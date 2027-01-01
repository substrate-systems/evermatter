"""Regive Python the derivations of a withdrawn save command.

The watermarks and the page-queue handoff commit in the store itself. The
audit and row history are the work list, so an interrupted handoff needs
neither the engine's journals nor a second queue.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing, contextmanager
from contextvars import Context
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from . import mode
from .cli_ops import OpError
from .collection_store import connection
from .vault_store import (
    canonicity,
    derivation,
    name_mention_pass,
    ownership,
    path_keys,
    relationships,
    write,
)
from .vault_store import mode as vault_mode

if TYPE_CHECKING:
    from .collection_store.runtime import StoreServer
    from .collection_store.writer import CollectionWriter

#: What a reader says while a rebuild is open. An agent can repeat it as it is.
NOTICE = (
    "Evermatter is checking its recent saves again, so until it has finished, a search, a link, a date or a total may "
    "leave one of them out or show it as it was."
)

log = logging.getLogger(__name__)

_KEY = "save_rebuild:store"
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


def _engine_turned_off(root: Path) -> bool:
    """Whether a setting of this service keeps its engine off, so that Python makes the saves from here on.

    An engine that is down, or that the release does not have, may be back at any moment, so it is not off. A command
    line that holds the store reads the settings of its shell and not the service's, so it does not judge them.
    """
    from . import due_state_queue, read_engine_client

    return due_state_queue.serves(root) and read_engine_client.permission().state is not None


def activation(root: Path, command: str) -> str | None:
    """Return the identity of the published switch that currently permits a save."""
    from . import save_route

    if not save_route.is_on(command) or _engine_turned_off(root):
        return None
    config = mode.read_config_if_valid()
    if config is None:
        return None
    epochs = config.get(_SWITCH_EPOCHS, {})
    return str(epochs.get(command, "")) if isinstance(epochs, Mapping) else None


@dataclass
class Window:
    """The store's one interval, from the first save that the core may make to the end of the rebuild after a withdrawal.

    Every command that the core saves joins it. The withdrawal of any of them ends it for all, because the histories name
    each change once and not the writer that derived its rows. So the store is rebuilt once, however many commands go
    back, and a command that stays on opens the next interval with its first save after that.
    """

    #: Each command that joined, with the identity of the switch that let it.
    commands: dict[str, str]
    opened_at: str
    audit_start: int
    txn_start: int
    #: The last audit entry that was handed on, or the last page of a rebuild of the whole store. `audit_end` at the end.
    audit_through: int | str
    row_after: int
    ordinal_after: int = -1
    rows_done: bool = False
    rollup_after: str = ""
    rollup_building: str | None = None
    rollups_done: bool = False
    audit_end: int | None = None
    txn_end: int | None = None
    withdrawn_at: str | None = None
    #: As `audit_through`, for the vectors. None until each page is derived.
    vector_through: int | str | None = None
    #: Why no vector is written again, when this process can encode none.
    vectors_skipped: str | None = None
    reminders_done: bool = False
    completed_at: str | None = None
    #: Why the histories do not name what the core wrote. The rebuild then takes each page and row of the store.
    whole: str | None = None
    #: What could not be derived and was left out, by its path in the vault, with the reason.
    skipped: dict[str, str] = field(default_factory=dict)
    #: Why the last turn failed, until one succeeds.
    error: str | None = None

    @property
    def state(self) -> str:
        if self.completed_at:
            return "completed"
        return "open" if self.withdrawn_at is None else "rebuilding"

    def owes(self) -> list[str]:
        """What is still to be written again, in the order in which the turns take it."""
        done = {"pages": self.audit_through == self.audit_end, "rows": self.rollups_done,
                "vectors": self.vector_through == self.audit_end, "reminders": self.reminders_done}
        return [] if self.state != "rebuilding" else [part for part, ended in done.items() if not ended]

    def take_whole(self, reason: str) -> None:
        """Start over with every page and row of the store."""
        self.whole, self.audit_through, self.row_after, self.ordinal_after = reason, "", 0, -1

    def report(self) -> dict:
        return {
            "state": self.state,
            "commands": sorted(self.commands),
            "opened_at": self.opened_at,
            "withdrawn_at": self.withdrawn_at,
            "completed_at": self.completed_at,
            "audit_start": self.audit_start,
            "audit_end": self.audit_end,
            "audit_through": self.audit_through,
            "txn_start": self.txn_start,
            "txn_end": self.txn_end,
            "row_after": self.row_after,
            "rollups_done": self.rollups_done,
            "vector_through": self.vector_through,
            "vectors_skipped": self.vectors_skipped,
            "owes": self.owes(),
            "whole": self.whole,
            "skipped": self.skipped,
            "stopped": self.error,
        }


class Opening(NamedTuple):
    """The interval as one command that joined it sees it (`save_route._is_open`)."""

    state: str
    epoch: str


def _heads(tx: sqlite3.Connection) -> tuple[int, int]:
    return tuple(tx.execute(
        "SELECT (SELECT coalesce(max(seq), 0) FROM store_audit), "
        "(SELECT coalesce(max(txn_id), 0) FROM txns)"
    ).fetchone())


class Unusable(Exception):
    """One page or collection that cannot be derived. The next turn leaves it out, so that it holds back nothing else."""

    def __init__(self, path: str, error: Exception) -> None:
        super().__init__(path)
        self.path, self.code = path, getattr(error, "code", None) or type(error).__name__


@contextmanager
def only(path: str):
    """Lay a failure on ``path``. One of the store itself ends the turn instead, and the next turn tries again."""
    try:
        yield
    except (connection.CollectionStoreError, sqlite3.OperationalError):
        raise
    except Exception as error:
        raise Unusable(path, error) from error


def interval(conn: sqlite3.Connection) -> Window | None:
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (_KEY,)).fetchone()
    if row is None:
        return None
    try:
        return Window(**json.loads(row[0]))
    except (TypeError, ValueError):
        # Another release's record. Nothing says what the core wrote, so the whole store is derived again.
        audit, txn = _heads(conn)
        now = write.timestamp()
        window = Window({}, now, 0, 0, 0, 0, audit_end=audit, txn_end=txn, withdrawn_at=now)
        window.take_whole("record_unreadable")
        return window


def _window(conn: sqlite3.Connection, command: str) -> Opening | None:
    window = interval(conn)
    if window is None or command not in window.commands:
        return None
    return Opening(window.state, window.commands[command])


def _keep(tx: sqlite3.Connection, window: Window) -> None:
    if window.state == "rebuilding" and not window.owes():
        window.completed_at, window.error = write.timestamp(), None
    tx.execute(
        "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_KEY, json.dumps(asdict(window))),
    )


def rebuilding(conn: sqlite3.Connection) -> bool:
    """Whether a reader of ``conn`` meets rows that a rebuild still has to write again."""
    window = interval(conn)
    return window is not None and window.state == "rebuilding"


def notice(root: Path) -> str | None:
    """What a reader of this vault says of a rebuild now, or None."""
    from .vault_store import read

    if not vault_mode.store_mode_for_reads(root):
        return None
    try:
        with read.snapshot(root) as view:
            return NOTICE if rebuilding(view.connection) else None
    except connection.CollectionStoreError:
        log.debug("a reader could not look for a rebuild", exc_info=True)
        return None


def with_notice(root: Path, command: str, action: object, reply: object) -> object:
    """A released read of records or plans with the notice, because its dates and totals follow the same rows."""
    from . import operation_entries

    if not isinstance(reply, dict) or "error" in reply or reply.get("withheld") or not any(
            entry.action == action and entry.effect == "read" for entry in operation_entries.OPERATIONS[command].entries):
        return reply
    said = notice(root)
    return reply if said is None else {"notice": said, **reply}


def open_window(tx: sqlite3.Connection, command: str, epoch: str) -> bool:
    """Let ``command`` join the store's interval, and start one from both histories' heads when none stands.

    While an interval is rebuilt, no command opens. Python makes every save until then.
    """
    window = interval(tx)
    if window is not None and window.completed_at is None:
        if window.state != "open" or window.commands.get(command, epoch) != epoch:
            return False
        if command not in window.commands:
            window.commands[command] = epoch
            _keep(tx, window)
        return True
    if tx.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone() != (vault_mode.STORE_MODE,):
        return False
    audit, txn = _heads(tx)
    _keep(tx, Window({command: epoch}, write.timestamp(), audit, txn, audit, txn))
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

    def begin(held: CollectionWriter | None = None) -> bool:
        from .governance.principal import library_scope

        writer = preview.bound_writer(root) if held is None else held
        if writer is None or activation(root, command) != epoch:
            return False
        with library_scope(), derivation.scope(root), _short_transaction(writer) as tx:
            opened = open_window(tx, command, epoch)
        server._save_rebuild.watch()
        return opened

    try:
        with connection.store_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
            window = interval(reader)
        if window is not None and window.completed_at is None and (
                window.state != "open" or command in window.commands):
            return window.state == "open" and window.commands[command] == epoch
        # The checkpoint is a service write. It must not move this request's replay or receipt.
        if (held := preview.bound_writer(root)) is not None:
            # A save of a store vault runs on the store thread, where a call to that thread would wait for itself.
            return Context().run(begin, held)
        return Context().run(
            server.call, begin, wake_maintenance=False, _accept_until=time.monotonic() + _OPEN_WAIT_SECONDS
        )
    except (OpError, connection.CollectionStoreError, sqlite3.Error) as error:
        log.info("the opening of %s was not recorded (%s)", command, getattr(error, "code", type(error).__name__))
        return False


def batch(
    conn: sqlite3.Connection, window: Window, after: int | str | None, limit: int | None = None,
) -> tuple[list[str], int | str | None]:
    """The next paths that the interval owes past the cursor ``after``, and the cursor behind them."""
    limit = PAGE_BATCH if limit is None else limit
    if window.whole:
        paths = [path for (path,) in conn.execute(
            # A leftover key names a path that a page has left, and a file may have lost its key.
            "SELECT path FROM store_pages WHERE path > ?1 UNION SELECT path FROM store_binaries WHERE path > ?1 "
            "UNION SELECT path FROM store_path_keys WHERE path > ?1 ORDER BY path LIMIT ?2", (after, limit))]
        return paths, paths[-1] if len(paths) == limit else window.audit_end
    entries = conn.execute(
        "SELECT seq, path, from_path FROM store_audit WHERE seq > ? AND seq <= ? ORDER BY seq LIMIT ?",
        (after, window.audit_end, limit),
    ).fetchall()
    through = entries[-1][0] if entries else window.audit_end
    paths = [path for _seq, *both in entries for path in both if path is not None]
    return list(dict.fromkeys([*paths, *_linked(conn, after, through)])), through


def _linked(conn: sqlite3.Connection, after: int | str | None, through: int | str | None) -> list[str]:
    """The pages at both ends of each link of an observation that came or went between these two audit entries.

    Such a link leaves the text of both pages alone, so the audit has no entry of them, and the core derived rows of both.
    """
    units, links = relationships.unit_source(conn), relationships.edge_source(conn)
    return [path for pair in conn.execute(
        f"SELECT source.parent_path, coalesce(target.parent_path, link.target_page_path) FROM {links} AS link "  # noqa: S608 - names of this code
        "JOIN (SELECT min(revision) AS low, max(revision) AS high FROM store_audit WHERE seq > ? AND seq <= ?) AS span "
        "ON link.created_revision BETWEEN span.low AND span.high OR link.retired_revision BETWEEN span.low AND span.high "
        f"JOIN {units} AS source ON source.id = link.source_unit_id "
        f"LEFT JOIN {units} AS target ON target.id = link.target_unit_id ORDER BY link.id",
        (after, through)) for path in pair if path is not None]


def _redo(tx: sqlite3.Connection, path: str) -> None:
    """Write again what the commit of a page stores beside its bytes, as the audit does (`save_audit_child`).

    The derivation queue derives none of it: the header as JSON, the custody row and the path's key. What only the stored
    row of a page knows stays, for example which page it is a copy of. A path that a page or a file has left keeps neither
    a key nor a custody row: a leftover key would hold its name.
    """
    page = tx.execute(
        "SELECT body, sha256, size, revision, frontmatter_json FROM store_pages WHERE path = ?", (path,)).fetchone()
    file = page or tx.execute("SELECT NULL, sha256, size, revision, NULL FROM store_binaries WHERE path = ?", (path,)).fetchone()
    path_keys.record(tx, pages=[path] if page else (), binaries=[path] if file and not page else (), removed=[path])
    if file is None:
        canonicity.remove(tx, path)
        return
    body, sha256, size, revision, stored = file
    if page and (header := write.frontmatter_json(body)) != stored:
        tx.execute("UPDATE store_pages SET frontmatter_json = ? WHERE path = ?", (header, path))
    if not canonicity.present(tx):
        return
    kept, superseded = tx.execute(
        f"SELECT origin, superseded_revision FROM {canonicity.TABLE} WHERE path = ?", (path,),  # noqa: S608 - fixed table
    ).fetchone() or ("unknown", None)
    said = tx.execute(
        "SELECT origin FROM store_audit WHERE path = ? AND revision = ? AND sha256 = ? AND operation IN ('write', 'import') "
        "AND reason IS NOT ? ORDER BY seq DESC LIMIT 1", (path, revision, sha256, write.SUPERSEDED_ORIGIN_REASON)).fetchone()
    record = canonicity.record_page if page else canonicity.record_binary
    record(tx, path, sha256, size, max(revision, superseded or 0), origin=said[0] if said else kept)


def _queue(tx: sqlite3.Connection, root: Path, window: Window) -> None:
    paths, through = batch(tx, window, window.audit_through)
    touched = [path for path in paths if path not in window.skipped]
    for path in touched:
        with only(path):
            _redo(tx, path)
    paths = [path for path in touched if ownership.is_markdown(path) or ownership.is_schema_overlay(path)]
    if paths:
        (revision,) = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
        # A normal commit may have queued the very same current bytes with a room reservation or a move intent.
        waiting = dict(tx.execute(
            "SELECT path, operation FROM store_derivation_queue WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(paths),),
        ))
        binaries = {path for (path,) in tx.execute(
            "SELECT path FROM store_binaries WHERE path IN (SELECT value FROM json_each(?))", (json.dumps(paths),)
        )}
        derived = [path for path in paths if path not in binaries and waiting.get(path) != derivation.DERIVE]
        # The core also derived rows of the pages that link to a saved page or name it. The worker reaches the first when
        # the page counts as moved and the others by a walk for each name, both in bounded batches. A rebuild of the whole
        # store derives each of them anyway.
        moved = frozenset() if window.whole else frozenset(derived)
        derivation.enqueue(tx, derived, [], revision, write.timestamp(), moved=moved)
        if not window.whole:
            tx.execute(
                "UPDATE store_derivation_queue SET relationship_move = 1 WHERE path IN (SELECT value FROM json_each(?))",
                (json.dumps([path for path in paths if waiting.get(path) == derivation.DERIVE]),),
            )
            entities = name_mention_pass.entity_paths(paths)
            name_mention_pass.retain(tx, entities, {}, name_mention_pass.canonical_name_spellings(tx, root, entities))
    window.audit_through = through


def _page_debt(conn: sqlite3.Connection, window: Window) -> bool:
    """Whether a page of the interval still waits. One that failed its retries does not: it stands in the queue's own
    figures, and the reader's notice names it."""
    if window.whole:
        return conn.execute(
            "SELECT EXISTS (SELECT 1 FROM store_derivation_queue WHERE attempts < ?) "
            "OR EXISTS (SELECT 1 FROM scope_set_queue) OR EXISTS (SELECT 1 FROM graph_name_mention_pass_entities)",
            (derivation.ATTEMPTS,)).fetchone() == (1,)
    waits = {path for (path,) in conn.execute("SELECT path FROM store_derivation_queue WHERE attempts < ?", (derivation.ATTEMPTS,))}
    if waits and not waits.isdisjoint(_linked(conn, window.audit_start, window.audit_end)):
        return True
    return conn.execute(
        "SELECT 1 FROM store_audit AS a WHERE a.seq > ? AND a.seq <= ? AND "
        "(EXISTS (SELECT 1 FROM store_derivation_queue AS q WHERE q.path IN (a.path, a.from_path) AND q.attempts < ?) "
        "OR EXISTS (SELECT 1 FROM scope_set_queue AS q WHERE q.path IN (a.path, a.from_path)) "
        "OR EXISTS (SELECT 1 FROM graph_name_mention_pass_entities AS q WHERE q.path IN (a.path, a.from_path))) LIMIT 1",
        (window.audit_start, window.audit_end, derivation.ATTEMPTS),
    ).fetchone() is not None


def _no_encoder() -> str | None:
    from . import embeddings

    return embeddings.backend_disabled()


def _transaction_needed(
    conn: sqlite3.Connection, root: Path, window: Window, current: Callable[[Path, str], str | None]
) -> bool:
    if window.state == "open":
        return any(current(root, command) != epoch for command, epoch in window.commands.items())
    if window.state != "rebuilding":
        return False
    if window.audit_through != window.audit_end or not window.rollups_done:
        return True
    if window.vector_through is None:
        return not _page_debt(conn, window)
    return owes_vectors(window) and _no_encoder() is not None


def stage(writer: CollectionWriter, current: Callable[[Path, str], str | None] = activation) -> bool:
    """Take one bounded turn. The cursor moves in exactly the transaction that does its work."""
    try:
        return _stage(writer, current)
    except Unusable as bad:
        log.warning("the rebuild after a withdrawal leaves out %s (%s)", bad.path, bad.code, exc_info=bad.__cause__)
        with _short_transaction(writer) as tx:
            window = interval(tx)
            if window is not None:
                window.skipped[bad.path] = bad.code
                _keep(tx, window)
        return True


def _stage(writer: CollectionWriter, current: Callable[[Path, str], str | None]) -> bool:
    from . import save_rebuild_rows

    previous = interval(writer.connection)
    if previous is None or not _transaction_needed(writer.connection, writer.root, previous, current):
        return False
    rows = previous.audit_end is not None and previous.audit_through == previous.audit_end \
        and not previous.rollups_done
    wake = False
    with _short_transaction(writer, collection_free=not rows) as tx:
        window = interval(tx)
        if window is None or not _transaction_needed(tx, writer.root, window, current):
            return False
        if window.state == "open":
            window.audit_end, window.txn_end = _heads(tx)
            window.withdrawn_at = write.timestamp()
            if window.audit_end < window.audit_start or window.txn_end < window.txn_start or tx.execute(
                f"SELECT 1 FROM store_audit WHERE seq > ? AND {write.RESETS_EVERY_LIFE} LIMIT 1",  # noqa: S608 - fixed text
                (window.audit_start,),
            ).fetchone() is not None:
                window.take_whole("store_replaced")
        elif window.audit_through != window.audit_end:
            _queue(tx, writer.root, window)
            wake = True
        elif rows:
            save_rebuild_rows.advance(writer, tx, window)
        else:
            window.vectors_skipped = _no_encoder()
            window.vector_through = (
                window.audit_end if window.vectors_skipped else "" if window.whole else window.audit_start)
        window.error = None
        _keep(tx, window)
    if wake:
        derivation.owe(writer.root)
    return True


def owes_vectors(window: Window | None) -> bool:
    return (window is not None and window.state == "rebuilding" and window.vector_through is not None
            and window.vector_through != window.audit_end)


def watching(root: Path) -> bool:
    """Whether a served store has had a Rust opening or a rebuild to resume."""
    from .collection_store import runtime

    server = runtime._SERVERS.get(root)
    return server is not None and server._save_rebuild.active


def record_vectors(root: Path, before: Window, through: int | str | None, error: str | None = None) -> bool:
    """Move the vectors' cursor, or say why it stays."""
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
            window = interval(tx)
            if window is None or (window.opened_at, window.vector_through) != (before.opened_at, before.vector_through):
                return False
            window.vector_through, window.error = through, error
            _keep(tx, window)
        return True

    return server.call(keep, wake_maintenance=False, _accept_until=time.monotonic() + _OPEN_WAIT_SECONDS)


class Worker:
    """Drive the durable handoff between the existing store, vector and due-state workers."""

    def __init__(self) -> None:
        self.active = False
        self.next_at = 0.0
        self.due = None
        self.logged: set[str] = set()

    def watch(self) -> None:
        self.active, self.next_at = True, 0.0

    def resume(self, server: StoreServer) -> None:
        try:
            with connection.store_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
                window = interval(reader)
            self.active = window is not None and window.state in ("open", "rebuilding")
        except (connection.CollectionStoreError, sqlite3.Error):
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
                window = interval(reader)
                changing = window is not None and _transaction_needed(reader, server.root, window, activation)
            if changing:
                with library_scope(), derivation.scope(server.root), preview_store(server.root, server.runtime) as writer:
                    stage(writer)
                semantic_drain.signal(server.root)
                return
            if window is not None and window.vector_through is not None and "reminders" in window.owes():
                self._due_turn(server, window, due_state_queue)
            self.active = window is not None and window.state in ("open", "rebuilding")
            self.next_at = now + 1
        except (OpError, connection.CollectionStoreError, sqlite3.OperationalError) as error:
            # A request or a lease handoff can take the checkout first.
            self.next_at = now + 1
            self._say(server, error)
        except Exception as error:  # noqa: BLE001 - canonical saves must continue while a failed rebuild remains pending
            self.next_at = now + 5
            self._say(server, error)

    def _say(self, server: StoreServer, error: Exception) -> None:
        """Log each kind of failure once, and keep the last one in the record for the status."""
        from .collection_store.preview import preview_store
        from .governance.principal import library_scope

        code = getattr(error, "code", None) or type(error).__name__
        if code not in self.logged:
            self.logged.add(code)
            log.warning("the rebuild after a withdrawal will retry (%s)", code, exc_info=error)
        try:
            with library_scope(), derivation.scope(server.root), preview_store(server.root, server.runtime) as writer, \
                    _short_transaction(writer) as tx:
                window = interval(tx)
                if window is not None and window.state == "rebuilding" and window.error != code:
                    window.error = code
                    _keep(tx, window)
        except (OpError, connection.CollectionStoreError, sqlite3.Error):
            log.debug("the failure of the rebuild was not recorded", exc_info=True)

    def _due_turn(self, server, window, queue) -> None:
        from .collection_store.preview import preview_store
        from .governance.principal import library_scope

        projection = queue._held(server.root)
        if projection is None:
            raise OpError("REMINDERS_NOT_SERVED", "this service keeps no reminders for the vault")
        identity = (window.opened_at, projection)
        if self.due != identity:
            projection._mark_lost(inline=False)
            self.due = identity
            return
        with projection.lock:
            if projection.lost or projection.rebuilding or projection.saved_payload is not projection.published:
                return
        with library_scope(), derivation.scope(server.root), preview_store(server.root, server.runtime) as writer:
            with _short_transaction(writer) as tx:
                now = interval(tx)
                if now is not None and now.opened_at == window.opened_at and now.state == "rebuilding":
                    now.reminders_done, now.error = True, None
                    _keep(tx, now)
        self.due = None


def status(root: Path | None) -> dict:
    """Expose the rebuild's phase and watermarks to the owner. It names a page or collection only when one was left out."""
    if root is None:
        return {}
    path = connection.store_path(root)
    if not path.is_file():
        return {}
    try:
        with closing(connection.open_reader(path, busy_timeout_ms=_STORE_WAIT_MS, oldest=1)) as reader:
            window = interval(reader)
        return {} if window is None else {"store": window.report()}
    except (connection.CollectionStoreError, sqlite3.Error):
        return {"state": "unavailable"}
