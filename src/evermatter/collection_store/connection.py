"""Connections to the structured-collection store (design §1, §2).

The live store is one SQLite file per vault, ``collections.sqlite`` under the
vault's external state root (placement class ``external-canonical``). It uses
``journal_mode=WAL``, ``synchronous=FULL``, ``foreign_keys=ON`` and a busy
timeout.

- One writer connection per store. Every write is one ``BEGIN IMMEDIATE``
  transaction, and only a caller inside the writer lease may open one: the
  lease stays the cross-process write authority.
- Readers open read-only and never create or migrate a store.
- Readiness refuses rather than degrades. SQLite older than 3.38 (STRICT
  tables and JSON) or a state root where WAL does not take effect makes the
  store unavailable, and collection writes refuse; nothing falls back to
  file-canonical writes.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .. import request_budget, stack_sites
from . import schema

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from .derived_rows import ReleasePosition
    from .ownership import Proof

log = logging.getLogger(__name__)

STORE_FILENAME = "collections.sqlite"
MINIMUM_SQLITE_VERSION = (3, 38, 0)
BUSY_TIMEOUT_MS = 5000
#: What `describe` and the doctor probe tell the owner about writers without the lease (design §15 item 5).
UNSUPPORTED_WRITERS = (
    "Store collections take every write under the vault's writer lease. Running more than one collection "
    "writer on one vault without that lease, such as a Windows and a WSL service on one synced vault, is "
    "unsupported: once one finds the other's replica, its collection writes refuse with "
    "COLLECTION_STORE_DIVERGED until the owner runs adopt-local, while reads and knowledge writes continue."
)


# Only shipped caller names belong in the log. This module carries the call rather than opening it, and the
# runtime's borrowed-writer proxy (`_Borrowed.__enter__`) stands between every borrowed transaction and its caller.
_TRANSACTION_PLUMBING = frozenset({__name__, f"{__package__}.runtime"})


def _transaction_owner() -> str | None:
    """The package call site that opened the transaction, when it can be inspected."""
    try:
        site = stack_sites.caller_site(sys._getframe(), skip_modules=_TRANSACTION_PLUMBING, module_prefix="evermatter.")
    except Exception:  # noqa: BLE001 - a runtime may refuse frame inspection
        return None
    return None if site == "unknown" else site.removeprefix("evermatter.")


class _StoreConnection(sqlite3.Connection):
    """A store connection. A plain ``sqlite3.Connection`` takes no attributes, and a plain reader of the
    vault store keeps the slot of its governed views on one (``vault_store.governed_views``)."""


#: Connection class used for every store connection (a test seam for engines
#: whose journal mode does not take effect).
_CONNECTION_FACTORY: type[sqlite3.Connection] = _StoreConnection

# Process-local connection ownership; the existing vault lease remains the
# cross-process authority. Reserve before opening, release on failure or close.
_WRITERS_GUARD = threading.Lock()
_WRITER_PATHS: set[Path] = set()
_LIBRARIES_LOCK = threading.Lock()


def load_store_libraries() -> None:
    """Import SQLAlchemy and Alembic, one thread at a time, before store work.

    The CLI imports this module without them. Two threads importing their submodules
    for the first time at once can see a partially initialised module. Threads start
    store work only through ``runtime.route``, ``open_writer`` or ``open_reader``,
    which call this first, or after ``server.run`` has called it on the main thread.
    Module-level imports in ``tables``, ``typed_storage`` and ``query_indexes`` are
    safe only under that rule.
    """
    with _LIBRARIES_LOCK:
        import alembic.command  # noqa: F401
        import alembic.script  # noqa: F401
        import sqlalchemy  # noqa: F401


class CollectionStoreUnavailable(RuntimeError):
    """The engine or the state root cannot host the store; nothing was written."""

    code = "COLLECTION_STORE_UNAVAILABLE"

    def __init__(self, reason: str, remediation: str) -> None:
        super().__init__(f"{self.code}: {reason}")
        self.reason = reason
        self.remediation = remediation


class CollectionStoreError(RuntimeError):
    """A store refusal with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.reason = message


STORE_BUSY = "COLLECTION_STORE_BUSY"


def busy(message: str, *, admission: str | None = None, lead: str | None = None):
    """The one shape of every COLLECTION_STORE_BUSY a caller sees: retryable, nothing committed.

    ``admission`` names why the store refused admission, for the terminal read's fallback. It stays
    on the error (``store_admission``) and off the details, so the caller's shape never changes.
    ``lead`` is a cause that the agent can repeat; its reply leads with it (``agent_refusal``).
    """
    from ..cli_ops import OpError

    error = OpError(STORE_BUSY, message, "Retry shortly.",
                    details={"status": "retryable", "committed": False, **({"lead": lead} if lead else {})})
    error.store_admission = admission
    return error


BASIS_MOVED = "COLLECTION_STORE_BASIS_MOVED"


#: What a drain of the reads beside the writer makes way for, as a read that it holds past its deadline hears it:
#: a writer takeover's settlement (design D15), a collection create, or a collection import's hold or finish.
TAKEOVER_SETTLEMENT = "settling a writer takeover"
CREATE_DRAIN = "making way for a collection create"
IMPORT_DRAIN = "making way for a collection import"


def settling_busy(cause: str = TAKEOVER_SETTLEMENT):
    """The refusal of a read that waited until its own deadline for a drain of the reads beside the
    writer, or at the reader gate that an adoption closed (design D15). ``cause`` names what the
    drain made way for, so the read is told the real cause. Retryable, nothing committed."""
    return busy(f"the store was {cause} until this read's deadline; send the same read again")


#: What the caller of a refused store read does next, by code. The query route's refusals
#: (`query_engine.route._REPAIRS`) read their remedies for these codes here.
READ_REMEDIES = {
    "QUERY_RELEASE_CHANGED": "The collection, the rules or the writer changed while this read ran; "
                             "send the same read again.",
    "QUERY_BUSY": "Send the same read again shortly.",
}


def release_changed(message: str):
    """The refusal of a read whose collection kept changing, or whose release changed twice: retryable, nothing committed."""
    from ..cli_ops import OpError

    return OpError("QUERY_RELEASE_CHANGED", message, READ_REMEDIES["QUERY_RELEASE_CHANGED"],
                   details={"status": "retryable", "committed": False})


def readers_busy(message: str):
    """The refusal of a read that could not start in time, because no snapshot reader was free
    or a save sent over the caller's connection still ran: retryable, nothing committed."""
    from ..cli_ops import OpError

    return OpError("QUERY_BUSY", message, READ_REMEDIES["QUERY_BUSY"],
                   details={"status": "retryable", "committed": False})


def copying_busy():
    """The refusal of a read whose deadline ended at the reader gate that the store thread closed
    for its truncating WAL copy (design D7): retryable, nothing committed."""
    return readers_busy("Records was saving a copy of its recent changes; send the same read again in a moment")


def governance_store_busy():
    """The refusal of a read that the lock of another write on the governance store kept out: retryable, nothing
    committed."""
    return readers_busy("the governance store, which decides what this read may show, was busy with a save; "
                        "send the same read again in a moment")


def read_allowance_spent(message: str):
    """The refusal of a read whose policy or Access check outran its read allowance: retryable, nothing committed."""
    from ..cli_ops import OpError

    return OpError("QUERY_TIMEOUT", message, "Retry shortly, or narrow the read.",
                   details={"status": "retryable", "committed": False})


def stopped_read(stopped: request_budget.ReadBudgetExhausted):
    """The refusal of a read that `stopped` ended, for the boundary of a call that no caller's allowance bounds.

    `ReadBudgetExhausted` is no `Exception`, so that no fallback scan starts in its place. Past the last boundary it
    would end the connection that every caller shares."""
    from ..governance import store as governance_store

    if isinstance(stopped, governance_store.LineageUnsettled):
        refusal = readers_busy("Evermatter is still checking which pages it may show; send the same read again in a moment")
        refusal.details["diagnostics"] = {"sensitivity_lineage": stopped.reason}
        return refusal
    if isinstance(stopped, governance_store.GovernanceStoreBusy):
        return governance_store_busy()
    return read_allowance_spent("this read ran out of time")


def stopped_save(stopped: request_budget.ReadBudgetExhausted):
    """The refusal of a save that `stopped` ended before it committed: retryable, nothing committed."""
    from ..governance import store as governance_store

    if isinstance(stopped, governance_store.LineageUnsettled):
        lead = "Evermatter is still checking which pages it may use for this save"
    elif isinstance(stopped, governance_store.GovernanceStoreBusy):
        lead = "Evermatter was busy with another save"
    else:
        lead = "A check that this save needs ran out of time"
    refusal = busy("a check before the commit was stopped; send the same save again", lead=lead)
    if isinstance(stopped, governance_store.LineageUnsettled):
        refusal.details["diagnostics"] = {"sensitivity_lineage": stopped.reason}
    return refusal


def basis_moved(message: str):
    """Another write or a native edit moved what this call prepared: retryable, nothing committed.

    A changed request or a replaced store stays COLLECTION_STORE_INPUT_CHANGED, which no retry fixes.
    """
    from ..cli_ops import OpError

    return OpError(BASIS_MOVED, message, details={"status": "retryable", "committed": False})


def refuse_locked_release(error: BaseException) -> None:
    """Give SQLite busy and locked results one retryable release refusal."""
    primary = getattr(error, "sqlite_errorcode", 0) & 0xff
    if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise readers_busy("the collection store release read is busy") from None


def store_path(vault_root: Path) -> Path:
    """The live store for one vault, under its external state root."""
    from .. import state_paths

    return state_paths.vault_state_dir(Path(vault_root)) / STORE_FILENAME


def check_sqlite_version(version_info: tuple[int, ...] | None = None) -> None:
    """Refuse a runtime SQLite older than the store's floor."""
    found = tuple(sqlite3.sqlite_version_info if version_info is None else version_info)
    if found < MINIMUM_SQLITE_VERSION:
        floor = ".".join(str(part) for part in MINIMUM_SQLITE_VERSION[:2])
        raise CollectionStoreUnavailable(
            "sqlite_version",
            f"The collection store needs SQLite {floor} or newer (found "
            f"{'.'.join(str(part) for part in found)}). Install a Python build that "
            "bundles a newer SQLite.",
        )


def wal_reset_fixed(version_info: tuple[int, ...] | None = None) -> bool:
    """Whether this SQLite carries the fix of the WAL-reset bug (https://sqlite.org/wal.html, section 11).

    Without it, two connections that write or checkpoint at the same instant can, rarely, damage the store. The
    library is the process's, and a background child runs this interpreter, so one check answers for both.
    """
    found = tuple(sqlite3.sqlite_version_info if version_info is None else version_info)[:3]
    fixed_backport = {(3, 44): 6, (3, 50): 7}.get(found[:2])
    return found >= (3, 51, 3) or (fixed_backport is not None and found[2] >= fixed_backport)


def check_second_writer_sqlite(version_info: tuple[int, ...] | None = None) -> None:
    """Refuse a second writer process beside a SQLite with the WAL-reset bug. Nothing else needs the fix."""
    if not wal_reset_fixed(version_info):
        found = ".".join(str(part) for part in version_info or sqlite3.sqlite_version_info)
        raise CollectionStoreUnavailable(
            "sqlite_version",
            f"A save core needs SQLite 3.51.3 or newer, or a fixed backport, in this service (found {found}). "
            "Saves go on without it. Install a Python build that bundles a newer SQLite.",
        )


def _connect(
    database: str, *, uri: bool = False, busy_timeout_ms: int = BUSY_TIMEOUT_MS
) -> sqlite3.Connection:
    conn = sqlite3.connect(
        database,
        isolation_level=None,
        factory=_CONNECTION_FACTORY,
        uri=uri,
        timeout=busy_timeout_ms / 1000,
        check_same_thread=False,
    )
    try:
        from .native_operands import FileRole, register_native_operands

        register_native_operands(conn, databases={FileRole.STORE: "main", FileRole.DERIVED: "derived"})
        return conn
    except BaseException:
        conn.close()
        raise


def _apply_writer_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA recursive_triggers=ON")
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
    if mode is None or str(mode[0]).lower() != "wal":
        raise CollectionStoreUnavailable(
            "wal_unavailable",
            "WAL journaling did not take effect on the state root. Keep the Evermatter "
            "state root on a local filesystem (not a network or synced share).",
        )
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")


def _writer_engine(database: str):
    # Store libraries load with the first store, not with every CLI import.
    from sqlalchemy import create_engine, event
    from sqlalchemy.pool import NullPool

    engine = create_engine("sqlite+pysqlite://", creator=lambda: _connect(database), poolclass=NullPool)

    @event.listens_for(engine, "begin")
    def begin(conn):
        # Explicit SQLite transaction control also makes DDL atomic.
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


@contextmanager
def checked_sql(conn, check, *, on_steps=None):
    """Keep the caller's interruption and optionally account for SQL work."""
    if check is None:
        yield
        return
    from sqlalchemy.exc import DBAPIError

    interrupted = None
    interval = 1000

    def progress():
        nonlocal interrupted
        try:
            if on_steps is not None:
                on_steps(interval)
            check()
        except BaseException as error:  # noqa: BLE001 - SQLite otherwise discards the caller's interruption
            interrupted = error
            return 1
        return 0

    conn.set_progress_handler(progress, interval)
    try:
        check()
        yield
    except (sqlite3.DatabaseError, CollectionStoreError, DBAPIError) as error:
        if interrupted is not None:
            raise interrupted from error
        raise
    else:
        # A passive proof must not claim certainty if a fallback caught SQLite's interruption.
        if on_steps is not None and interrupted is not None:
            raise interrupted
    finally:
        conn.set_progress_handler(None, 0)


@contextmanager
def staging_store(path: Path, *, check: Callable[[], None] | None = None) -> Iterator[sqlite3.Connection]:
    """A private, unpublished store at ``path`` with the current schema, for a proof that never publishes.

    It takes no writer lease: only its caller opens it, and the caller removes it.
    """
    check_sqlite_version()
    load_store_libraries()
    engine = _writer_engine(str(path))
    try:
        with engine.connect() as core:
            conn = core.connection.driver_connection
            with checked_sql(conn, check):
                conn.execute("PRAGMA recursive_triggers=ON")
                conn.execute("PRAGMA foreign_keys=ON")
                schema.ensure_schema(core)
                yield conn
    finally:
        engine.dispose()


def _finish_committed(cache) -> None:
    """Bring the release cache past a COMMIT, or empty it: the rows are durable whichever happens."""
    try:
        cache.finish(True)
    except Exception:  # noqa: BLE001 - the caller must hear of its commit, and an empty cache is read again
        log.warning("the release cache was emptied after a commit", exc_info=True)
        cache.history_before = None  # what stood before the commit is not what stands now
        cache.finish(False)


def _supersede(conn: sqlite3.Connection, error: Exception) -> None:
    """Commit once more after a COMMIT that failed while it wrote, so that its rows cannot appear later.

    Its frames can be whole in the log although their sync failed, and the next process to open the
    store would read them as committed. The next commit writes over them, so this one writes the first
    page as it is. When that fails too, nobody can tell which it will be.
    """
    from ..writer_lease import CommitUnconfirmed

    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.execute(f"PRAGMA user_version = {version:d}")
    except sqlite3.Error:
        log.error("a COMMIT and the one that writes over it both failed, so the outcome is not known", exc_info=error)
        raise CommitUnconfirmed() from error


def rollback(conn: Connection) -> None:
    """Clear both transaction states after an unsuccessful mutation."""
    conn.rollback()
    raw = conn.connection.driver_connection
    # A deferred-constraint COMMIT failure deactivates Core before SQLite rolls back.
    if raw.in_transaction:
        raw.rollback()


def _require_lease(lease_check: Callable[[], bool]) -> None:
    if not lease_check():
        raise CollectionStoreError(
            "COLLECTION_STORE_LEASE_REQUIRED",
            "collection store writes run only inside this vault's writer lease",
        )


def _vault_lease_check(path: Path, vault_root: Path | None) -> Callable[[], bool]:
    from ..mutation_lock import VaultMutationCoordinator
    from ..writer_lease import LeaseConfig

    if vault_root is None:
        raise CollectionStoreError(
            "COLLECTION_STORE_LEASE_REQUIRED", "a writer must be bound to its vault"
        )
    if path != store_path(vault_root).resolve():
        raise CollectionStoreError(
            "COLLECTION_STORE_VAULT_MISMATCH", "the store path does not belong to this vault"
        )
    coordinator = VaultMutationCoordinator(LeaseConfig.from_env().state_dir, Path(vault_root))
    return coordinator.current_thread_holds_boundary


class WriterConnection:
    """The one write connection to a store."""

    def __init__(
        self, path: Path, conn: Connection, lease_check: Callable[[], bool]
    ) -> None:
        self.path = path
        self.core = conn
        self.connection = conn.connection.driver_connection
        self._lease_check = lease_check
        self._owner_thread = threading.get_ident()
        self._closed = False
        self._release_cache = None
        self._inspection_identity = self.writer_identity = object()
        # A checkout wraps this handle anew on each access, so a cache keyed by the wrapper loses every sample.
        self.derivation_page_seconds: float | None = None
        # The registry pass's own pace (``rederive``), as its last piece of pages measured it: the seconds that no page
        # of the piece added to, and the seconds of each page beside them. Its pages re-derive whole, not from intents.
        self.registry_pace: tuple[float, float] | None = None
        self._write_scope, self._owns_transaction = None, False
        # Host-local import job facts (``importer``), keyed by job id: this handle's
        # proofs of bound source bytes, the store refusal blocking a running job, and
        # a streamed job's open reader, and the (created_at, job_id) of the job that took the
        # last batch, so the next tick starts after it. A new handle, as after a takeover,
        # starts with none.
        self.import_proofs: dict[str, Any] = {}
        self.import_blocked: dict[str, str] = {}
        # Per blocked job whose login could not be checked: when this host may retry (monotonic) and
        # how many checks in a row failed.
        self.import_retry: dict[str, tuple[float, int]] = {}
        self.import_readers: dict[str, Any] = {}
        # Per running job, what this host saw of its batches (``importer._Activity``). The store thread
        # replaces a job's whole value at each phase, so a status read off that thread sees one value.
        self.import_telemetry: dict[str, Any] = {}
        # Each collection's row-id head map at the generation it was read, or None for a collection
        # too large to keep one (``row_binding``); a write advances the generation, and a new handle starts with none.
        self.row_heads: dict[str, tuple[tuple[int, str], Any]] = {}
        # Each collection's unit-check answers (``unit_declarations.ever_held``) at the generation and audit head
        # they were read at: a revise reuses its validate pass's answers, and any write moves the pair.
        self.ever_held: dict[str, tuple[tuple[int, str], dict[str, bool]]] = {}
        self.import_last_turn: tuple[str, str] | None = None
        # This handle's connection to the derived-rows file (``derived_rows``), opened and
        # reconciled on first use, so a new handle, as after a takeover, reconciles again.
        self.derived: Any = None
        self.view_census: Any = None
        # Read-only connections this tenure lends to any thread; closed first by ``close``.
        self.readers = ReaderPool(path)
        self.ahead = AheadPool(path)
        from .governance import KeptProjections

        # The projection decisions that its readers keep for each other; this handle's release cache drops them.
        self.kept_projections = KeptProjections(path)

    def census(self, root):
        """This writer tenure's disposable view evidence; replacing the handle starts a fresh sweep."""
        self.require_owner_thread()
        if self.view_census is None:
            from .census import Census

            self.view_census = Census(self)
            self.view_census.bind_root(root)
        return self.view_census

    @property
    def release_cache(self):
        self.require_owner_thread()
        if self._release_cache is None:
            from .governance import ReleaseCache

            self._release_cache = ReleaseCache(self.connection, kept=self.kept_projections)
        return self._release_cache

    def require_owner_thread(self) -> None:
        if threading.get_ident() != self._owner_thread:
            raise CollectionStoreError(
                "COLLECTION_STORE_WRITER_THREAD", "only the current owner thread may use the writer connection"
            )

    def require_write_authority(self, *, allow_diverged: bool = False) -> None:
        """Recheck authority before SQL or a publication filesystem effect.

        The publisher may preserve a detected foreign file after recording
        divergence. That trusted filesystem-only caller can opt out of the
        divergence fence, never the opening-thread, open-handle or lease checks.
        Transactions retain the fence, except owner adopt-local's, which clears it.
        """
        self.require_owner_thread()
        if self._closed:
            raise CollectionStoreError(
                "COLLECTION_STORE_WRITER_CLOSED", "the writer connection is closed"
            )
        _require_lease(self._lease_check)
        if not allow_diverged and self.connection.execute(
            "SELECT 1 FROM store_meta WHERE key=?", (schema.META_REPLICA_DIVERGENCE,)
        ).fetchone() is not None:
            raise CollectionStoreError(
                "COLLECTION_STORE_DIVERGED", "the replica requires owner reconciliation"
            )

    @contextmanager
    def transaction(
        self, *, resolve_divergence: bool = False, before_commit: Callable[[], None] | None = None,
        collection_free: bool = False, lineage_only: bool = False, committed: Callable[[], None] | None = None,
    ) -> Iterator[sqlite3.Connection]:
        """One ``BEGIN IMMEDIATE`` transaction: commit on success, else roll back.

        ``committed`` runs directly after the COMMIT, before any other step. An error of the release
        cache after the COMMIT empties that cache and is not raised. An error that raises after
        ``committed`` ran leaves the rows durable, and ``CommitUnconfirmed`` says that nobody can tell.
        After any other error the rows are not there and cannot appear later (``_supersede``). The
        exception is a body that hid an error with which the store had ended the transaction: its later
        statements were saved alone, and another error from that body cannot take them back.

        ``collection_free`` declares that the body writes only the vault store's own tables, never a row
        that a collection's release reads, so the release cache keeps what it holds across the commit
        (``ReleaseCache.begin``).
        A ``lineage_only`` batch can change classes but neither the audit chain nor row metadata. Only
        history, which checks the lineage stamp on each use, can survive that invalidation.
        """
        from sqlalchemy.exc import DBAPIError

        from ..writer_lease import CommitUnconfirmed

        self.require_write_authority(allow_diverged=resolve_divergence)
        owner = _transaction_owner()
        from .. import write_intake
        from . import core_witness

        # The store's commit gate: a queued save's replay records that it reached its commit first.
        write_intake.mark_replay_reached_commit()
        cache = self.release_cache
        cache.check()
        try:
            self.core.begin()
        except DBAPIError as error:
            if (getattr(error.orig, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                # A refusal with a code: a save that it ends keeps its text, and the caller hears that it may retry.
                refusal = busy("another program holds the store")
                refusal.store_held = True  # `save_settle` ends a save core that keeps the store past its bound
                raise refusal from None
            raise error.orig from None  # its wrapper names it as its cause: `from error` would close a circle
        cache.begin(collection_free=collection_free, lineage_only=lineage_only, owner=owner)
        self._owns_transaction = True
        made = None
        try:
            found = core_witness.own_revision(self.path, self.connection)
            yield self.connection
            cache.prepare()
            if before_commit is not None:
                before_commit()
            made = core_witness.announce(self.path, self.connection, found)
            cache.committing()
            if not self.connection.in_transaction:
                # The store ended the transaction with an earlier error, so later statements were saved alone.
                raise CommitUnconfirmed()
            try:
                self.core.commit()
            except DBAPIError as error:
                # A COMMIT that was refused leaves its transaction open. This one had begun to write. A full disk
                # cut the write of the rows short, so no start can find them. Any other failure may have come later.
                if (not self.connection.in_transaction
                        and getattr(error.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL):
                    _supersede(self.connection, error)
                raise
            made = None  # the commit stands whatever fails below, so its revision stays one of this process
            if committed is not None:
                committed()
            _finish_committed(cache)
        except BaseException as error:
            core_witness.retract(self.path, made)
            # A failure after COMMIT (including in finish) has no transaction to roll back.
            if not self.connection.in_transaction:
                cache.history_before = None
            rollback(self.core)
            cache.finish(False)
            if isinstance(error, DBAPIError):
                raise error.orig from None  # its wrapper names it as its cause: `from error` would close a circle
            raise
        finally:
            self._close_write_scope()

    @property
    def write_scope(self):
        """This transaction's native metadata scope, opened on first use and closed when the transaction ends."""
        if not self._owns_transaction:
            raise RuntimeError("a native metadata scope belongs to this handle's open transaction")
        if self._write_scope is None:
            from .native_metadata import WriteScope

            self._write_scope = WriteScope(self.connection)
        return self._write_scope

    def _close_write_scope(self) -> None:
        self._owns_transaction = False
        if self._write_scope is not None:
            self._write_scope.close()
            self._write_scope = None

    def execute(self, statement, parameters=None):
        """Execute Core statements only within this handle's mutation scope."""
        from sqlalchemy.exc import DBAPIError

        self.require_owner_thread()
        if not self.core.in_transaction() or not self.connection.in_transaction:
            raise RuntimeError("Core writes require the writer transaction")
        try:
            return self.core.execute(statement, parameters)
        except DBAPIError as error:
            raise error.orig from None  # its wrapper names it as its cause: `from error` would close a circle

    def checkpoint(self, *, passive: bool = False) -> bool:
        """Copy every WAL commit into the store file and empty the WAL (design §11).

        Closing the writer does this only as the last connection: another open reader,
        even an idle one, keeps the commits in the WAL beside a store file that lacks
        them. It never waits, so a release or shutdown keeps its deadline: a reader's
        open read transaction holds the copy back at once, and it returns False with
        every commit still in the WAL. ``passive`` copies the commits that no reader
        still needs and keeps the WAL file, as SQLite's own autocheckpoint does.
        """
        return self.checkpoint_frames(passive=passive)[0]

    def checkpoint_frames(self, *, passive: bool = False) -> tuple[bool, int]:
        """``checkpoint``, and the frames that it left in the WAL: a reader on an older snapshot holds them."""
        self.require_write_authority()
        conn = self.connection
        conn.execute("PRAGMA busy_timeout=0")
        try:
            blocked, log, copied = conn.execute(
                "PRAGMA wal_checkpoint(PASSIVE)" if passive else "PRAGMA wal_checkpoint(TRUNCATE)"
            ).fetchone()
        finally:
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        return blocked == 0, max(0, log - copied)

    def close(self) -> None:
        if not self._closed:
            self._release_cache = None
            self.kept_projections.close()
            # Before the writer's own connection: an open reader keeps the last commits in the WAL.
            self.readers.close()
            self.ahead.close()
            for reader in self.import_readers.values():
                reader.close()
            self.import_readers.clear()
            self.row_heads.clear()
            self.ever_held.clear()
            if self.derived is not None:
                self.derived.close()
                self.derived = None
            if self.view_census is not None:
                self.view_census.close()
                self.view_census = None
            self.core.close()
            self.core.engine.dispose()
            self._closed = True
            with _WRITERS_GUARD:
                _WRITER_PATHS.remove(self.path)

    def __enter__(self) -> WriterConnection:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class RecordsSnapshotIneligible(Exception):
    """The detached reader cannot prove the release without ordinary store work.

    ``reason`` is a fixed label that the raising site defines (a closed set that describes this
    protocol, never vault data). The read records it as its exit (``note_read_exit``).
    ``beside`` is the raising site's declaration that the ordinary path can run over this same commit on the
    read's own thread, so the read stays on the snapshot route; without it the read queues for the store thread.
    """

    def __init__(self, reason: str = "unlabelled", *, beside: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.beside = beside


class CommitMoved(Exception):
    """A reader opened inside a read saw a later commit than the commit that the read pinned (design D6).

    Raised by ``session_at_pin``. It is a signal between the read body and ``StoreServer._read_beside``, never
    a ``CollectionStoreError``: a query session turns those into ``QUERY_UNAVAILABLE`` on its way out.
    """


def pin_commit(conn: sqlite3.Connection) -> int:
    """The newest transaction row that ``conn``'s open transaction reads: the pin a reader opened later compares.

    Changes to rows and manifests commit a ``txns`` row in the same transaction. Held metadata can
    change independently and has its own release comparison. This first read of a deferred ``BEGIN``
    pins that transaction's snapshot.
    """
    return conn.execute("SELECT COALESCE(MAX(txn_id), 0) FROM txns").fetchone()[0]


def collections_moved(conn: sqlite3.Connection, pinned: int, collection_ids) -> bool:
    """Whether a transaction landed on one of ``collection_ids`` after ``pinned``, as ``conn``'s snapshot reads it.

    ``None`` asks about every collection, for a reader that enumerates the vault's collections. One index probe
    per collection, however many transactions the store holds.
    """
    if collection_ids is None:
        return conn.execute("SELECT EXISTS (SELECT 1 FROM txns WHERE txn_id > ?)", (pinned,)).fetchone()[0] == 1
    ids = sorted(set(collection_ids))
    return bool(ids) and conn.execute(
        "SELECT EXISTS (SELECT 1 FROM txns WHERE collection_id IN (SELECT value FROM json_each(?)) AND txn_id > ?)",
        (json.dumps(ids), pinned),
    ).fetchone()[0] == 1


@dataclass(slots=True)
class _ReleaseContributors:
    collections: set[str] = field(default_factory=set)
    derived_positions: dict[str, ReleasePosition] = field(default_factory=dict)
    title_proofs: list[Proof] = field(default_factory=list)
    held_collections: set[str] = field(default_factory=set)
    held_ids: dict[str, str] = field(default_factory=dict)
    inventory_views: list[tuple[tuple[str, ...], frozenset[str]]] = field(default_factory=list)
    whole_vault: bool = False
    # One check per file collection that the release read: True while its files are unchanged.
    file_proofs: list[Callable[[], bool]] = field(default_factory=list)

    def include(self, other: _ReleaseContributors) -> None:
        self.collections.update(other.collections)
        self.derived_positions.update(other.derived_positions)
        self.title_proofs.extend(other.title_proofs)
        self.held_collections.update(other.held_collections)
        self.held_ids.update(other.held_ids)
        self.inventory_views.extend(other.inventory_views)
        self.whole_vault |= other.whole_vault
        self.file_proofs.extend(other.file_proofs)

    def collections_moved(self, conn: sqlite3.Connection, pinned: int) -> bool:
        return collections_moved(conn, pinned, None if self.whole_vault else self.collections)

    def titles_current(self, conn: sqlite3.Connection) -> bool:
        return all(proof.titles_at(conn, check=request_budget.checkpoint) is not None for proof in self.title_proofs)

    def derived_current(self, fresh: sqlite3.Connection, path: Path) -> bool:
        if not self.derived_positions:
            return True
        from . import derived_rows

        return derived_rows.positions_current(fresh, path, self.derived_positions)

    def holds_current(self, original: sqlite3.Connection, fresh: sqlite3.Connection) -> bool:
        if not self.held_collections and not self.held_ids:
            return True
        from .governance import held_release_current

        return held_release_current(
            original, fresh, self.held_collections,
            (held_id for held_id, cid in self.held_ids.items() if cid not in self.held_collections),
        )

    def views_current(self, fresh: sqlite3.Connection) -> bool:
        if not self.inventory_views:
            return True
        from .views import owned_view_paths

        return all(owned_view_paths(fresh, candidates) == owned for candidates, owned in self.inventory_views)


_RELEASE_READERS: ContextVar[dict[sqlite3.Connection, _ReleaseContributors] | None] = ContextVar(
    "collection_store_release_readers", default=None,
)


@contextmanager
def preparing_link_index():
    """Preparing a resolver visits unrelated views. Only its selected targets contribute."""
    token = _RELEASE_READERS.set(None)
    try:
        yield
    finally:
        _RELEASE_READERS.reset(token)


def _release_witness(conn) -> _ReleaseContributors | None:
    """Find this request's witness through a live checkout or the connection it wraps."""
    readers = _RELEASE_READERS.get()
    if readers is None:
        return None
    if not isinstance(conn, sqlite3.Connection):
        from .runtime import _Borrowed

        if isinstance(conn, _Borrowed):
            conn._scope.check()
            conn = conn._value
    return readers.get(conn)


def tracks_release(conn: sqlite3.Connection) -> bool:
    return _release_witness(conn) is not None


def track_release_collection(conn: sqlite3.Connection, cid: str) -> None:
    if (witness := _release_witness(conn)) is not None:
        witness.collections.add(cid)


def track_release_titles(conn: sqlite3.Connection, proof: Proof) -> None:
    if (witness := _release_witness(conn)) is not None:
        witness.title_proofs.append(proof)


def track_release_held(conn: sqlite3.Connection, cid: str, held_id: str | None = None) -> None:
    """Track a hold by key, or the held membership of a collection whose release enumerates it."""
    if (witness := _release_witness(conn)) is not None:
        witness.collections.add(cid)
        if held_id is None:
            witness.held_collections.add(cid)
        elif cid not in witness.held_collections:
            witness.held_ids[held_id] = cid


def track_release_files(proof: Callable[[], bool]) -> None:
    """Track a file collection that this read's release reads; ``proof`` says it is unchanged.

    File collections live outside the store on every route, so the proof needs no reader.
    """
    for witness in (_RELEASE_READERS.get() or {}).values():
        witness.file_proofs.append(proof)


def track_inventory_views(conn: sqlite3.Connection, candidates: tuple[str, ...], owned: frozenset[str]) -> None:
    """Track the ownership decisions for the paths a detached inventory considered."""
    if (witness := _release_witness(conn)) is not None:
        witness.inventory_views.append((candidates, owned))


@contextmanager
def session_at_pin(handle, root: Path, *, limits=None, deadline=None, snapshot=None, collections=(),
                   whole_vault=False, worker_scope=None):
    """A query session for a body that already reads the commit ``handle`` pinned, or ``CommitMoved``.

    A body on a snapshot writer opens its own query session beside the outer reader. A session that joins the
    outer ``QuerySnapshot`` (``snapshot``) reads its commit by construction. Any other opens a second reader, whose
    first read could land after a later commit. The session is then refused only when a commit after the pin
    landed on a collection it reads (``collections``, known at the open, and every collection the session admits
    by the time the body ends) or, for ``whole_vault``, on any collection. A commit elsewhere in the vault reads
    the same rows at either snapshot and refuses nothing. A handle with no pin (the writer's own handle on the
    store thread, where nothing else commits) is not compared.
    """
    from ..query_engine import runtime

    pinned = getattr(handle, "pinned_commit", None)
    compared = snapshot is None and pinned is not None
    with runtime.read_session(root, handle.path, limits=limits, deadline=deadline, snapshot=snapshot,
                              worker_scope=worker_scope) as session:
        named = set() if whole_vault else set(collections)
        if compared and collections_moved(session.connection, pinned, None if whole_vault else named):
            raise CommitMoved
        readers = _RELEASE_READERS.get()
        outer = None if readers is None else readers.get(handle.connection)
        if outer is None and not compared:
            yield session
            return
        witness = None if outer is None else readers.get(session.connection)
        added = witness is None
        if witness is None:
            witness = _ReleaseContributors()
            if outer is not None:
                readers[session.connection] = witness
        try:
            refusal = None
            try:
                yield session
            except runtime.QueryError as error:
                # Discovery refusals include catalogue suggestions. Their read set must reach the release check.
                if worker_scope is None:
                    raise
                refusal = error
            if worker_scope is not None:
                witness.derived_positions.update(session.derived_positions())
            witness.whole_vault |= whole_vault
            witness.collections.update(named)
            witness.collections.update(session.read_collections())
            if compared and (witness.collections_moved(session.connection, pinned)
                             or not witness.titles_current(handle.connection)
                             or not witness.holds_current(handle.connection, session.connection)
                             or not witness.views_current(handle.connection)):
                raise CommitMoved
            if outer is not None and witness is not outer:
                outer.include(witness)
            if refusal is not None:
                raise refusal
        finally:
            if outer is not None and added:
                del readers[session.connection]


def note_read_exit(reason: str) -> None:
    """Record, in the current call's spans, that a store read left the snapshot route for ``reason``."""
    from .. import call_spans

    call_spans.record_span(f"store.read_exit.{reason}", 0.0)


def note_read_again(reason: str) -> None:
    """Record, in the current call's spans, that a store read started again from a fresh pin for ``reason``."""
    from .. import call_spans

    call_spans.record_span(f"store.read_again.{reason}", 0.0)


def note_read_inside(reason: str) -> None:
    """Record, in the current call's spans, that a store read took the ordinary path on its own snapshot for ``reason``."""
    from .. import call_spans

    call_spans.record_span(f"store.read_inside.{reason}", 0.0)


def records_snapshot_exit(reader: sqlite3.Connection, cid: str) -> RecordsSnapshotIneligible | None:
    """The first prerequisite of a budgeted summary proof that ``cid`` misses, else None.

    A collection whose rows the store holds but that is no summary, such as one migrated from
    Markdown items or a log, is a whole-collection adapter read: its ``beside`` exit reads it by
    the ordinary release path on the read's own snapshot (design D5). Derived and typed-v1
    collections leave the route; they move with their shapes (S3). Reads no collection row.
    """
    from .typed_storage import TYPED_V1

    found = reader.execute(
        "SELECT view_mode, derived, encoding FROM collections WHERE collection_id=?", (cid,),
    ).fetchone()
    # Held candidates no longer decide the route: the release's census reads this collection's held rows through
    # their index, within the read's row-visit allowance (`governance._queued_held_subjects`).
    if found is None or found[1] or found[2] == TYPED_V1:
        return RecordsSnapshotIneligible("collection_not_served")
    if found[0] != "summary":
        return RecordsSnapshotIneligible("whole_collection_read", beside=True)
    return None


def records_snapshot_eligible(reader: sqlite3.Connection, cid: str) -> bool:
    """Whether a budgeted summary proof can serve ``cid`` beside the store thread."""
    return records_snapshot_exit(reader, cid) is None


class SnapshotHandle:
    """A read-only stand-in for the writer handle: one pooled reader, on the thread that opened it.

    A ``CollectionWriter`` over it reads the store's last commit under the same governance
    checks as over the writer, without the store thread (``runtime.StoreServer.read_beside``).
    It shows the live writer handle's host-local import facts read-only, and refuses every write.
    ``derived`` False, for a request on a collection the store keeps in full, skips the derived file.
    """

    def __init__(self, path: Path, conn: sqlite3.Connection, live: WriterConnection, *,
                 derived: bool = True, query_snapshot=None, release_query_reader=None,
                 own_reader: bool = False) -> None:
        from types import MappingProxyType

        from . import derived_rows

        self.path = path
        self.connection = conn
        self.query_snapshot = query_snapshot
        # A snapshot with its own lend binds without a writer checkout (design D2).
        # The writer's pool can lend the same reader to another request once this lend ends.
        self.own_reader = own_reader
        # The commit this reader's transaction reads, when the read opens other readers beside it
        # (`StoreServer._read_beside` pins it with `pin_commit`, `session_at_pin` compares it).
        self.pinned_commit = None
        self._release_contributors = None
        self.query_deadline = None
        self.release_query_reader = release_query_reader
        self.verify_release_writer = None
        self.pin_release = None
        self.admit_release = None
        # Whether this snapshot is the one fresh read that a first change of the release allowed.
        self.refreshing = False
        self._owner_thread = threading.get_ident()
        self._closed = False
        self._release_cache = None
        # Read before this reader's snapshot begins (`governance.KeptProjections.clock`).
        self._kept, self._kept_clock = live.kept_projections, live.kept_projections.clock(conn)
        self._inspection_identity = object()
        # The live handle this snapshot reads beside: coverage evidence names it, so that a later pass on the store
        # thread, which holds the live handle and not this snapshot, still recognises the evidence as its own.
        self.writer_identity = live._inspection_identity
        self.import_proofs = MappingProxyType(live.import_proofs)
        self.import_blocked = MappingProxyType(live.import_blocked)
        self.import_telemetry = MappingProxyType(live.import_telemetry)
        # The writer's row-id head maps as this reader opens (``row_binding``). A map at this
        # snapshot's generation is reused; one built here stays this reader's, so the store
        # thread's own maps are never written off that thread.
        self.row_heads = dict(live.row_heads)
        # Answers read here stay this reader's, like its head maps.
        self.ever_held = {}
        # Read before this reader's first store read, so a record either names a member the store
        # snapshot has not checkpointed past or is dropped (``derived_rows.member_progress``).
        # None, unread or unreadable, is a status's unknown, never an absent member.
        records = derived_rows.progress_records(path) if derived else None
        self.derived_progress = None if records is None else MappingProxyType(records)

    @property
    def release_cache(self):
        self.require_owner_thread()
        if self._release_cache is None:
            from .governance import KeptView, ReleaseCache

            shared = None if self._kept_clock is None else KeptView(self._kept, self.connection, self._kept_clock)
            self._release_cache = ReleaseCache(self.connection, shared=shared)
        return self._release_cache

    def require_owner_thread(self) -> None:
        if threading.get_ident() != self._owner_thread:
            raise CollectionStoreError(
                "COLLECTION_STORE_WRITER_THREAD", "only the thread that opened a snapshot may read through it"
            )

    @contextmanager
    def tracks_release(self):
        """Record the canonical contributors to the answer this snapshot reads."""
        self.require_owner_thread()
        if self.pinned_commit is None:
            raise RuntimeError("release tracking requires a pinned commit")
        self._release_contributors = _ReleaseContributors()
        token = _RELEASE_READERS.set({self.connection: self._release_contributors})
        try:
            yield
        finally:
            _RELEASE_READERS.reset(token)

    def release_contributors_current(self, fresh_connection: sqlite3.Connection) -> bool:
        """Compare selected contributors in the original and the fresh release snapshots."""
        self.require_owner_thread()
        witness = self._release_contributors
        pinned = self.pinned_commit
        if (witness is None or pinned is None or fresh_connection is self.connection
                or not self.connection.in_transaction or not fresh_connection.in_transaction):
            raise RuntimeError("release comparison requires two pinned snapshots")
        return (not witness.collections_moved(fresh_connection, pinned)
                and witness.titles_current(fresh_connection)
                and witness.derived_current(fresh_connection, self.path)
                and witness.holds_current(self.connection, fresh_connection)
                and witness.views_current(fresh_connection)
                and all(proof() for proof in witness.file_proofs))

    def refresh_for_release(self) -> None:
        """End selection before the release filter checks contributors afresh."""
        self.require_owner_thread()
        if self.query_deadline is None:
            from .ownership import unavailable

            raise unavailable()
        self.connection.rollback()
        self._release_cache = None
        self.query_deadline.limit_release_sql(self.connection)

    def release_checkpoint(self):
        return self.query_deadline.release_checkpoint() if self.query_deadline is not None else None

    def expired_query_refusal(self):
        """A fixed timeout carries only the query budget, with no rows or vault data."""
        if self.query_deadline is None or (error := self.query_deadline.expired()) is None:
            return None
        from ..cli_ops import OpError
        from ..query_engine.runtime import records_refusal

        refusal = records_refusal(error, self.query_deadline)
        return OpError(refusal.code, refusal.reason, details=refusal.details)

    def require_write_authority(self, *, allow_diverged: bool = False) -> None:
        raise CollectionStoreError("COLLECTION_STORE_SNAPSHOT_READ_ONLY", "a store snapshot cannot write")

    # The writer's two write entry points (``WriterConnection``), so a write refuses as designed.
    def transaction(self, *, resolve_divergence: bool = False, collection_free: bool = False) -> None:
        self.require_write_authority()

    def execute(self, statement, parameters=None) -> None:
        self.require_write_authority()


def open_writer(
    path: Path, *, vault_root: Path | None = None,
    lease_check: Callable[[], bool] | None = None,
    schema_guard: Callable[[int], None] | None = None,
) -> WriterConnection:
    """Open the vault's single writer, under its mutation boundary.

    ``vault_root`` binds the default authority and store placement to the same
    vault. Opening (including schema repair/migration) and each transaction
    require that boundary. The opening thread owns this connection except during
    the runtime's exclusive coalesced-publication loan (design A3).
    ``lease_check`` is a trusted adapter/test seam: its caller must supply the
    exact store's scoped authority, never the process-wide scheduler predicate.
    ``schema_guard(version)`` runs under that authority around the migration of a
    store that an earlier release wrote. A vault's writer passes it to make the
    vault state manifest record what a store at ``version`` requires of a release:
    the current schema before migrating, so a crash between the two never leaves a
    migrated store without that record, and the earlier schema again after a
    migration that rolled back, so the release that wrote the store may open it.
    """
    check_sqlite_version()
    load_store_libraries()
    from sqlalchemy.exc import DBAPIError

    target = Path(path).resolve()
    check = lease_check if lease_check is not None else _vault_lease_check(target, vault_root)
    _require_lease(check)
    with _WRITERS_GUARD:
        if target in _WRITER_PATHS:
            raise CollectionStoreError(
                "COLLECTION_STORE_WRITER_OPEN", "this store already has an open writer connection"
            )
        _WRITER_PATHS.add(target)
    conn = None
    engine = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        engine = _writer_engine(str(target))
        conn = engine.connect()
        _apply_writer_pragmas(conn.connection.driver_connection)
        _require_lease(check)
        try:
            raw = conn.connection.driver_connection
            found = schema.schema_version(raw, ceiling=schema.SCHEMA_VERSION)
            guarded = schema_guard is not None and found < schema.SCHEMA_VERSION
            if guarded:
                schema_guard(schema.SCHEMA_VERSION)
                _require_lease(check)
            try:
                schema.ensure_schema(conn)
            except BaseException:
                # A guard that cannot lower the record keeps it: refusing an earlier release is the safe side.
                with suppress(Exception):
                    if guarded and schema.schema_version(raw) == found:
                        schema_guard(found)
                raise
        except schema.SchemaVersionError as error:
            raise CollectionStoreError("COLLECTION_STORE_SCHEMA_NEWER", str(error)) from error
        except schema.SchemaMetadataError as error:
            raise CollectionStoreError("COLLECTION_STORE_SCHEMA_INVALID", str(error)) from error
        return WriterConnection(target, conn, check)
    except BaseException as error:
        if conn is not None:
            conn.close()
        if engine is not None:
            engine.dispose()
        with _WRITERS_GUARD:
            _WRITER_PATHS.remove(target)
        if isinstance(error, DBAPIError):
            raise error.orig from None  # its wrapper names it as its cause: `from error` would close a circle
        raise


def open_reader(
    path: Path, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS, oldest: int | None = None, governed: bool = True,
) -> sqlite3.Connection:
    """Open an existing store read-only at schema ``oldest`` or later, by default the current schema version."""
    conn, found = _open_read_only(path, busy_timeout_ms, governed=governed)
    if found < (schema.SCHEMA_VERSION if oldest is None else oldest):
        conn.close()
        raise CollectionStoreError(
            "COLLECTION_STORE_SCHEMA_PENDING",
            "the collection store has not been migrated by its writer yet",
        )
    return conn


@contextmanager
def reader_snapshot(path: Path, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS):
    """Keep related canonical reads in one read-only transaction, then close it."""
    conn = open_reader(path, busy_timeout_ms=busy_timeout_ms)
    try:
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.close()


# What every schema version keeps unchanged: the store's metadata and the columns of its commit chain,
# with its key, so a pending create's commit sequence reads by its transaction id.
_HEAD_COLUMNS = {
    "store_meta": frozenset({"key", "value"}),
    "txns": frozenset({"txn_id", "commit_seq", "event_hash", "store_head_hash"}),  # nosemgrep: ep-word-set -- chain columns
}
_HEAD_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_FUNCTION})


def _head_only(action: int, table: str | None, column: str | None, *_: object) -> int:
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if column in _HEAD_COLUMNS.get(table, ()) else sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK if action in _HEAD_ACTIONS else sqlite3.SQLITE_DENY


def open_head_reader(path: Path, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """Open a store at its current or an earlier schema, able to read only its head.

    A store that an earlier release wrote keeps ``store_meta`` and the ``txns`` chain in
    every schema, so its identity, head, chain and pending intent read the same before its
    writer migrates it. SQLite refuses any other table or column, so no row reader can see
    a store that its writer has not migrated yet. A newer schema refuses as in ``open_reader``.
    """
    return _open_head(path, busy_timeout_ms)[0]


def _open_head(path: Path, busy_timeout_ms: int) -> tuple[sqlite3.Connection, int]:
    conn, found = _open_read_only(path, busy_timeout_ms)
    conn.set_authorizer(_head_only)
    return conn, found


# These closed SQL columns let a file writer verify routing without reading canonical item payloads.
_OWNERSHIP_COLUMNS = {
    **_HEAD_COLUMNS,
    "collections": frozenset({"collection_id", "manifest_path", "manifest_version", "source_path", "layout"}),
    "collection_manifests": frozenset({"collection_id", "manifest_version", "manifest_text"}),
}


def _ownership_only(action: int, table: str | None, column: str | None, *_: object) -> int:
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if column in _OWNERSHIP_COLUMNS.get(table, ()) else sqlite3.SQLITE_DENY
    return _head_only(action, table, column)


def open_ownership_reader(path: Path, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """Read head and canonical ownership metadata at the supported schema ceiling, without migration."""
    conn, _ = _open_read_only(path, busy_timeout_ms)
    conn.set_authorizer(_ownership_only)
    return conn


def schema_pending(path: Path) -> bool:
    """Whether the store an earlier release wrote still awaits its writer's migration."""
    conn, found = _open_read_only(path, BUSY_TIMEOUT_MS)
    conn.close()
    return found < schema.SCHEMA_VERSION


def recorded_meta(path: Path, key: str) -> str | None:
    """One ``store_meta`` value that a store records, or None if it is absent or unreadable.

    It reads one row with the standard library, so a launcher can ask without the store libraries.
    It neither validates nor migrates the store.
    """
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True,
                                     timeout=BUSY_TIMEOUT_MS / 1000)) as conn:
            row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]
    except (sqlite3.Error, OSError):
        return None


#: The reserved-path family of the migration's retained staging directories (``migration`` owns them).
MIGRATION_STAGING = "collection-migration"


def migration_staging_directories(vault_root: Path) -> list[Path]:
    """The migration staging directories retained beside this vault's live store, by name.

    The launcher reads them here, without the store libraries, to learn whether a handoff
    has a pre-import to finish; ``migration`` reads the same list for its own steps.
    """
    from .. import reserved_paths, state_paths

    state = state_paths.vault_state_dir(Path(vault_root))
    if not state.is_dir():
        return []
    return sorted(path for path in state.iterdir()
                  if reserved_paths.classify_logical(path.name).descriptor_id == MIGRATION_STAGING
                  and path.is_dir() and not path.is_symlink())


def recorded_schema(path: Path) -> int | None:
    """The schema that a store records, also one newer than this release opens, or None if unreadable."""
    value = recorded_meta(path, schema.META_SCHEMA_VERSION)
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


#: Set by ``vault_store.readonly.clone_reads`` in a process that reads a clone that nothing writes, such as the
#: backup Job's read-only volume. The one place that decides ``immutable=1``: outside a clone, a store with no
#: ``-shm`` may still gain a writer between that check and the read, so every other read-only open is ``mode=ro``.
_CLONE_READS = False


def no_live_wal(path: Path) -> bool:
    """Whether the store at ``path`` has no WAL to read and no ``-shm`` that a live connection keeps."""
    try:
        wal = os.stat(f"{path}-wal").st_size
    except FileNotFoundError:
        wal = 0
    return wal == 0 and not os.path.lexists(f"{path}-shm")


def _open_read_only(
    path: Path, busy_timeout_ms: int, *, checkpoint=None, governed: bool = False, settled_busy_ms: int | None = None,
) -> tuple[sqlite3.Connection, int]:
    """An existing store opened read-only at any schema up to the current one, with that schema.

    A ``governed`` reader, one that serves store-mode page reads, gets the governed page views
    (``vault_store.governed_views``). They are created before ``query_only`` refuses DDL. Its authorizer
    (``vault_store.store_guard``) comes last, after the opening reads, and refuses a PRAGMA that writes: a reader
    that keeps another busy timeout once open names it as ``settled_busy_ms``. Under ``_CLONE_READS`` a store with
    no WAL to read opens ``immutable=1``, so a read-only volume needs no ``-shm`` (``vault_store.readonly``).
    """
    if type(busy_timeout_ms) is not int or busy_timeout_ms < 0:
        raise ValueError("busy_timeout_ms must be a non-negative integer")
    check_sqlite_version()
    load_store_libraries()
    target = Path(path)
    if not target.is_file():
        raise CollectionStoreError("COLLECTION_STORE_ABSENT", "the collection store does not exist")
    immutable = _CLONE_READS and no_live_wal(target)
    conn = _connect(
        f"{target.resolve().as_uri()}?{'immutable=1' if immutable else 'mode=ro'}", uri=True,
        busy_timeout_ms=busy_timeout_ms,
    )
    try:
        conn.execute("PRAGMA recursive_triggers=ON")
        conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
        if governed:
            from ..vault_store import governed_views

            governed_views.install(conn)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            # Not charged to the step allowance: the open's cost grows with the number of collections, and the
            # cap is for the proof's own queries. The time budget still interrupts it.
            with checked_sql(conn, checkpoint):
                found = schema.schema_version(conn, ceiling=schema.SCHEMA_VERSION)
        except schema.SchemaMetadataError as error:
            raise CollectionStoreError("COLLECTION_STORE_SCHEMA_INVALID", str(error)) from error
        except schema.SchemaVersionError as error:
            raise CollectionStoreError("COLLECTION_STORE_SCHEMA_NEWER", str(error)) from error
        if settled_busy_ms is not None:
            conn.execute(f"PRAGMA busy_timeout={settled_busy_ms}")
        if governed:
            from ..vault_store import store_guard

            store_guard.install(conn)
    except BaseException:
        conn.close()
        raise
    return conn, found


@contextmanager
def _budgeted_reader(path, *, head: bool, oldest: int, checkpoint):
    """An exclusive lend for a check or for the body of a store read.

    A gated read can reuse an idle reader from the writer's pool for the same store.
    Each lend starts without a snapshot or a caller's view bound to the reader.
    """
    checkpoint()
    kept = _READ_READERS.get()
    # Keep a check that fails at the first lock from discarding a reader shared across requests.
    if (kept is not None and kept.pool is not None and checkpoint.waits_for_store_locks
            and str(path) == str(kept.pool.path)):
        kept = kept.pool._budgeted
    reused = None if kept is None else kept.take(path, head)
    identity = None
    if reused is None:
        # A first reader can meet a brief lock as it opens: another connection rebuilding the WAL index, or
        # the last one checkpointing as it closes. A Records read waits it out within its allowance.
        allowance = max(0.0, min(BUSY_TIMEOUT_MS / 1000, checkpoint.remaining()))
        wait_ms = int(allowance * 1000) if checkpoint.waits_for_store_locks else 0
        before = None if kept is None else _identity_or_none(path)
        # The settled busy timeout is 0 either way, so a reader lent again never waits longer than a fresh one.
        conn, version = _open_read_only(
            path, wait_ms, checkpoint=checkpoint, governed=not head, settled_busy_ms=0 if wait_ms else None,
        )
        if before is not None and _identity_or_none(path) == before:
            identity = before
    else:
        conn, identity = reused
    healthy = False
    try:
        with checked_sql(conn, checkpoint, on_steps=checkpoint.store_sql_progress):
            if reused is not None:
                # As a pooled lend does: the path still names this reader's file, so only its schema is read again.
                version = _recorded_version(conn)
                if version > schema.SCHEMA_VERSION:
                    raise CollectionStoreError(
                        "COLLECTION_STORE_SCHEMA_NEWER",
                        str(schema.SchemaVersionError(version, schema.SCHEMA_VERSION)))
            if version < oldest:
                raise CollectionStoreError(
                    "COLLECTION_STORE_SCHEMA_PENDING", "the collection store has not been migrated by its writer yet")
            if head:
                conn.set_authorizer(_head_only)
            yield conn
        healthy = identity is not None and _reusable(conn)
    finally:
        if not (healthy and kept.give_back(path, head, conn, identity)):
            _close_quietly(conn)


def _identity_or_none(path) -> tuple[int, int] | None:
    try:
        return _file_identity(path)
    except OSError:
        return None


def _reusable(conn: sqlite3.Connection) -> bool:
    """Whether a later lend may take ``conn``, of this read or of a writer's pool: no snapshot held and no governed
    view still bound."""
    from ..vault_store import governed_views

    # A binding left in place would carry one caller's admitted view into the next lend.
    return governed_views.bound(conn) is None and _quiet(conn)


class _ReadReaders:
    """Idle budgeted readers of one store read or one writer tenure.

    A reader is lent to one borrower at a time, on any thread of the read. The lock covers bookkeeping only.
    """

    #: Idle readers kept per path and protection class; a lend that finds none opens one.
    IDLE_PER_CLASS = 2

    def __init__(self, pool: ReaderPool | None = None) -> None:
        self.pool = pool
        self._lock = threading.Lock()
        self._closed = False
        self._idle: dict[tuple[str, bool], list[_Idle]] = {}

    def take(self, path, head: bool) -> tuple[sqlite3.Connection, tuple[int, int]] | None:
        with self._lock:
            idle = self._idle.get((str(path), head))
            reader = idle.pop() if idle else None
        if reader is None:
            return None
        if _identity_or_none(path) != reader.identity:
            # The path names another file now: this lend opens its own reader.
            _close_quietly(reader.conn)
            return None
        return reader.conn, reader.identity

    def give_back(self, path, head: bool, conn: sqlite3.Connection, identity: tuple[int, int]) -> bool:
        with self._lock:
            idle = self._idle.setdefault((str(path), head), [])
            if self._closed or len(idle) >= self.IDLE_PER_CLASS:
                return False
            idle.append(_Idle(conn, identity))
            return True

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.close_idle()

    def close_idle(self) -> None:
        with self._lock:
            idle = [reader for readers in self._idle.values() for reader in readers]
            self._idle.clear()
        for reader in idle:
            _close_quietly(reader.conn)


_READ_READERS: ContextVar[_ReadReaders | None] = ContextVar("collection_store_read_readers", default=None)


@contextmanager
def read_readers(pool: ReaderPool | None = None) -> Iterator[None]:
    """Let the budgeted lends of one read reuse readers and close its private readers when the scope ends.

    A store read enters it inside its reader-gate slot (``StoreServer._read_slot``). Idle
    readers held by a writer's pool close with that writer, like its other readers.

    Each fresh reader pays a connect, a schema parse, the governed views and its pragmas. A lent-again reader holds
    no snapshot (``_quiet``), so it reads the latest commit as a fresh one would. A scope inside another keeps the
    outer one's readers.
    """
    if _READ_READERS.get() is not None:
        yield
        return
    readers = _ReadReaders(pool)
    token = _READ_READERS.set(readers)
    try:
        yield
    finally:
        _READ_READERS.reset(token)
        readers.close()


_PINS_GUARD = threading.Lock()
_PINS: dict[object, tuple[Path, float, str]] = {}


@contextmanager
def pinned_read(path: Path, holder: str) -> Iterator[None]:
    """Record one open read snapshot of the store at ``path``, named ``holder``, for the block's length.

    A reader on an older snapshot keeps the commits made after it in the WAL, and the store thread's
    bound on the WAL (``runtime.StoreServer._checkpoint``) names the oldest such reader. ``holder``
    is a fixed label such as a tool's name, or a code location, never caller data.
    """
    key = object()
    with _PINS_GUARD:
        _PINS[key] = (Path(path), time.monotonic(), holder)
    try:
        yield
    finally:
        with _PINS_GUARD:
            del _PINS[key]


def report_pin(key: object, path: Path, started: float | None, holder: str) -> None:
    """Record the oldest read snapshot that a holder outside this process reports, or forget it with no ``started``."""
    with _PINS_GUARD:
        if started is None:
            _PINS.pop(key, None)
        else:
            _PINS[key] = (Path(path), started, holder)


def oldest_pin(path: Path) -> tuple[float, str] | None:
    """The age in seconds and the holder of the longest-open read snapshot of ``path`` in this process."""
    target = Path(path).resolve()
    with _PINS_GUARD:
        pins = list(_PINS.values())
    # A pin is recorded as its opener named the path, which costs no stat; only this rare look resolves it.
    held = [(started, holder) for where, started, holder in pins if where == target or where.resolve() == target]
    if not held:
        return None
    started, holder = min(held)
    return time.monotonic() - started, holder


def _file_identity(path: Path) -> tuple[int, int]:
    status = os.stat(path)
    return status.st_dev, status.st_ino


def _recorded_version(conn: sqlite3.Connection) -> int:
    """The schema version a store records, read from ``store_meta`` alone so a head reader may ask.

    A lend checks this number only, where a fresh open also checks the alembic revision: a migration
    changes both in one transaction, so only an edit from outside Evermatter can set them apart.
    """
    rows = conn.execute("SELECT value FROM store_meta WHERE key = ?", (schema.META_SCHEMA_VERSION,)).fetchall()
    try:
        return int(rows[0][0]) if rows else 0
    except (TypeError, ValueError) as error:
        raise CollectionStoreError("COLLECTION_STORE_SCHEMA_INVALID", "the recorded schema version is invalid") from error


def _close_quietly(conn: sqlite3.Connection) -> None:
    with suppress(sqlite3.Error):
        conn.close()


class _Idle(NamedTuple):
    conn: sqlite3.Connection
    identity: tuple[int, int]


class ReaderPool:
    """Read-only connections that one writer tenure lends to any thread, one borrower at a time.

    A fresh open pays a connect and a schema parse (about 3.5 ms) on every read, and the cached writer
    already outlives those reads. The pool belongs to its ``WriterConnection`` and closes with it: an idle
    reader outliving the writer would keep the last commits in the WAL, block ``journal_mode=DELETE``
    and, on Windows, a replacement of the file. A lend that finds no idle reader opens one, and a lend
    that no longer fits (the pool is closed or full, or the file changed) falls back to what every read
    did before the pool: a reader opened for this call alone.

    Each lend checks that the path still names the reader's file and re-reads the recorded schema
    version, so it refuses exactly as the matching opener would. A reader returns to idle only with no
    open transaction and no active statement. The lock covers bookkeeping only, never a read or a close.
    Lock order: manager locks, then this lock; this lock is a leaf.
    """

    #: Idle readers kept per protection class; extra concurrent demand opens one more for its call.
    IDLE_PER_CLASS = 2

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._closed = False
        # Two protection classes, fixed by code and not a vocabulary: True is the head reader (authorizer
        # ``_head_only``), False the plain one (the store guard's authorizer once its governed views exist). A reader keeps its class for life.
        self._idle: dict[bool, list[_Idle]] = {True: [], False: []}
        # Budgeted reads settle on a zero busy timeout. Keep these readers
        # separate from ordinary lends and the private TEMP connection of a query.
        self._budgeted = _ReadReaders()

    @contextmanager
    def lend(self, *, head: bool, oldest: int = 0) -> Iterator[sqlite3.Connection]:
        """Lend a head or plain reader that refuses a store whose recorded schema is below ``oldest``."""
        if (checkpoint := request_budget.store_read_checkpoint()) is not None:
            with _budgeted_reader(self.path, head=head, oldest=oldest, checkpoint=checkpoint) as conn:
                yield conn
            return
        conn, version, identity = self._take(head)
        healthy = False
        try:
            if version > schema.SCHEMA_VERSION:
                raise CollectionStoreError(
                    "COLLECTION_STORE_SCHEMA_NEWER", str(schema.SchemaVersionError(version, schema.SCHEMA_VERSION)))
            if version < oldest:
                raise CollectionStoreError(
                    "COLLECTION_STORE_SCHEMA_PENDING", "the collection store has not been migrated by its writer yet")
            yield conn
            # The same test as `read_readers` applies: one rule for when any reader may be lent again.
            healthy = identity is not None and _reusable(conn)
        finally:
            self._give_back(head, conn, identity if healthy else None)

    def close(self) -> None:
        """Close the idle readers now; a lent reader closes when its lend ends."""
        self._budgeted.close()
        with self._lock:
            self._closed = True
        self.close_idle()

    def close_idle(self) -> None:
        """Close the idle readers, whose page caches may hold what the file no longer does; the next lend opens its own."""
        self._budgeted.close_idle()
        with self._lock:
            idle = [reader for readers in self._idle.values() for reader in readers]
            for readers in self._idle.values():
                readers.clear()
        for reader in idle:
            _close_quietly(reader.conn)

    def _take(self, head: bool) -> tuple[sqlite3.Connection, int, tuple[int, int] | None]:
        """An idle reader that still names the store's file, else a fresh one; the identity is None for one-call readers."""
        with self._lock:
            poolable = not self._closed
            idle = self._idle[head].pop() if poolable and self._idle[head] else None
        if idle is not None:
            try:
                same = _file_identity(self.path) == idle.identity
            except OSError:
                same = False
            if same:
                try:
                    return idle.conn, _recorded_version(idle.conn), idle.identity
                except BaseException:
                    _close_quietly(idle.conn)
                    raise
            # The path names another file or none, so this call opens its own reader and pools nothing.
            _close_quietly(idle.conn)
            poolable = False
        try:
            before = _file_identity(self.path)
        except OSError:
            before = None
        conn, version = (
            _open_head(self.path, BUSY_TIMEOUT_MS) if head
            else _open_read_only(self.path, BUSY_TIMEOUT_MS, governed=True)
        )
        try:
            after = _file_identity(self.path)
        except OSError:
            after = None
        return conn, version, after if poolable and before == after else None

    def _give_back(self, head: bool, conn: sqlite3.Connection, identity: tuple[int, int] | None) -> None:
        if identity is not None:
            with self._lock:
                if not self._closed and len(self._idle[head]) < self.IDLE_PER_CLASS:
                    self._idle[head].append(_Idle(conn, identity))
                    return
        _close_quietly(conn)


class AheadPool(ReaderPool):
    """The readers that fetch a search's rows into memory beside it (``vault_store.read_ahead``), kept apart so
    that they never take a reader from a request."""

    IDLE_PER_CLASS = 8


def _quiet(conn: sqlite3.Connection) -> bool:
    """Whether a returned reader holds no transaction and no active statement, so the next lend sees the latest commit."""
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        # A cursor left half-read pins its snapshot while ``in_transaction`` is False, and only closing the
        # reader releases it. ``interrupt`` takes effect only while a statement is active, so then this
        # SELECT fails as interrupted; with none active it is a no-op.
        conn.interrupt()
        conn.execute("SELECT 1").fetchall()
        return True
    except sqlite3.Error:
        return False


def head_reader(path: Path, pool: ReaderPool | None = None):
    """A head reader for one ``with`` block: lent by ``pool`` when given, else freshly opened and closed."""
    if pool is None and (checkpoint := request_budget.store_read_checkpoint()) is not None:
        return _budgeted_reader(path, head=True, oldest=0, checkpoint=checkpoint)
    return closing(open_head_reader(path)) if pool is None else pool.lend(head=True)


def ownership_reader(path: Path, pool: ReaderPool | None = None):
    """A plain reader at any supported schema (ownership declarations ride the unchanged metadata wire)."""
    if pool is None and (checkpoint := request_budget.store_read_checkpoint()) is not None:
        return _budgeted_reader(path, head=False, oldest=0, checkpoint=checkpoint)
    return closing(_open_read_only(path, BUSY_TIMEOUT_MS)[0]) if pool is None else pool.lend(head=False)


def store_reader(path: Path, pool: ReaderPool | None = None, *, oldest: int | None = None):
    """A plain reader at schema ``oldest`` or later, by default the current schema, as ``open_reader`` opens it."""
    oldest = schema.SCHEMA_VERSION if oldest is None else oldest
    if pool is None:
        if (checkpoint := request_budget.store_read_checkpoint()) is not None:
            return _budgeted_reader(path, head=False, oldest=oldest, checkpoint=checkpoint)
        return closing(open_reader(path, oldest=oldest))
    return pool.lend(head=False, oldest=oldest)


#: The pragmas of a query connection's memory policy. The SQL worker process runs them too, so they live here as data.
QUERY_MEMORY_PRAGMAS = (
    "PRAGMA cache_size=-8192",
    "PRAGMA mmap_size=0",
    "PRAGMA temp_store=FILE",
    "PRAGMA temp.cache_size=-1024",
)


def apply_query_memory_policy(conn: sqlite3.Connection) -> None:
    """Bound a query connection's memory: a small page cache, no memory map, and TEMP on disk.

    Changing `temp_store` deletes every TEMP object, so a caller creates its TEMP objects after this.
    """
    for pragma in QUERY_MEMORY_PRAGMAS:
        conn.execute(pragma)


def open_query_reader(path: Path, *, busy_timeout_ms: int = 200) -> sqlite3.Connection:
    """A dedicated read-only main database with private, disk-backed TEMP."""
    # This is a new connection, never a pooled reader whose protection changes.
    conn = open_reader(path, busy_timeout_ms=busy_timeout_ms, governed=False)
    try:
        conn.execute("PRAGMA query_only=OFF")
        apply_query_memory_policy(conn)
        # The governed views are TEMP objects, so they come after the memory policy.
        from ..vault_store import governed_views

        governed_views.install(conn)
    except BaseException:
        conn.close()
        raise
    return conn
