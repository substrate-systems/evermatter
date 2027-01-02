"""Vault-bound lifetime for admitted collection stores.

Admission comes only from a trusted producer session (``admission``) that holds
custody, fence and takeover authority. Release
capabilities control serving; compatibility gates supported launchers.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import (
    AbstractContextManager,
    ExitStack,
    closing,
    contextmanager,
    nullcontext,
    suppress,
)
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import Any, NamedTuple

from .. import (
    call_spans,
    foreground_priority,
    held_fs,
    mutation_lock,
    read_gate,
    request_budget,
    save_door,
    state_paths,
)
from . import connection, legacy_originals, reader_gate, replica, schema

logger = logging.getLogger(__name__)

#: A9/N4: steady writes publish the replica at most once per interval, outside the write path.
PUBLISH_INTERVAL_SECONDS = 60.0
#: A burst of commits shares one publication once writes pause this long.
PUBLISH_SETTLE_SECONDS = 1.0
#: The coalesced copy's runaway limit. It ends a stuck copy, not a slow one, so it sits far above a
#: production-sized store's copy time under load; it also bounds how long one copy's snapshot holds WAL
#: frames. It never grows after a failure: a stopped copy retries after the publisher's pause.
PUBLISH_CEILING_SECONDS = 30 * 60.0
#: The cutoff share for starting optional view work; an in-flight filesystem call or
#: required finalization may finish later. Pending views leave time for replica publication.
DRAIN_SHARE = 0.5
#: The `_Collections/` watch (A4): stat the replica every tick; hash it only when that changes.
WATCH_SECONDS = 1.0
_BUSY_RETRY_SECONDS = 0.05
#: While kept staging entries hold publication, the log repeats its warning this often, so the owner still finds it.
HELD_REMINDER_SECONDS = 60 * 60.0
#: Windows refuses to open the replica while a rename replaces it. The swap ends within milliseconds,
#: so the watch tries to open it this many times in all, pausing a little longer after each refusal
#: (one try, then up to three retries), before it fails.
_SWAP_OPEN_ATTEMPTS = 4
_SWAP_OPEN_PAUSE_SECONDS = 0.025
#: What a read pauses before it reads again after a commit moved a collection that it reads
#: (design D6), or before its next empty admission unit after one ran (D5). The pause doubles
#: per try up to the cap, and the read's own deadline ends the tries.
_REREAD_PAUSE_SECONDS = 0.005
_REREAD_PAUSE_MAX_SECONDS = 0.1
#: What `_read_beside` returns when a commit moved a collection under a read, for `read_beside` to read again.
_COMMIT_MOVED = object()
#: How often a read's queued admission unit looks for a writer that another request's
#: checkout admitted, as `await_open` looks for the store's opening. Each look reads a few
#: attributes under the queue's lock.
_WRITER_LOOK_SECONDS = 0.05
#: The store thread's `_occupant` while it waits for work, so that idle is a state it sets and not a gap.
_IDLE = object()
#: The refusal waits that a turn of the store thread explains: the request was never taken, so the thread was
#: busy with other work (`StoreServer._busy_refusal`).
_WAITS_ON_THE_THREAD = frozenset({"queue", "intake"})
#: How often a read that waits for a save of its connection looks at the queue again. A write that
#: the queue refuses leaves it without ending its wait (``_Call.done``), and each look walks the
#: queue under its lock.
_OWN_WRITE_LOOK_SECONDS = 0.05
#: What `_call` returns for a request that it withdrew before the store thread took it.
_WITHDRAWN = object()


class _StaleSnapshot(NamedTuple):
    records_query: bool


class _WriterAdmission(NamedTuple):
    records_query: bool
    open_writer: bool = True


#: Why a snapshot read stopped waiting for the lease's lock, which a writer acquisition holds
#: across a coordinator call.
_LEASE_LOCK_BUSY = ("the store's writer lease is busy with the coordinator; "
                    "send the same read again shortly")


class _LeaseLockWaits:
    """The time a snapshot read may wait, in all, for the lease's lock inside its reader slot.

    A writer acquisition holds that lock across a coordinator call, so a read that waited for it
    as long as its own allowance would keep its slot, and a few such reads every slot, for the
    call. The read gets its acceptance window for these waits, as for its admission (design D2).
    Only waiting spends it, so a read whose own work outlasts its acceptance deadline still takes a
    lock that a short call holds. A free lock is always taken.
    """

    def __init__(self, seconds, owner=None):
        self.left = seconds
        # The store thread's passes, which a derivation turn parked at a yield holds a borrow for.
        self.owner = owner

    @contextmanager
    def holding(self, lock):
        check = request_budget.store_read_checkpoint()
        if check is not None:
            check()
        own = check is None or self.left < check.remaining()
        limit = self.left if own else check.remaining()
        start = time.monotonic()
        with foreground_priority.awaiting_bulk(owner=self.owner):
            acquired = lock.acquire(timeout=max(0.0, limit))
        self.left -= time.monotonic() - start
        if not acquired:
            if not own:
                raise request_budget.ReadBudgetExhausted()
            raise connection.busy(_LEASE_LOCK_BUSY)
        try:
            if check is not None:
                check()
            yield
        finally:
            lock.release()


# Producer-bound runtimes by vault: the export flush and the in-service owner route find them.
_SERVING = weakref.WeakValueDictionary()
#: What a service derives from its store in the background: each is called with the vault root when this process admits
#: the store and after a commit, and must not wait.
_FOLLOWERS: list[Callable[[Path], object]] = []


def follow_commits(follower: Callable[[Path], object]) -> None:
    """Call `follower` from now on when this process admits a store and after each commit."""
    if follower not in _FOLLOWERS:
        _FOLLOWERS.append(follower)


class _Publisher:
    """Coalesced replica publication and the `_Collections/` watch for one admitted store.

    Publication copies a pinned snapshot outside the vault-wide mutation boundary, so
    writes, file-collection writes included, proceed during the copy and verification.
    Brief steps hold the boundary at idle instants and compare held-file witnesses
    before each effect; a write arriving during one waits for it. The watch
    hashes the replica against the digest this instance last published when its stat
    signature changes. A foreign rewrite that keeps inode, size and mtime is found by
    the next publication's check-then-swap, which records the divergence and preserves
    the foreign bytes; the watch decides nothing.
    """

    def __init__(self, runtime):
        self.runtime = runtime
        self.condition = threading.Condition()
        self.dirty = None  # (first, latest) unpublished commit, monotonic
        self.published = None  # last coalesced publication, monotonic
        self.foreign = False
        # The foreign bytes are the ones owner adopt-local recorded; settlement replaces them once the gate frees.
        self.adopted = False
        self.retry = None
        self.signature = None
        # The pause after a failed tick and the failure it last logged; both clear once nothing is pending.
        self.pause = None
        self.failure = None
        # The hold reason last warned about and when, until publication succeeds again.
        self.held = None
        # A pending create waits for the next copy, so it starts without the coalescing delay.
        self.urgent = False
        threading.Thread(target=self.run, name="exomem-collection-replica", daemon=True).start()

    def note_commit(self):
        with self.condition:
            now = time.monotonic()
            self.dirty = (now if self.dirty is None else self.dirty[0], now)
            self.condition.notify()

    def due_now(self):
        """Publish at the next tick, before the coalescing interval: a pending create's cutover waits for it."""
        with self.condition:
            now = time.monotonic()
            self.dirty = (now if self.dirty is None else self.dirty[0], now)
            self.urgent = True
            self.condition.notify()

    def report_held(self, reason):
        """Warn when a hold starts or names other entries, and again each reminder interval while it lasts."""
        with self.condition:
            now = time.monotonic()
            if self.held is not None and self.held[0] == reason and now - self.held[1] < HELD_REMINDER_SECONDS:
                return
            self.held = (reason, now)
        logger.warning("collection store replica %s; saves continue in the live store meanwhile", reason)

    def due(self, now):
        due = None
        if self.dirty is not None:
            first, latest = self.dirty
            due = min(latest + PUBLISH_SETTLE_SECONDS, first + PUBLISH_INTERVAL_SECONDS)
            if self.published is not None:
                due = max(due, self.published + PUBLISH_INTERVAL_SECONDS)
            if self.urgent:
                due = now
        if self.foreign:
            due = now
        if due is not None and self.retry is not None:
            due = max(due, self.retry)
        return due

    def run(self):
        manager = self.runtime.manager
        while True:
            with self.condition:
                now = time.monotonic()
                due = self.due(now)
                wait = WATCH_SECONDS if due is None else min(WATCH_SECONDS, due - now)
                if wait > 0:
                    self.condition.wait(wait)
            if manager._stop.is_set() or manager._store_closed:
                return
            if manager.store_copies_ended:
                self.finish_swap()
                return
            try:
                self.tick()
            except Exception as error:  # noqa: BLE001 - transient errors leave the replica work pending
                if manager.store_copies_ended:
                    continue
                failure = (type(error), getattr(error, "code", None))
                with self.condition:
                    if not self.foreign:
                        self.retry = time.monotonic() + PUBLISH_INTERVAL_SECONDS
                    # A lasting failure, a foreign replica's included, backs off to the publish interval.
                    self.pause = WATCH_SECONDS if self.pause is None else min(
                        PUBLISH_INTERVAL_SECONDS, self.pause * 2)
                    pause, repeated, self.failure = self.pause, self.failure == failure, failure
                if failure[1] == replica.HELD_CODE:
                    # Saves continue into the live store; only the vault copy waits for the owner.
                    self.report_held(error.reason)
                elif getattr(error, "gate_held", False):
                    # A busy store, or a stop or orderly publication that cancelled the step: expected, and the
                    # cause names it, so no traceback. The pause above keeps the next gate off the store meanwhile.
                    (logger.debug if repeated else logger.info)(
                        "collection store replica publication waits: %s", error.reason)
                elif repeated:
                    logger.debug("collection store replica publication remains pending", exc_info=True)
                else:
                    logger.warning("collection store replica publication remains pending", exc_info=True)
                if self.rest(pause):
                    return
                continue
            with self.condition:
                if self.dirty is None and not self.foreign:
                    if self.failure is not None:
                        logger.info("collection store replica publication is no longer pending")
                    self.pause = self.failure = self.held = None

    def rest(self, pause):
        """Wait out the delay after a failed observation, which no commit shortens; True when the manager stopped.

        The beginning of the service's stop ends it: the swap that the failure may have left half done has to be
        finished before the store closes.
        """
        manager, ends = self.runtime.manager, time.monotonic() + pause
        while not manager.store_copies_ended and (left := ends - time.monotonic()) > 0:
            if manager._stop.wait(min(left, WATCH_SECONDS)):
                return True
        return False

    def finish_swap(self):
        """Once the service has begun to stop: start no copy, but finish a swap that an attempt left half done.

        Between its two renames the vault has no replica at its name. A busy gate or a lease check can end an attempt
        there, and no later tick comes to take the swap up again. Only a released lease or a finished swap ends this
        early: a lease check that fails once does not.
        """
        runtime, manager = self.runtime, self.runtime.manager
        undone = False
        while not manager._store_closed:
            token = manager._fencing_token
            try:
                if token is None or not runtime.swap_pending():
                    logger.info("the background copy of the collection store ended with the service")
                    return
                undone = True
                if runtime.reporting_ready(token):
                    manager._publish_collection_store(
                        token, deadline=time.monotonic() + PUBLISH_CEILING_SECONDS, stage_new=False)
            except Exception:  # noqa: BLE001 - the next look tries again, until the store closes
                logger.debug("the collection store's replica still waits for its swap", exc_info=True)
            if manager._stop.wait(WATCH_SECONDS):
                break
        if undone:
            logger.warning("the service ended before the vault's copy of the collection store was back at its name; "
                           "the next start finishes it")

    def tick(self):
        runtime, manager = self.runtime, self.runtime.manager
        token = manager._fencing_token
        # Release already flushed and an unadmitted takeover rechecks the replica itself:
        # neither has anything to publish.
        if token is None or not runtime.reporting_ready(token):
            with self.condition:
                self.dirty, self.foreign, self.retry, self.urgent = None, False, None, False
            return
        self.watch()
        now = time.monotonic()
        with self.condition:
            due = self.due(now)
            if due is None or due > now:
                return
            dirty, foreign, adopted = self.dirty, self.foreign, self.adopted
        # A diverged store waits for the owner; the store is read only when something is due.
        if runtime._meta(schema.META_REPLICA_DIVERGENCE) != [None]:
            with self.condition:
                self.dirty, self.foreign, self.retry = None, False, None
            return
        if not foreign and runtime.replica_current():
            with self.condition:
                if self.dirty == dirty:
                    self.dirty, self.urgent = None, False
            return
        from .. import metrics, reserved_paths

        wait = reserved_paths.identity_projection_wait(runtime.root)
        # Gated verification only finds adopted bytes again, by hashing the whole replica.
        if wait and (not foreign or adopted):
            with self.condition:
                self.retry = now + min(wait, WATCH_SECONDS)
            return

        try:
            head = manager._publish_collection_store(token, deadline=now + PUBLISH_CEILING_SECONDS,
                                                     stage_new=not wait)
        except connection.CollectionStoreError:
            metrics.inc_counter("evermatter_store_publication_refused_total")
            raise
        if head is None:
            metrics.inc_counter("evermatter_store_publication_refused_total")
        with self.condition:
            if head is None:
                # A release, stop or export flush holds the store and publishes the head itself, so polling it at
                # the busy pace only takes processor time from that flush. Only a publication step sets the
                # handoff together with `_store_publishing`. Read without the manager's lock: it picks the pause.
                flushing = manager._store_handoff and not manager._store_publishing
                self.retry = time.monotonic() + (min(wait, WATCH_SECONDS) if wait else
                                                 WATCH_SECONDS if flushing else _BUSY_RETRY_SECONDS)
                return
            if wait:
                # The watch was rechecked without staging the pending local commits.
                self.foreign, self.retry = False, None
                return
            self.published, self.foreign, self.retry = now, False, None
            # A create that committed during this copy still waits for the next one.
            self.urgent = self.urgent and self.dirty != dirty
            self.dirty = None if self.dirty == dirty else (now, self.dirty[1])

    def watch(self):
        from . import replica
        from .takeover import replica_watch_signature

        # Hashing the replica holds it open, and on Windows that open has no share-delete, so a
        # publication's delete-access open of the same file is refused (IO_REFUSED). Hash only while
        # no publication runs; a busy tick keeps the old signature and rechecks. The watch never takes
        # the publication's serial lock: a coalesced publication that finds it taken skips its window.
        with replica.watch_turn(self.runtime.root) as free:
            if not free:
                return
            signature = replica_watch_signature(self.runtime.root)
            if signature == self.signature:
                return
            state = self.runtime.replica_state(signature)
        self.signature = signature
        with self.condition:
            self.adopted = state == "adopted"
            if state != "published":
                self.foreign = True
                self.retry = None


#: The readers of the read that runs now, in a process that serves no runtime (``one_reads_pool``).
_ONE_READS_POOL: ContextVar[connection.ReaderPool | None] = ContextVar("collection_store_one_reads_pool", default=None)


@contextmanager
def one_reads_pool(root) -> Iterator[None]:
    """Lend the steps of one read each other's readers of the store, in a process that has no writer to lend them.

    They close as the block ends. A reader that outlived it would keep the last commits in the WAL, and would stop the
    writer from replacing the file (``connection.ReaderPool``).
    """
    pool = connection.ReaderPool(connection.store_path(root))
    token = _ONE_READS_POOL.set(pool)
    try:
        yield
    finally:
        _ONE_READS_POOL.reset(token)
        pool.close()


def reader_pool(root, path):
    """The reader pool of the serving runtime's cached writer for the store at ``path``, else the one of the read that
    runs now (``one_reads_pool``), else None.

    None means open a fresh reader, as every read did before the pool: no runtime serves ``root``
    here, it holds no live writer, or that writer is not on this store file (R2).
    """
    runtime = _SERVING.get(root) or _SERVING.get(Path(root).resolve())
    if runtime is not None:
        return runtime.reader_pool(path)
    pool = _ONE_READS_POOL.get()
    return pool if pool is not None and Path(path) == pool.path else None


def ahead_pool(root, path):
    """The pool of the readers that read a search's rows ahead, under the terms of ``reader_pool``, else None."""
    runtime = _SERVING.get(root) or _SERVING.get(Path(root).resolve())
    return None if runtime is None else runtime.reader_pool(path, ahead=True)


def admitted(root) -> bool:
    """Whether this process holds the writer lease of the store at ``root`` and admitted the store for this tenure."""
    runtime = _SERVING.get(root) or _SERVING.get(Path(root).resolve())
    token = None if runtime is None else runtime.manager._fencing_token
    return token is not None and bool(runtime.reporting_ready(token))


def flush_for_export(vault_root, *, timeout=30.0):
    """Synchronously publish the replica of an admitted store this process serves: a test helper now.

    No export calls it: every export carries a snapshot of the live store instead
    (``export_member``, task 10.11). Tests call it to publish at once, and task 10.13
    removes it with the replica. Returns the flushed head, or None when no flush runs
    here and the replica already carries the live head. When this process cannot flush
    (no admitted store, a lost lease or lost custody) and the live store is ahead of
    the head it last published, it refuses FLUSH_PENDING.
    """
    root = Path(vault_root).resolve()
    runtime = _SERVING.get(root)
    token = None if runtime is None else runtime.manager._fencing_token
    if token is not None and runtime.reporting_ready(token):
        head = runtime.manager._release_collection_store(
            token, deadline=time.monotonic() + timeout, release=False)
        if not head:
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_FLUSH_PENDING", "the replica could not be flushed before export")
        return head
    path = connection.store_path(root)
    if path.exists() and not _replica_carries_live_head(path):
        raise connection.CollectionStoreError(
            "COLLECTION_STORE_FLUSH_PENDING",
            "the live store is ahead of its published replica and this process cannot flush it")
    return None


def _replica_carries_live_head(path):
    """Whether the replica this store last published carries its committed head; only ``flush_for_export`` reads it."""
    with closing(connection.open_reader(path)) as reader:
        reader.execute("BEGIN")
        meta = legacy_originals.metadata(reader)
    sequence, head = int(meta[schema.META_COMMIT_SEQ]), meta.get(schema.META_STORE_HEAD_HASH)
    published = json.loads(meta.get(schema.META_PUBLISHED_REPLICA_HEAD) or "null")
    if published is not None:
        return (published["commit_seq"], published["head_hash"]) == (sequence, head)
    # A tenure adopted at this head has published nothing new since the replica it adopted.
    entry = json.loads(meta[schema.META_LINEAGE])[-1]
    return sequence == 0 or (meta.get(schema.META_LAST_PUBLISHED_REPLICA_SHA256) is not None
                             and entry["adopted_from"] is not None and entry["adopted_at_commit_seq"] == sequence)


class _Scope:
    def __init__(self):
        self.active = True
        self.thread = threading.get_ident()
        self.entered = 0
        self.cursors = weakref.WeakSet()
        self.iterators = weakref.WeakSet()

    def require_departure(self, writer):
        self.check()
        # Departing with live SQL would let canonical metadata escape its caller's snapshot or rollback.
        if self.entered or writer.connection.in_transaction or writer._operation is not None:
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_BUSY", "Source metadata requires closed store read and operation scopes")

    def close(self):
        try:
            for borrowed in tuple(self.iterators):
                # SQL-bearing iterators expose close; materialized iterators own no SQL resources.
                close = getattr(borrowed._value, "close", None)
                if close is not None:
                    close()
        finally:
            self.active = False
            for cursor in self.cursors:
                with suppress(sqlite3.Error):
                    cursor.close()
            self.cursors.clear()
            self.iterators.clear()

    def check(self):
        if not self.active:
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_CHECKOUT_CLOSED", "the preview checkout has ended"
            )
        if self.thread != threading.get_ident():
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_WRITER_THREAD", "the opening thread owns the writer connection"
            )

    def wrap(self, value):
        from .census import Census
        from .governance import OperationAuthorization, ReleaseCache
        from .inspection import InspectionCache
        from .writer import CollectionWriter

        # Python 3.11 paths implement a deprecated no-op context manager;
        # they are ordinary values, not resources borrowed from this checkout.
        if isinstance(value, Path):
            return value
        if isinstance(value, sqlite3.Cursor):
            self.cursors.add(value)
        if isinstance(value, (
            sqlite3.Connection, sqlite3.Cursor, connection.WriterConnection,
            CollectionWriter, OperationAuthorization, ReleaseCache, InspectionCache,
            Census,
            AbstractContextManager, Iterator,
        )):
            borrowed = _Borrowed(value, self)
            if isinstance(value, Iterator) and not isinstance(value, sqlite3.Cursor):
                self.iterators.add(borrowed)
            return borrowed
        return value


class _Borrowed:
    """Guard saved preview bindings, SQL cursors and deferred context managers."""

    def __init__(self, value, scope):
        object.__setattr__(self, "_value", value)
        object.__setattr__(self, "_scope", scope)

    def __getattr__(self, name):
        self._scope.check()
        value = getattr(self._value, name)
        wrapped = self._scope.wrap(value)
        if wrapped is not value or not callable(value):
            return wrapped

        @wraps(value)
        def call(*args, **kwargs):
            from .preview import _WriterAccess

            self._scope.check()
            # Internal evidence uses handle identity, not proxy identity.
            def unwrap(arg):
                if isinstance(arg, _WriterAccess):
                    arg = arg._phase.writer()
                if isinstance(arg, _Borrowed):
                    arg._scope.check()
                    return arg._value
                return arg

            args = tuple(unwrap(arg) for arg in args)
            kwargs = {key: unwrap(arg) for key, arg in kwargs.items()}
            return self._scope.wrap(value(*args, **kwargs))
        return call

    def __setattr__(self, name, value):
        self._scope.check()
        setattr(self._value, name, value)

    def __iter__(self):
        self._scope.check()
        return self

    def __next__(self):
        self._scope.check()
        return self._scope.wrap(next(self._value))

    def __enter__(self):
        self._scope.check()
        value = self._value.__enter__()
        self._scope.entered += 1
        return self._scope.wrap(value)

    def __exit__(self, *args):
        self._scope.check()
        try:
            return self._value.__exit__(*args)
        finally:
            self._scope.entered -= 1


@contextmanager
def borrowed_writer(root, handle, manager):
    """Legacy callers retain ownership, but every bound use counts as a borrower."""
    from ..writer_lease import _ACTIVE_LEASE_MANAGER
    from .writer import CollectionWriter

    # A detached snapshot needs no writer checkout, even when the writer owns the pool.
    detached = isinstance(handle, connection.SnapshotHandle) and handle.own_reader
    checkout = nullcontext() if detached else manager._collection_store_checkout()
    with checkout:
        handle.require_owner_thread()
        scope = _Scope()
        manager_context = _ACTIVE_LEASE_MANAGER.set(manager)
        try:
            yield scope.wrap(CollectionWriter(root, handle))
        finally:
            scope.close()
            _ACTIVE_LEASE_MANAGER.reset(manager_context)


def installed_replica_sha256(root):
    """The sha256 of the replica installed under its vault name; FileNotFoundError when the name is absent."""
    from ..vault_portability import _open_regular_source_native

    for attempt in range(1, _SWAP_OPEN_ATTEMPTS + 1):
        try:
            descriptor, _ = _open_regular_source_native(replica.replica_path(root))
            break
        except PermissionError:
            if attempt == _SWAP_OPEN_ATTEMPTS:
                raise  # A lasting refusal leaves the work pending, as any failed tick does.
            time.sleep(_SWAP_OPEN_PAUSE_SECONDS * attempt)
    with os.fdopen(descriptor, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class CollectionStoreRuntime:
    """One cached operation writer and a fresh writer for quiescent publication."""

    def __init__(self, vault_root: Path, manager, *, authority_check: Callable[[], bool],
                 _bootstrap=False):
        self.root = Path(vault_root).resolve()
        self.path = connection.store_path(self.root).resolve()
        self.manager = manager
        self._authority_check = authority_check
        self._handle = None
        self._writer_token = None
        self._identity = None
        self._bootstrap = _bootstrap
        self._acquisition = None
        self._admitted_token = None
        # A producer session resolves takeover/adoption for an unadmitted token;
        # its unresolved outcome (sync pending or divergence) admits reads only.
        self._resolver = None
        self._takeover = None
        # The request id of a served import whose collections committed while its marker and replica wait
        # (`served_import`). Until it finishes, reads go on beside it unresolved and writes refuse as busy.
        self._served_finish = None
        # A settlement refusal for the current token, raised again until due (takeover.Refused).
        self._refused = None
        # Until when a takeover's settlement waits out release pins; a new pin waits (design D15).
        self._retire_drain_until = None
        # What that drain makes way for, which a read that it holds past its deadline is told.
        self._retire_drain_cause = None
        # A producer re-derives custody for each publication, which writes into the vault.
        self._publication_custody = None
        # The producer session that bound this runtime, if any (the in-service owner route).
        self._session = None
        # The last admitted token published its head when it released the lease.
        self._handed_off = False
        self._publisher = None
        # The (code, reason) of a routine create's last failed cutover, which its collection refuses with
        # until a cutover succeeds (`admission.create_refusal`).
        self.create_failure = None
        # Before this worker opens the store, so no door window of the last one admits a release (``read_gate``).
        read_gate.reset(self.root)
        if not (_bootstrap and not self.path.exists()):
            # Only a producer adopting a copied vault starts before its live store exists.
            initial = self.sample_head()
            self._identity = (initial.store_id, initial.instance_id)
        with manager._lock:
            if manager._collection_store is not None:
                raise ValueError("the lease manager already owns a collection store runtime")
            manager._collection_store = self

    def record_acquisition(self, record):
        if self._acquisition is None or self._acquisition.fencing_token != record.fencing_token:
            self._acquisition = record
            self.withdraw_admission()

    def owe_predecessors_work(self):
        """Owe the derivation that another process of this vault committed and may not have finished.

        A start owes it once. A process that takes turns with a peer (``LeaseManager._yield_to_peer``) takes the
        store over again without one, and a peer that was killed leaves the rows of its last pages.
        """
        from ..vault_store import derivation

        derivation.owe(self.root)

    def withdraw_admission(self):
        """Every un-admission: the read door's gate gets a new epoch, closed, so no window opened before admits."""
        self._admitted_token = None
        read_gate.reset(self.root)

    def readmit(self, token):
        """Give back the admission a step withdrew and then did not need to replace."""
        self._admitted_token = token
        read_gate.publish(self.root, self.door_state())

    def rebind(self, identity):
        """Serve ``identity``, the ``(store_id, instance_id)`` an owner step made live under the boundary.

        The step replaced the live store or continued it as a new tenure, which the
        identity check of ``sample_head`` would otherwise refuse, and a pending takeover
        verdict described the store before it.
        """
        with self.manager._report_lock:
            self._identity = identity
            self._takeover = self._refused = None
            read_gate.publish(self.root, self.door_state())

    def admission_recorded(self, token):
        """Whether ``record_admission(token)`` would change nothing, as for a tenure that kept its admission."""
        return (self._admitted_token == token and self._takeover is None and self._refused is None
                and not self._handed_off and self._publisher is not None)

    def record_admission(self, token):
        self._admitted_token = token
        self._takeover = self._refused = None
        self._handed_off = False
        if self._publisher is None:
            self._publisher = _Publisher(self)
        read_gate.publish(self.root, self.door_state())
        self._tell_followers()

    def door_state(self):
        """``(store_id, instance_id, fencing_token)`` that a read door may serve under, or None while it may not."""
        manager = self.manager
        token = manager._fencing_token if manager.config.enabled else 0
        admitted = token is not None and (not self._bootstrap or self._admitted_token == token)
        if not admitted or self._identity is None or manager._store_released or manager._store_closed:
            return None
        return (*self._identity, token)

    def door_transition(self):
        """This runtime's transition on the read door's gate: every step that waits on release pins takes one."""
        return read_gate.transition(self.root, self.door_state)

    def _note_commit(self):
        """Start what follows a commit of this store in the background: the replica copy and each follower."""
        if self._publisher is not None:
            self._publisher.note_commit()
        self._tell_followers()

    def _tell_followers(self):
        for follow in _FOLLOWERS:
            try:
                follow(self.root)
            except Exception:  # noqa: BLE001 - the commit stands whatever a derived index does with it
                logger.warning("a follower of the collection store could not start", exc_info=True)

    def publication_held(self, reason):
        """An admission whose publication kept entries hold: the replica stays pending and the publisher retries."""
        self._publisher.report_held(reason)
        self._publisher.note_commit()

    def reader_pool(self, path=None, *, ahead=False):
        """The cached writer's reader pool when it is open on ``path`` (this runtime's store by default), else None."""
        handle = self._handle
        if handle is None or handle._closed or handle.path != self.path:
            return None
        if path is not None and Path(path) != self.path and Path(path).resolve() != self.path:
            return None
        return handle.ahead if ahead else handle.readers

    def _meta(self, *keys):
        with connection.store_reader(self.path, self.reader_pool()) as reader:
            found = dict(reader.execute(
                f"SELECT key,value FROM store_meta WHERE key IN ({','.join('?' * len(keys))})", keys))
        return [found.get(key) for key in keys]

    def replica_current(self):
        """Whether the replica already carries the live committed head and lease epoch."""
        head = self.sample_head()
        published, published_epoch, epoch = self._meta(
            schema.META_PUBLISHED_REPLICA_HEAD, schema.META_PUBLISHED_REPLICA_EPOCH,
            schema.META_LEASE_EPOCH,
        )
        return published is not None and published_epoch == epoch and (
            json.loads(published)["commit_seq"], json.loads(published)["head_hash"]
        ) == (head.commit_seq, head.head_hash)

    def swap_pending(self):
        """Whether a finished copy still waits for its swap, or stands inside it. A diverged store waits for its owner."""
        pending, divergence = self._meta(schema.META_PENDING_REPLICA_PUBLICATION, schema.META_REPLICA_DIVERGENCE)
        return divergence is None and pending is not None and json.loads(pending)["phase"] == "ready"

    def replica_state(self, signature):
        """``published`` for this instance's bytes, ``adopted`` for the bytes owner adopt-local recorded, else ``foreign``.

        A ready publication intent may also account for the installed bytes.
        """
        from ..vault_portability import PortabilityError

        if signature is not None:
            _, regular, links = signature
            if not regular or links != 1:
                return "foreign"
        digest, pending, adopted = self._meta(schema.META_LAST_PUBLISHED_REPLICA_SHA256,
                                              schema.META_PENDING_REPLICA_PUBLICATION,
                                              schema.META_ADOPTED_FOREIGN_REPLICA)
        try:
            allowed = replica.installed_digests(digest, json.loads(pending) if pending is not None else None)
            found = installed_replica_sha256(self.root)
        except FileNotFoundError:
            return "published" if digest is None else "foreign"
        except (KeyError, TypeError, ValueError, PortabilityError):
            return "foreign"
        if found in allowed:
            return "published"
        return "adopted" if adopted is not None and found == adopted else "foreign"

    def releases_without_head(self, token):
        """Whether an unadmitted producer token can hand the lease back without a head.

        No store commit can wait on it while this runtime's takeover is unresolved
        (writes refuse) or after its last admitted token published at release, for
        every later token, unless a durable create intent still awaits its cutover.
        """
        from . import authority

        if not (self._bootstrap and token is not None and token != self._admitted_token
                and (self._takeover is not None or self._handed_off)):
            return False
        if not self.path.exists():
            return True
        with connection.head_reader(self.path, self.reader_pool()) as reader:
            intent = authority.pending_create(reader)
        if intent is None:
            return True
        # A fresh reader accepted no work; the migration owner still owes its own publication.
        # A formerly admitted producer or pending create must retain its head handback obligation.
        return (intent["kind"] == authority.MIGRATE and self._publisher is None
                and self._admitted_token is None and self._acquisition is not None
                and self._acquisition.fencing_token == token and self._acquisition.granted)

    def status(self):
        """Operator view of admission; an unresolved takeover or divergence reports attention."""
        token = self.manager._fencing_token
        if token is not None and self.reporting_ready(token):
            with connection.store_reader(self.path, self.reader_pool()) as reader:
                reason = schema.divergence_reason(reader)
            if reason is not None:
                return {"status": "diverged", "code": "COLLECTION_STORE_DIVERGED", "attention": True, "reason": reason}
            return {"status": "admitted"}
        return self._takeover.status() if self._takeover is not None else {"status": "unadmitted"}

    def _retire_handle(self):
        """Close the cached writer unless a transaction is open; callers exclude borrowers."""
        handle = self._handle
        if handle is not None:
            if self.manager._store_release_pins or handle.connection.in_transaction:
                return False
            # No bound here: a caller that waits for the door's windows holds its own transition around this one.
            door = self.door_transition()
            try:
                door.begin(time.monotonic())
                door.ready()
                door.bump()
                # Quiescent close and the reader pool are the only cross-thread handle operations. The pool
                # has its own lock and lends one reader to one borrower at a time; close leaves a lent
                # reader to close when its lend ends.
                self._handle = None
                self._writer_token = None
                handle.close()
            finally:
                door.end()
            # The commit's resident resolver belongs to the writer that held the store, and so do the kept page cuts:
            # a store that another writer replaces may repeat the revisions that key them.
            from ..governance import admitted_view
            from ..vault_store import resident_catalogue

            resident_catalogue.forget(self.root)
            admitted_view.forget_cuts(self.root)
        return True

    def retire_idle_handle(self, *, drain_seconds=0.0, drain_cause=connection.TAKEOVER_SETTLEMENT):
        """Close the cached writer so a direct writer may open, only while nothing borrows it.

        With ``drain_seconds``, wait up to that long for checkout borrowers and release pins to
        end. A new borrow or release pin of a read waits for that drain (``await_retire_drain``),
        so reads cannot keep it going. ``drain_cause`` names what the drain makes way for, and a
        read that it holds past its deadline hears it (``drain_refusal``).
        """
        manager = self.manager
        until = time.monotonic() + drain_seconds
        door = self.door_transition()
        if drain_seconds:
            with manager._store_condition:
                self._retire_drain_until, self._retire_drain_cause = until, drain_cause
        try:
            while True:
                with manager._lock:
                    if self._handle is None and not (manager._store_borrowers or manager._store_handoff):
                        # Nothing to close, so skip `_report_lock`: a store renewal holds it across its coordinator
                        # call, and a create under the vault boundary retires here after it asks for one (D11).
                        return True
                door.begin(until)
                # The report lock comes before the manager lock, so the wait holds neither.
                with manager._report_lock, manager._lock:
                    if (not (manager._store_borrowers or manager._store_handoff)
                            and door.ready() and self._retire_handle()):
                        return True
                with manager._store_condition:
                    if (left := until - time.monotonic()) <= 0:
                        return False
                    manager._store_condition.wait(min(0.05, left))
        finally:
            door.end()
            if drain_seconds:
                with manager._store_condition:
                    self._retire_drain_until = self._retire_drain_cause = None
                    manager._store_condition.notify_all()

    def await_retire_drain(self, until=None):
        """Hold a new borrow or release pin while a settlement drains the current ones (design D15).

        ``until``, a ``time.monotonic`` instant, ends the wait first; then False, while the
        drain lasts. The caller holds the manager lock, which the wait releases.
        """
        condition = self.manager._store_condition
        while ((end := self._retire_drain_until) is not None
               and (left := end - time.monotonic()) > 0):
            if until is not None and (left := min(left, until - time.monotonic())) <= 0:
                return False
            condition.wait(min(0.05, left))
        return True

    def drain_refusal(self):
        """The refusal of a read that ``await_retire_drain`` held until its deadline, naming what the drain makes
        way for. The caller still holds the manager lock, so the drain it waited on is the one named."""
        return connection.settling_busy(self._retire_drain_cause or connection.TAKEOVER_SETTLEMENT)

    def _refusal(self):
        if self._served_finish is not None:
            from . import served_import

            # The served import's own finish readmits writes; a takeover recorded meanwhile is not the cause.
            # Busy keeps a caller's retry; the text names the finish, which a tick or the operation ends.
            error = connection.CollectionStoreError("COLLECTION_STORE_BUSY", served_import.finishing_wait())
            error.lead = served_import.FINISHING_LEAD  # an agent reads it first, not the generic busy sentence
            return error
        if self._takeover is not None:
            return self._takeover.error()
        return connection.CollectionStoreError(
            "COLLECTION_STORE_LEASE_REQUIRED", "trusted preview admission is unavailable"
        )

    def reporting_ready(self, token):
        return ((not self._bootstrap or (self._admitted_token is not None and self._admitted_token == token))
                and self._authority_check())

    def report_head(self, token):
        return self.sample_head() if self.reporting_ready(token) else None

    def sample_head(self):
        """Read identity and committed tail in one fresh calling-thread snapshot."""
        from ..writer_lease import CollectionStoreHead

        if self.path != connection.store_path(self.root).resolve():
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_VAULT_MISMATCH", "the live store placement changed"
            )
        # A store an earlier release wrote keeps its head where this reads it; its writer
        # migrates the schema once this head lets the lease manager acquire for the store.
        with connection.head_reader(self.path, self.reader_pool()) as reader:
            reader.execute("BEGIN")
            metadata = legacy_originals.metadata(reader)
            head = CollectionStoreHead(
                metadata[schema.META_STORE_ID], metadata[schema.META_INSTANCE_ID],
                int(metadata[schema.META_COMMIT_SEQ]), metadata.get(schema.META_STORE_HEAD_HASH),
            )
            tail = reader.execute(
                "SELECT commit_seq,store_head_hash FROM txns ORDER BY commit_seq DESC LIMIT 1"
            ).fetchone()
            if (tail or (0, None)) != (head.commit_seq, head.head_hash):
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_HEAD_INVALID", "committed metadata and tail disagree"
                )
        if self._identity is not None and self._identity != (head.store_id, head.instance_id):
            self._accept_descendant(head, json.loads(metadata[schema.META_LINEAGE]))
        return head

    def _accept_descendant(self, head, lineage):
        """Take the identity an owner adopt-local continued this store under, applied elsewhere.

        The CLI, or the route while this service's lease was idle-released, may continue
        the store as a new instance. It is accepted only with the same store id, a lineage
        that descends from the cached instance and the coordinator recording the new
        instance; custody is then re-verified. Anything else refuses IDENTITY_CHANGED.
        """
        refused = connection.CollectionStoreError(
            "COLLECTION_STORE_IDENTITY_CHANGED", "the enrolled store identity changed"
        )
        store_id, ancestor = self._identity
        parents = {entry["instance_id"]: entry["adopted_from"] for entry in lineage}
        found, seen = head.instance_id, set()
        while found is not None and found != ancestor and found not in seen:
            seen.add(found)
            found = parents.get(found)
        if head.store_id != store_id or found != ancestor or not self.manager.config.enabled:
            raise refused
        recorded = self.manager.client.status().collection_store_head
        if recorded is None or (recorded.store_id, recorded.instance_id) != (head.store_id, head.instance_id):
            raise refused
        if self._session is not None and not self._session.verify_custody():
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_CUSTODY_UNVERIFIED", "single-host custody no longer verifies"
            )
        self._identity = (head.store_id, head.instance_id)

    def _admit(self, token, *, reads=False):
        if self.manager.config.enabled:
            self.manager.validate_fencing_token(token)
        if not self.reporting_ready(token):
            refused = self._refused
            if reads and refused is not None and refused.token == token:
                # A settlement refusal admits no reads (``takeover.Refused``): it reaches every
                # read of this token, on either route, until a recheck settles again.
                raise refused.error()
            if not (reads and self._takeover_admits_reads(token) and self.path.exists()):
                raise self._refusal()
        self.sample_head()

    def _takeover_admits_reads(self, token):
        """Whether the pending takeover lets reads of the unadmitted local copy go on for ``token``.

        Not while the store's migration fails, so the refusal names the failure and its retry and
        reads never repeat the attempt, nor while a settlement refusal stands for the token.
        """
        from .takeover import SCHEMA_PENDING

        pending, refused = self._takeover, self._refused
        if refused is not None and refused.token == token:
            return False
        # A served import's committed collections stay unrouted until its finish, so the local copy reads as before.
        return self._served_finish is not None or (pending is not None and pending.code != SCHEMA_PENDING)

    def takeover_without_recheck(self, token):
        """This token's pending takeover while it needs no recheck, else None (design D5).

        ``admission._resolve`` answers it as it stands, and reads go on beside its writer, so a
        check added here reaches both.
        """
        pending = self._takeover
        if pending is not None and pending.token == token and not pending.due(self.root):
            return pending
        return None

    def reads_pending_takeover(self, token):
        """Whether a read goes on beside this token's writer with no recheck first (design D5).

        True while the token's takeover admits reads and needs no recheck. Otherwise the store
        thread's checkout rechecks the takeover, or raises the refusal, before the read goes on.
        """
        return (self._takeover_admits_reads(token)
                and (self._served_finish is not None or self.takeover_without_recheck(token) is not None))

    def _record_schema(self, token, version, **authority):
        """Record what a store at ``version`` requires, around this runtime's migration of an earlier store."""
        from .. import state_migration

        state_migration.record_collection_store_schema(
            self.root, version=version, authority_check=lambda: self._authority(token, **authority))

    def _authority(self, token, *, progress=False, reads=False):
        if progress:
            self.manager._renew_collection_store(token, due_only=True)
        self._admit(token, reads=reads)
        if self.manager._mutation_coordinator_for(self.root).current_thread_holds_boundary():
            return True
        from ..vault_store import derivation

        # Derived rows, and the WAL checkpoint, follow committed pages without the vault boundary
        # (``vault_store.derivation``): the writer stays on its owner thread, ``_admit`` still checks
        # the fencing token, a canonical commit refuses in this scope, and a handoff stops it here.
        return derivation.in_scope(self.root) and not self.manager._store_handoff

    @contextmanager
    def source_metadata_writer(self, handle):
        """Keep canonical metadata authority and commit accounting outside request checkouts."""
        from .writer import CollectionWriter

        boundary = self.manager._mutation_coordinator_for(self.root)
        if not boundary.current_thread_holds_boundary() or boundary.current_thread_borrows_boundary():
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_BOUNDARY_REQUIRED", "Source metadata requires the actual writer boundary")
        if handle.connection.in_transaction:
            raise connection.CollectionStoreError("COLLECTION_STORE_BUSY", "Source metadata requires idle SQL")
        with self.manager._lock:
            if (self._handle is not handle or self._writer_token != self.manager._fencing_token
                    or self.manager._store_borrowers):
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_BUSY", "Source metadata requires the current unborrowed writer")
        handle.require_write_authority()
        before = handle.connection.total_changes
        try:
            yield CollectionWriter(self.root, handle)
        finally:
            if not handle._closed and handle.connection.total_changes != before:
                self._note_commit()

    @contextmanager
    def checkout(self):
        from ..cli_ops import OpError
        from . import capability

        capability.require_not_disabled(self.root)
        if (self._bootstrap and not self.reporting_ready(self.manager._fencing_token)
                and self._served_finish is None):
            # A served import's finish settles admission itself: resolving here would record its pending
            # intent as a takeover that outlives the finish (`served_import`).
            if self._resolver is None:
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_LEASE_REQUIRED", "isolated recovery has not admitted this token"
                )
            # Takeover/adoption, rechecked every 10 s or on replica change; an unresolved
            # takeover leaves reads of the local copy, and never closes a borrowed handle.
            self._resolver()
        with self.manager._collection_store_checkout():
            # A rollback between the first check and borrowing must also refuse this checkout.
            capability.require_not_disabled(self.root)
            with self.manager._lock:
                token = self.manager._fencing_token
            if token is not None:
                try:
                    # Admission checks coordinator expiry and revocation without renewing write activity.
                    self._admit(token, reads=True)
                except OpError as error:
                    if error.code != "WRITER_FENCED":
                        raise
                    token = None
            if token is None:
                # Reacquire only before lending the handle; in-flight authority checks never reacquire.
                token = self.manager.ensure_writer(cause="read").fencing_token
                self._admit(token, reads=True)
            if self._handle is None or self._writer_token != token:
                with self.manager.consistency_guard(self.root, operation="collection_store_open"):
                    with self.manager._lock:
                        if self._handle is not None and self._writer_token != token:
                            if (self.manager._store_borrowers != {threading.get_ident(): 1}
                                    or not self._retire_handle()):
                                raise connection.CollectionStoreError(
                                    "COLLECTION_STORE_BUSY", "the stale writer is still borrowed"
                                )
                        if self._handle is None:
                            self.sample_head()
                            # Opening may serve reads of an unadmitted copy; transactions never.
                            # It migrates a copy an earlier release wrote, after recording the
                            # new schema's IDs as admission's writer does, so reads continue. That
                            # can precede a refusal of the pending takeover; the launcher's store
                            # schema check refuses an earlier release afterwards, as after any migration.
                            opening = [True]
                            self._handle = connection.open_writer(
                                self.path, lease_check=lambda: self._authority(
                                    token, reads=opening[0]),
                                schema_guard=lambda version: self._record_schema(
                                    token, version, reads=True),
                            )
                            opening[0] = False
                            # The store thread checkpoints after its drains (``StoreServer._checkpoint``),
                            # so a commit under the vault boundary never copies the WAL in its COMMIT.
                            # The first write after a reset cuts the file back to the frame limit, so a
                            # peak that a reader caused does not stay on disk for good.
                            for pragma in ("wal_autocheckpoint=0", f"journal_size_limit={wal_limit_bytes()}"):
                                self._handle.connection.execute(f"PRAGMA {pragma}")
                            self._writer_token = token
            handle, changed = self._handle, False
            before = handle.connection.total_changes
            try:
                with borrowed_writer(self.root, handle, self.manager) as writer:
                    try:
                        yield writer
                    finally:
                        # Read while still a borrower: the handle cannot be retired yet, unless
                        # this borrower lent the store to its producer (``StoreServer.lent``).
                        changed = not handle._closed and handle.connection.total_changes != before
            finally:
                if changed:
                    self._note_commit()

    @contextmanager
    def _publication_writer(self, token, *, borrow_cached=False):
        """This store's writer for a publication step; the caller holds the boundary."""
        if not self._authority(token, progress=True):
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_LEASE_REQUIRED", "publication authority is unavailable"
            )
        if self._publication_custody is not None and not self._publication_custody(token):
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_CUSTODY_UNVERIFIED", "single-host custody no longer verifies; nothing was published"
            )
        handle = self._handle if borrow_cached else None
        if (handle is not None and not handle._closed and handle.path == self.path
                and self._writer_token == token):
            with self.manager._lock:
                # A step that keeps the lease (a publication window or an export flush) holds the handoff and
                # drains borrowers and mutations first. A move of the lease retires the writer instead.
                exclusive = (self.manager._store_handoff and not self.manager._store_lease_moving
                             and not self.manager._store_borrowers and not self.manager._active_mutations)
            if not exclusive or handle.connection.in_transaction or handle.core.in_transaction():
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_BUSY", "the cached writer is not idle inside a publication window"
                )
            # A3: exclusive publication borrows the same connection, retaining its change witness and warm cache.
            owner, reusable = handle._owner_thread, False
            handle._owner_thread = threading.get_ident()
            try:
                yield handle
                reusable = not (handle._closed or handle.connection.in_transaction or handle.core.in_transaction())
                if not reusable:
                    raise connection.CollectionStoreError(
                        "COLLECTION_STORE_BUSY", "the publication writer did not return idle"
                    )
            finally:
                try:
                    if not reusable:
                        self._handle = self._writer_token = None
                        handle.close()
                finally:
                    handle._owner_thread = owner
            return
        with save_door.window(self.root):
            if not self._retire_handle():
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_BUSY", "the retired writer still has a transaction"
                )
            with connection.open_writer(
                    self.path, lease_check=lambda: self._authority(token, progress=True),
                    schema_guard=lambda version: self._record_schema(token, version, progress=True)) as writer:
                yield writer

    def _store_thread_server(self):
        """The store server whose thread serves this runtime, unless the caller is that thread, else None."""
        with _SERVERS_LOCK:
            server = next((server for server in _SERVERS.values() if server.runtime is self), None)
        return None if server is None or server.thread is threading.current_thread() else server

    def publish(self, token, *, deadline, stage_new=True):
        """Coalesced publication (A9): verify outside exclusion and revalidate before effects.

        Each boundary step is brief and runs between two turns of the store thread, which it
        holds meanwhile (`StoreServer.publication_turn`). Each resumed step first
        renews the lease with the coordinator, so a host that lost it while copying
        abandons the swap. Returns the published head (possibly older than the live one),
        or None when the store or another publication is busy, or a verification-only attempt needs a retry.
        """
        from ..cli_ops import OpError
        from ..writer_lease import CollectionStoreHead

        manager = self.manager
        resumed = False

        @contextmanager
        def step(patience, cancelled):
            nonlocal resumed
            # Not on the first step, which the tick has just authorised: renewing there would cost one coordinator
            # round trip and head read per tick attempt.
            if resumed:
                try:
                    manager._renew_collection_store(token)
                except OpError as error:
                    raise connection.CollectionStoreError(
                        "COLLECTION_STORE_LEASE_REQUIRED", "the writer lease was lost during the copy"
                    ) from error
            resumed = True
            server = self._store_thread_server()
            with (nullcontext() if server is None
                  else server.publication_turn(until=deadline, cancelled=cancelled or (lambda: False))):
                with manager._store_publication_window(
                        token, patience=patience, cancelled=cancelled,
                        waits_on_store=None if server is None else server.waits_for_thread):
                    with self._publication_writer(token, borrow_cached=True) as writer:
                        yield writer, lambda: self._authority(token, progress=True)

        try:
            result = replica.publish_replica_concurrently(
                self.root, step=step, deadline=deadline, patience=manager._mutation_timeout_seconds,
                cancelled=lambda: (manager._fencing_token != token or manager._store_closed
                                   or manager._store_release_waiting > 0),
                copy_ended=lambda: manager.store_copies_ended,
                # Asks the coordinator, so this copy never removes its stage after the lease is lost.
                lease=lambda: manager.validate_fencing_token(token),
                stage_new=stage_new,
                swap_retry=(WATCH_SECONDS, PUBLISH_INTERVAL_SECONDS),
            )
        except connection.CollectionStoreError as error:
            # A step that held the gate and could not drain raises on, so the publisher backs off before gating again.
            if error.code == "COLLECTION_STORE_BUSY" and not getattr(error, "gate_held", False):
                return None
            raise
        # Another publication in this process ends soon, and a pending create or pack install waits for the next copy.
        if result.running or not stage_new and result.status == "retry_pending":
            return None
        if result.status == "held":
            raise connection.CollectionStoreError(replica.HELD_CODE, result.reason)
        if result.status != "published":
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_FLUSH_PENDING", result.reason or result.status
            )
        head = self.sample_head()
        return CollectionStoreHead(head.store_id, head.instance_id, result.commit_seq, result.head_hash)

    def _drain_views(self, handle, *, deadline, cancelled=None):
        """Install the views that committed changes left pending, before a handoff or a stop (design §5).

        It publishes what the serving store thread would, under the release that lets that
        thread publish, through the same reconcile. Its writer is fresh, so it runs no census: an
        item view missing from a path its bytes may have reached waits for the next holder's census.
        Half of the time left sets a cooperative cutoff for starting optional work; in-flight
        filesystem calls and required finalization still finish. Unfinished views stay pending
        for the next holder's startup pass.
        """
        from . import capability

        if not capability.views_published(self.root):
            return
        from ..governance import principal
        from .writer import CollectionWriter

        now = time.monotonic()
        deadline = now + max(0.0, deadline - now) * DRAIN_SHARE

        def stopped():
            return time.monotonic() >= deadline or (cancelled is not None and cancelled())

        from . import views

        try:
            with principal.library_scope():
                views.drain_pending(
                    CollectionWriter(self.root, handle), limit=VIEW_BATCH_PATHS, stop=stopped,
                    missing_ready=(lambda cid: False) if capability.collection_views_enabled(self.root) else None,
                )
        except Exception:  # noqa: BLE001 - the next holder's startup pass installs what is left
            logger.warning("pending collection views were not installed before the handoff", exc_info=True)

    def _derive_pending(self, handle, *, deadline, cancelled=None):
        """Derive the rows that committed pages still owe, before a handoff or a stop (``vault_store.derivation``).

        The store thread cannot: the handoff refuses its checkouts. This flush holds the vault boundary,
        so no writer waits on the drain, and the published replica carries the rows. It takes a share of
        the time left, at most ``STOP_DERIVATION_SECONDS``; the next holder's start derives the rest.
        """
        from ..governance import policy, principal
        from ..vault_store import derivation
        from ..vault_store import mode as store_mode
        from .writer import CollectionWriter

        if cancelled is not None and cancelled():
            return
        now = time.monotonic()
        try:
            if not store_mode.store_mode_for_reads(self.root):
                return
            with (principal.library_scope(), state_paths.outside_resolution_scope(),
                  policy.outside_request_policy_snapshot()):
                derivation.drain(self.root, CollectionWriter(self.root, handle), stopping=True, deadline=min(
                    now + STOP_DERIVATION_SECONDS, now + max(0.0, deadline - now) * DRAIN_SHARE))
        except Exception:  # noqa: BLE001 - the intents stay queued, and the next holder's start derives them
            logger.warning("the derived rows of the vault store did not advance before the handoff",
                           exc_info=True)

    def flush(self, token, *, deadline, cancelled=None, drain_views=True, keep_lease=False):
        """Called only after admission stops, drainage and boundary acquisition.

        ``keep_lease`` is the export flush: it borrows the cached writer, as a publication step does, and retires
        nothing. A move of the lease retires the writer, because the lease leaves the process.
        """
        from ..vault_store import marker as vault_marker

        with self._publication_writer(token, borrow_cached=keep_lease) as writer:
            self._derive_pending(writer, deadline=deadline, cancelled=cancelled)
            if drain_views:
                self._drain_views(writer, deadline=deadline, cancelled=cancelled)
            result = replica.publish_replica(
                self.root, writer, authority_check=lambda: self._authority(token, progress=True),
                deadline=deadline, cancelled=cancelled,
                # Store mode changes no collection head: only this flag copies the replica's marker.
                force=vault_marker.replica_stale(self.root, writer.connection),
            )
            if result.status != "published":
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_FLUSH_PENDING", result.reason or result.status
                )
            head = self.sample_head()
            if (head.commit_seq, head.head_hash) != (result.commit_seq, result.head_hash):
                raise connection.CollectionStoreError(
                    "COLLECTION_STORE_FLUSH_PENDING", "publication did not reach the committed head"
                )
            # Every orderly boundary also leaves the store file alone holding this head. A
            # reader mid-transaction can hold that back; the replica already carries the head,
            # so the flush stands and the WAL keeps the commits.
            if not writer.checkpoint():
                logger.warning("collection store WAL checkpoint was held back by an open reader")
            return head


# --- the service's store thread (S1) ----------------------------------------------------

#: The facades whose collection selectors the vault's marker can route to the store.
_STORE_COMMANDS = frozenset({"record_memory", "plan_memory"})
#: The commands that carry a curation or episode Records step, or structured-files maintenance. They go
#: to the store thread only when a step they run or seal, or the maintenance, writes a collection the
#: marker routes to the store (``route``).
# nosemgrep: ep-word-set -- the two command names the command registry fixes for curation steps.
_CURATION_COMMANDS = frozenset({"maintain_memory", "episode_memory"})
#: The domain pack command. One request creates and revises collections and writes skill pages.
# nosemgrep: ep-word-set -- the one command name the command registry fixes for pack operations.
_PACK_COMMANDS = frozenset({"manage_packs"})
#: How long the idle store thread waits for a request before it looks for import jobs again.
IMPORT_IDLE_SECONDS = 1.0
#: How long it leaves running jobs that advanced nothing (blocked or refused) alone.
IMPORT_RETRY_SECONDS = 30.0
#: A non-routine pending create's failed resume waits IMPORT_RETRY_SECONDS, doubled after each further failure up
#: to this. Each such resume holds the vault boundary until its copy's deadline; back to back, saves would never
#: get it. It also caps that deadline, which doubles from the request's own the same way. A routine create holds
#: the boundary only to cut over, so it never backs off or lengthens a deadline this way (``_cut_over``).
CREATE_RETRY_CAP_SECONDS = 8 * IMPORT_RETRY_SECONDS
#: First retry of a missing derived source; repeated stops back off to IMPORT_RETRY_SECONDS.
DERIVED_RETRY_SECONDS = 2.0
#: How long the idle scope-set tick waits before it reads the epoch again. A policy-document edit or a change of
#: the connector requirement moves the epoch with no write to the store, and an edit of the access file never moves
#: it. A write wakes every tick; the read costs a policy load and a file read.
SCOPES_IDLE_SECONDS = 30.0
#: Rows per derived backfill batch; each tick runs one batch for one building collection.
BACKFILL_BATCH_ROWS = 128
#: Paths per pending-view publication window: one collection's summary pages at their bounds.
VIEW_BATCH_PATHS = 16
#: Longest run of edit-back windows in one checkout: it bounds how long that checkout's admission
#: is reused and how long a publication waits for an idle instant.
VIEW_SLICE_SECONDS = 0.05
#: The longest a history proof step runs before it looks at the queue again, and the rest after a whole pass. A start
#: proves each history once; the later passes only find a proof that a schema change dropped.
PROOF_SLICE_SECONDS = 0.25
PROOF_REST_SECONDS = 900.0
#: Quiet a tick needs before it starts. A call in flight already shuts the gate (its foreground mark,
#: then ``_served_at``), so the gap only parts back-to-back calls; it stays under a 50 ms client poll.
FOREGROUND_GRACE_SECONDS = 0.02
#: Under continuous demand a tick with work due still runs every 2 s, so due edit-back keeps bounded turns.
MAINTENANCE_DEFER_SECONDS = 2.0
#: Ticks whose turn after a request is one bounded step that holds no boundary across requests
#: (`StoreServer._turn_after_request`).
# nosemgrep: ep-word-set -- the names of this module's own tick table (`StoreServer._ticks`), a closed code set.
_BOUNDED_TURN_TICKS = frozenset({"import", "derived"})
#: The longest a registry re-derive batch stands aside for saves that wait in the write intake: a pass of 1,000
#: batches still ends in about 85 minutes on a vault that never stops saving.
REGISTRY_YIELD_SECONDS = 5.0
#: A views tick with no view work due only checks history pages' release inputs; under continuous
#: demand that check runs this often, which keeps its cost off most reads and still bounds its delay.
VIEWS_POLL_DEFER_SECONDS = 10.0
#: How long a views window runs before a queued request may end it between rows. Without it a request
#: that lands between the gate and the window's first row stops the window with no row done, and under a
#: steady request stream a tick then publishes only once per starvation bound (`MAINTENANCE_DEFER_SECONDS`
#: or `VIEWS_POLL_DEFER_SECONDS`). This much always runs, so each tick that starts moves, and a request
#: waits at most this long for a window.
VIEWS_WINDOW_MIN_SECONDS = 0.25
#: The same for the passes over a collection's history in a starved views tick, which nothing else ends early. Below
#: the wait a save gives the store thread before it is queued (`write_intake`), and above one batch of a walk.
STARVED_WALK_SECONDS = 1.0
# Bound watcher metadata independently of collection size; overflow requests a later census.
_VIEW_CHANGE_CAPACITY = 1024
#: How often it retries a vault whose store it could not open.
OPEN_RETRY_SECONDS = 30.0
#: How long a clean stop, or another handoff, derives the rows that committed pages still owe; the next
#: holder's start derives the rest.
STOP_DERIVATION_SECONDS = 10.0
#: The 4 KiB WAL pages after which the store thread copies the WAL into the store, as SQLite's own
#: default autocheckpoint would; the runtime writer turns that off so no COMMIT under the boundary does it.
#: It is also the limit on the frames that a reader on an older snapshot may keep in the WAL before the
#: store thread tries to empty it (``StoreServer._checkpoint``), and the size that a reset cuts the file to.
CHECKPOINT_WAL_PAGES = 1000
WAL_PAGE_BYTES = 4096


def wal_limit_bytes() -> int:
    """The WAL size at which the store thread looks at it, and the size that a reset cuts the file to."""
    return CHECKPOINT_WAL_PAGES * WAL_PAGE_BYTES


#: How soon the store thread retries an owed WAL truncation, and how often it renews its record of
#: frames it could not copy (``vault_store.wal_record``).
WAL_RETRY_SECONDS = 1.0
WAL_RECORD_SECONDS = 30.0
#: How that record names a read beside the store thread, whose work can keep its snapshot for as long as it runs.
#: ``@`` and the asking site (``_call_site``) follow it.
READ_BESIDE_HOLDER = "a read beside the store thread"
_SERVERS: dict[Path, StoreServer] = {}
_SERVED: dict[Path, object] = {}  # vault root -> the lease manager of the service serving it
_SERVERS_LOCK = threading.Lock()


def serve(vault_root, manager):
    """Serve a vault's collection store from this service, through its own store thread.

    Called at service startup and standby promotion. A vault that routes nothing to a
    store starts its thread at its first store-routed request instead.
    """
    from . import ownership

    root = Path(vault_root).resolve()
    with _SERVERS_LOCK:
        _SERVED[root] = manager
    if not ownership.file_only(root):
        _server(root)


class Routed(NamedTuple):
    """The store thread a request runs on (None for file collections) and the ownership proof that chose it, if any."""

    server: StoreServer | None
    proof: object = None
    store_mode_write: bool = False
    sql_profile: str | None = None


def route(command, vault_root, arguments, *, write=False):
    """The store thread a request must run on, or None when file collections answer it; see ``route_with_proof``."""
    return route_with_proof(command, vault_root, arguments, write=write).server


def records_snapshot_exit(proof, vault_root, arguments):
    """Why a flat Records query's body would leave the detached snapshot, from the routing proof; None when unknown.

    The read applies it after the snapshot's own checks (``StoreServer.read_beside``'s ``records_exit``). A manifest
    that changed after ``proof`` is still caught by the body, which raises the same exit.
    """
    from ..collection_profiles import RECORDS_PROFILE
    from ..record_formats import records_snapshot_exit as exit_for

    entry = None if proof is None else proof.selected(vault_root, arguments.get("collection"))
    link_fields = None if entry is None else proof.records_link_fields(entry["collection_id"])
    return None if link_fields is None else exit_for(RECORDS_PROFILE.name, link_fields, arguments)


def route_with_proof(command, vault_root, arguments, *, write=False):
    """The store thread a request must run on, or None when file collections answer it, with the proof.

    A selector the vault's marker routes to the store, a NEW summary collection's create (or an append that
    starts one from its row, ``automatic_collection.creates_from_row``),
    Records discovery, governed SQL, a Planning progress review, and a curation or episode command that runs
    a Records step or structured-files maintenance on a store collection all use the service's store;
    a caller that bound its own writer keeps it. Without that service a routed selector
    refuses (C never falls back to its views), a summary create on a vault with no store
    refuses as the owner's enrolment step, and the inventory names C as unreadable.

    ``write`` says the request is not read-only. A write to a store-mode vault commits its pages
    through the store, which only the store thread holds, so every such write runs there, and
    without the service it refuses.
    """
    from .. import automatic_collection
    from .preview import bound_writer

    root = Path(vault_root).resolve()
    if bound_writer(root) is not None:
        return Routed(None)
    if write:
        from ..vault_store import mode as store_mode

        if store_mode.store_mode_active(root):
            return Routed(_store_mode_server(root), store_mode_write=True)
    if command in _PACK_COMMANDS and arguments.get("action") != "list":
        return _pack_route(root)
    if command in _CURATION_COMMANDS:
        return Routed(_curation_route(command, root, arguments))
    # This closed review mode can read store Records through file Planning or discover both profiles.
    progress_review = command == "review_memory" and arguments.get("mode") == "plan-progress"
    if command not in _STORE_COMMANDS and not progress_review:
        return Routed(None)
    if command == "record_memory" and arguments.get("action") == "find_title":
        # This read certifies its own bounded canonical catalogue on the store thread.
        from . import connection

        return Routed(_server(root) if connection.store_path(root).is_file() else None)
    from . import ownership

    selector = arguments.get("collection", arguments.get("manifest_path"))
    sql_query = selector is None and command == "record_memory" and arguments.get("action") == "query"
    if sql_query:
        from ..query_engine import governed_sql, validation

        # The facade can refuse unavailable SQL without consulting the coordinator or waiting for the store.
        if not validation.sql_requested(arguments.get("query")) or governed_sql.availability_error() is not None:
            return Routed(None)
    with call_spans.span("store.route_proof"):
        proof = ownership.current(root)
    summary = arguments.get("action") == "create" and summary_create(root, arguments)
    # A call that may create its collection keeps its title (`titled_arguments`), so a vault with a store runs it
    # where `summary` runs: its collection is new, or the facade resolves the title there to the one that exists.
    # Without a store the new collection is a file collection, created in process.
    from_row = proof.marker is not None and automatic_collection.creates_from_row(
        arguments.get("action"), selector, arguments.get("new_collection"))
    # The store checks what only it can see, such as the target of a reference, so a new store collection's manifest is
    # validated where its create runs. Without that service it is validated in process, as before.
    new_manifest = (proof.marker is not None and arguments.get("action") == "validate"
                    and arguments.get("collection") is None and summary_create(root, arguments))
    if proof.marker is not None or summary:
        # Only a vault with a store, or a summary create that may enrol one, pays for the store libraries.
        from . import connection

        with call_spans.span("store.load_libraries"):
            connection.load_store_libraries()
    if summary:
        if proof.marker is None:
            refuse_unserved_create(root, None)
    elif sql_query:
        from ..query_engine.route import request_profile

        return (Routed(_server(root), proof, sql_profile=request_profile(arguments["query"]))
                if proof.marker is not None else Routed(None))
    elif progress_review or selector is None and (
        arguments.get("action") == "inspect"
        or (command == "record_memory" and arguments.get("action") in {"describe", "import"})
    ):
        # Inventory and composite review need the writer for every collection they select; an import preview without a
        # collection needs it to search every collection for the file's ids and to draft the one to create.
        server = None if proof.marker is None else _server(root)
        if server is not None and command == "record_memory" and arguments.get("action") == "import":
            # Only the store imports, so while it opens an import waits for it as a collection's call does, and then
            # refuses with the reason it is not open: in process it would hear that no store serves this vault.
            return Routed(server, proof)
        if server is not None and server.runtime is None:
            # Right after a start the store is still opening. In process the inventory would find no store collection,
            # so it waits out the first open within the read's deadline, as a title lookup does. A store that still is
            # not open falls back to process, which lists its collections as unavailable and says whether it is
            # still opening or why it could not open (`preview.unserved_notice`).
            server.await_open()
        return Routed(server, proof) if server is not None and server.runtime is not None else Routed(None)
    elif selector is None or (
        proof.selected(root, selector) is None and not _creating(root, selector) and not from_row and not new_manifest
    ):
        return Routed(None)
    server = _server(root)
    if server is None and not summary:
        # Collection resolution decides visibility before reporting an unavailable store. A call that may create
        # gets the same refusal there, in process, once its collection proves to be new.
        return Routed(None)
    if server is None:
        refuse_unserved_create(root, proof.marker)
    return Routed(server, proof)


def titled_arguments(command, vault_root, arguments, *, write=False):
    """`arguments` with a collection title replaced by the manifest path of the collection it names.

    A title is no path, UUID or reference, so `route` cannot tell whether the store owns the
    collection, and the facade resolves it without the store's collections. This resolves it with the
    one resolver the facade uses (``collection_refs.resolve_collection``), over both kinds, on the
    caller's thread over the store's last commit (``StoreServer.read_beside``, the snapshot route: it takes
    no checkout), which queues on the store thread only where that read does. So a title waits on neither
    a running batch nor a handoff that keeps the lease, as every snapshot read. While the store is not
    open, or after the owner's rollback disabled it, file collections answer here. A title that a visible store collection may carry queues as
    that manifest path would where no file collection carries it, and the store thread answers it
    once open or refuses it as it refuses the path. While the store is not open, a `write` queues so
    even where a file collection carries the title, because the open store may call it ambiguous. A
    vault with no store, a process that serves no store, a title that names no visible
    collection, and a call that may create its collection (``creates_from_row``) leave `arguments` as they are,
    and the facade answers. The store's answer that a title names no visible collection stands only while the
    collections are the ones it was looked up under (``proven_look_up``).
    """
    from .. import automatic_collection, collection_refs
    from ..cli_ops import OpError
    from ..collection_profiles import PROFILES
    from . import capability

    if command == "record_memory" and arguments.get("action") == "find_title":
        return arguments  # The native catalogue resolves this read's optional collection selector.
    selector = arguments.get("collection")
    profile = next((profile.name for profile in PROFILES.values() if profile.tool == command), None)
    if profile is None or not isinstance(selector, str) or collection_refs.names_a_manifest(selector.strip()):
        return arguments
    if automatic_collection.creates_from_row(arguments.get("action"), selector, arguments.get("new_collection")):
        # Such a call may create its collection, so it names it by title until it runs and the facade resolves it.
        # Swapping in the path of a collection that an earlier attempt created would change the call's identity,
        # and the retry of that attempt would be refused as a reused idempotency key instead of replayed.
        return arguments
    root = Path(vault_root).resolve()
    served = _unbound_server(root)
    if served is None:
        return arguments
    server, proof = served

    def resolve(unserved=None, certain=False):
        return collection_refs.resolve_collection(root, selector, profile=profile, unserved=unserved,
                                                  certain=certain)

    title_preflight = (selector, profile, command, arguments)
    opened = server.runtime is not None

    def proven_look_up():
        """The look-up, once more where the collections changed between its routing proof and its snapshot.

        The proof hides a collection whose create or import it saw unfinished, and one it never saw. Where that work
        finished before the snapshot began, the title names nothing here, though its collection answers. A match needs
        no such check: the request it routes proves its own binding.
        """
        from . import ownership

        routed = proof
        for _again in (False, True):
            path = server.read_beside(resolve, initial=routed, progress=False, borrow=False,
                                      title_preflight=title_preflight, slot=not write)
            if path != selector:
                return path
            current = ownership.fresh_proof(root)
            if current.binding == routed.binding:
                return path
            routed = current
        raise connection.release_changed("the collections changed again while this title was looked up")

    def look_up():
        try:
            return proven_look_up()
        except OpError as error:
            if not write or error.details.get("status") != "retryable":
                raise
            # The lookup's retryable refusals speak for a read; this one stopped a write.
            running = isinstance(error, collection_refs.CreateRunning)
            raise (collection_refs.CreateRunning if running else OpError)(
                error.code,
                "Evermatter could not look up the collection by its title before this change, "
                "so nothing was changed.",
                "Send the same change again shortly, or name the collection by its path or id.",
                details={**error.details, "title_lookup": error.message},
            ) from None

    if opened and not capability.records_summary_disabled(root):
        path = look_up()
    else:
        # A rolled-back store refuses every store collection until the owner restores it, so there a
        # file collection is the only one a write by title can reach, even while the store opens.
        certain = write and not opened and not capability.records_summary_disabled(root)
        def resolve_once_open():
            # A title that a store collection may carry waits out the store's opening within the read's deadline,
            # then reads beside the thread, and is refused here when the store is not open: it never queues.
            capability.require_not_disabled(root)
            if not server.await_open():
                raise server.unserved()
            return look_up()

        path = resolve(unserved=resolve_once_open, certain=certain)
    return arguments if path == selector else {**arguments, "collection": path}


def _unbound_server(root):
    """The store thread serving ``root`` and its ownership proof, for a call that no request binds to the store.

    None where a request already binds the store, where the store owns nothing in the vault, or where this
    process serves no store for it: there a call reads files alone.
    """
    from . import ownership
    from .preview import bound_writer

    if bound_writer(root) is not None:
        return None
    proof = ownership.current(root)
    server = None if proof.marker is None else _server(root)
    if server is None:
        return None
    connection.load_store_libraries()
    return server, proof


def writer_admitted(vault_root):
    """Whether this process serves the vault's store with an admitted writer that a read can borrow now.

    A cheap check for the request path: it opens nothing and never waits on the store thread.
    """
    with _SERVERS_LOCK:
        server = _SERVERS.get(Path(vault_root).resolve())
    if server is None or server.runtime is None:
        return False
    with server.manager._lock:
        token = server.manager._fencing_token
    handle = server.runtime._handle
    return token is not None and handle is not None and not handle._closed and server.runtime._writer_token == token


def read_served(vault_root, work, *, queue=False):
    """Run read-only ``work`` over the store this process serves for the vault, from a thread no request binds.

    A background pass, such as the service's activation index build, otherwise reads every store
    collection as unserved and leaves it out. The work reads one snapshot of the store's last commit
    beside the store thread (``StoreServer.read_beside``), so keep it short: a create, a publication and
    a takeover wait for it, and it never parks for requests (``foreground_priority.borrowing``). By default it never
    queues on the store thread: where no admitted writer is open, as while the store opens or after
    it released its lease when idle, it is refused as busy (`COLLECTION_STORE_BUSY`). Work that this
    process owes to its own commits, such as a round of the due-state projection queue, passes
    ``queue`` True: there a read with no admitted writer sends one empty admission unit to the store
    thread, whose checkout opens a writer, and ``work`` then reads beside that writer on the caller's
    thread. A call that a request already binds, a vault whose store owns nothing, a process that
    serves no store for it and a rolled-back store run ``work`` as it is. Inside a ``WholePass`` the read
    waits for a store that refuses it.
    """
    from . import capability
    from .preview import bound_writer

    root = Path(vault_root).resolve()

    def read(work=work):
        served = _unbound_server(root)
        if served is None or capability.records_summary_disabled(root):
            return work()
        server, proof = served

        def borrowed():
            with foreground_priority.borrowing():
                return work()

        return server.read_beside(borrowed, initial=proof, progress=False, queue=queue)

    whole = getattr(_PASSES, "whole", None)
    return read() if whole is None or bound_writer(root) is not None else whole.read(read, work)


#: How long a read of a ``WholePass`` waits for a store that refuses it. A handoff, a publication or a takeover ends
#: well inside it. When it runs out, the pass is refused and starts again from nothing, so its cost is one pass.
PASS_WAIT_SECONDS = 60.0
PASS_RETRY_SECONDS = 1.0


class WholePass:
    """A pass that reads the store in slices, and whose result replaces what a whole earlier pass published.

    Such a pass must not take a store that is busy for a collection that is empty or unreadable. Each ``read_served``
    inside ``reading`` waits for the store, up to ``PASS_WAIT_SECONDS``. After that the pass is ``refused``: its reads
    wait no more, and its owner drops the result and starts again. An error that the read's own work raises twice is
    that collection's own state. It raises as it does outside a pass, and refuses nothing.

    Between two slices the pass holds no borrow and no snapshot of the store. ``read_served`` ends the borrow with
    each slice; a snapshot left open would keep the WAL from being copied back for the whole pass, so the pass says so.
    """

    def __init__(self, stopped=lambda: False):
        self.stopped, self.refused, self.pinned = stopped, False, False

    @contextmanager
    def reading(self):
        _PASSES.whole = self
        try:
            yield self
        finally:
            _PASSES.whole = None

    def read(self, read, work):
        from ..cli_ops import OpError, _AuditBudgetExhausted
        from ..vault_store import read as vault_store_read

        own = []

        def watched():
            try:
                return work()
            except Exception as error:
                own.append(error)
                raise

        self.require_whole()
        if not self.pinned and vault_store_read.snapshot_open():
            self.pinned = True
            logger.warning("a pass over the whole store keeps a page snapshot open across its slices")
        until = time.monotonic() + PASS_WAIT_SECONDS
        while True:
            request_budget.checkpoint()
            failed = len(own)
            try:
                return read(watched)
            except _AuditBudgetExhausted:
                raise
            except (connection.CollectionStoreError, OpError):
                if len(own) > failed:
                    if failed:
                        raise  # the store may have closed under the work the first time, so it is asked twice
                elif self.stopped() or time.monotonic() >= until:
                    self.refused = True
                    raise
            time.sleep(PASS_RETRY_SECONDS)

    def require_whole(self):
        if self.refused:
            raise connection.busy("the collection store refused a read of this pass, so the pass starts again")


#: The pass that this thread runs. Not a context variable: a thread that the pass starts is no part of it.
_PASSES = threading.local()


def require_whole_pass():
    """Raise busy inside a ``WholePass`` that the store refused, before the pass writes a result of its own."""
    if (whole := getattr(_PASSES, "whole", None)) is not None:
        whole.require_whole()


def read_slice(vault_root, work):
    """Run read-only ``work`` as one short slice of a pass that no request binds (the due-state full pass).

    The caller reads one collection per slice, copies what it needs and works on it after the read: a
    read beside counts as a store borrower for as long as it lasts. Where no writer is open, the slice
    queues one admission unit on the store thread, and that queue's own wait is the retry budget. A store that still cannot
    serve it raises ``CollectionError(STORE_UNAVAILABLE)``, which the pass's callers already report as a
    collection they could not read, never as an empty one.
    """
    from ..cli_ops import OpError, _AuditBudgetExhausted
    from ..structured_collections import STORE_UNAVAILABLE, CollectionError

    try:
        return read_served(vault_root, work, queue=True)
    except _AuditBudgetExhausted:
        raise  # the request's own budget, not a store that could not answer
    except (connection.CollectionStoreError, OpError) as error:
        raise CollectionError(
            STORE_UNAVAILABLE, "the collection store could not be read now",
            {"cause": getattr(error, "code", type(error).__name__)},
        ) from error


def _store_mode_server(root):
    """The store thread that a store-mode write runs on; without a service, the refusal."""
    from ..cli_ops import OpError
    from ..vault_store import availability

    server = _server(root)
    if server is None:
        raise OpError(
            availability.SERVICE_REQUIRED,
            "this vault's pages live in the collection store, so a write needs the service that "
            "serves it",
            "Send this request to the Evermatter service for this vault, through its MCP or REST "
            "interface, and start that service first if none runs. To work without a service, "
            f"run {availability.ROLLBACK} to return the pages to files.",
        )
    return server


def refuse_unserved_create(root, marker):
    """Refuse a NEW summary collection's create that no serving store thread runs.

    A vault without a store needs the owner's offline enrolment; a vault with one needs
    the service that serves it.
    """
    from ..cli_ops import OpError
    from . import admission, capability
    from .preview import UNSERVED

    if marker is None:
        capability.require_records_summary(root)
        raise admission.enrollment_required()
    raise OpError(
        "COLLECTION_STORE_UNAVAILABLE", UNSERVED, "Send the request to the service that serves this vault.",
    )


def _curation_route(command, root, arguments):
    """The store thread for a curation or episode command that runs a Records step on a store collection,
    or for structured-files maintenance on one.

    A step on a collection the store owns commits through the store writer, which only the store
    thread holds, so the whole command runs there. Every other curation, in a vault with a store
    or without one, keeps its path. With no service or an unavailable canonical ownership proof,
    nothing is routed. The step's own resolution then refuses and alone decides whether this caller
    may hear that the collection exists. Raising here would tell every caller first.
    """
    from ..cli_ops import OpError
    from . import curation_step

    try:
        if not curation_step.needs_store(root, command, arguments):
            return None
    except (connection.CollectionStoreError, OpError):
        return None
    connection.load_store_libraries()
    return _server(root)


def _pack_route(root):
    """Route pack operations to the serving store before any part can be written."""
    from . import ownership

    server = _server(root)
    if server is None:
        return Routed(None)
    proof = ownership.current(root)
    if proof.marker is None:
        return Routed(None)
    connection.load_store_libraries()
    return Routed(server, proof)


#: What decides an owned page in a process that serves no store: the read door's own reader of the store's last commit,
#: with ``read_beside`` and ``missed_read`` of a ``StoreServer`` (``read_door_serve._owned_pages``).
READER_BESIDE: ContextVar[Any] = ContextVar("reader_beside", default=None)


def projection_route(vault_root, path):
    """Route only canonically owned paths; a view never substitutes for an unavailable store."""
    import os

    from ..cli_ops import OpError
    from . import ownership
    from .preview import bound_writer

    root = Path(vault_root)
    if bound_writer(root) is not None:
        return None
    # Placement is a test of the path's text alone. It comes before the root is read from disk:
    # a walk asks this for every page, and most pages lie outside the store's layers.
    if not ownership.relevant(path):
        return None
    # Resolve Windows root junctions before no-follow anchoring.
    if os.name == "nt" or root.is_symlink():
        root = root.resolve()
    canonical = state_paths.resolved_vault_path(root, expanduser=False)
    if canonical != root:
        # Bind marker bytes to the canonical root, never to the earlier path spelling.
        # A root that is already canonical was just read there: recall routes every hit.
        root = canonical
    entry = ownership.owned(root, path)
    if entry is None:
        return None
    server = _server(root) or READER_BESIDE.get()
    if server is None:
        raise OpError("COLLECTION_STORE_UNAVAILABLE", "canonical projections require the serving collection store")
    return server

def _durable_create(root):
    """The marker entries a pending intent left on disk, or None when there is none or it cannot be read.

    File collections route through here too, so a store that cannot be read must leave
    them on their file route rather than refuse them.
    """
    from . import authority

    try:
        if not connection.store_path(root).exists():
            return None
        with closing(connection.open_head_reader(connection.store_path(root))) as reader:
            intent = authority.pending_create(reader)
    # The head reader denies other columns as sqlite3.Error, so a read past store_meta would look like no intent here.
    except (connection.CollectionStoreError, sqlite3.Error, OSError):
        return None
    return None if intent is None else [{"collection_id": entry["collection_id"], "manifest_path": entry["manifest_path"]}
                                        for entry in intent["collections"]]


def _creating(root, selector):
    """Whether ``selector`` names the collection a served create left pending.

    The marker routes it only once the create finishes, so until then its requests go to
    the store thread, which refuses them as busy, not as a collection that does not exist.
    """
    from . import authority

    server = _SERVERS.get(root)
    pending = None if server is None else server.pending_create
    if pending is None and server is not None and server.session is None:
        # Not open yet, as after a restart: a create left pending is only on disk so far.
        pending = _durable_create(root)
    return pending is not None and authority.selected_entry(root, {"collections": pending}, selector) is not None


def summary_create(root, arguments):
    """Whether a create's manifest is a NEW summary collection (records-summary-v1).

    Only classifies: a manifest that does not parse keeps its existing route, whose own
    validation reports it.
    """
    from .. import structured_collections as collections

    path, text = arguments.get("manifest_path"), arguments.get("manifest_text")
    if not isinstance(path, str) or not isinstance(text, str):
        return False
    # A manifest that names no id gets one at create, so classify it as create will see it.
    text = collections.assign_missing_id(text)[0]
    try:
        return collections.parse_manifest_bytes(Path(root), path, text.encode()).view_mode == "summary"
    except Exception:  # noqa: BLE001 - classification only
        return False


def create_look_up(vault_root, arguments):
    """The read that a create in a served store needs (``Command.look_up_first``), or None for any other call.

    A create checks every file declaration of the vault. The walk that finds them grows with the vault, so the
    thread that sends the create runs it, and the store thread then only reads the manifests that it names. A row
    save that may start its collection (``creates_from_row``) looks its title up in the same listing.
    """
    from .. import automatic_collection, save_answer
    from .. import structured_collections as collections
    from . import authority

    root = Path(vault_root).resolve()
    creates = automatic_collection.creates_from_row(
        arguments.get("action"), arguments.get("collection"), arguments.get("new_collection")
    ) or (arguments.get("action") == "create" and summary_create(root, arguments))
    if not creates or not served(root):
        return None
    try:
        if authority.read_marker(root) is None:
            return None  # A vault without a store creates files, or refuses the enrolment.
    except (connection.CollectionStoreError, held_fs.HeldFsError, OSError):
        return None  # The create itself says what is wrong with the marker.
    path = arguments.get("manifest_path")
    save_answer.note_create(collections._reference_key(root, path) or path if isinstance(path, str) else None)
    return collections.declarations_look_up(root)


def served_create(vault_root, arguments, facade_profile=None):
    """Create a NEW summary collection on the serving session, or None for any other manifest.

    It runs on the store thread under the request principal, through the producer's own
    create (``admission.create_new``), which a vault already enrolled in this store
    completes with writer authority. Enrolling a vault is the owner's offline step.
    ``facade_profile`` is the calling tool's profile, which the create requires and scaffolds.
    """
    from .. import mutation_terminal, writer_lease
    from .. import structured_collections as collections
    from . import admission, authority, capability

    root = Path(vault_root).resolve()
    if not summary_create(root, arguments):
        return None
    capability.require_records_summary(root)
    server = _SERVERS.get(root)
    if server is None or server.session is None or server.thread is not threading.current_thread():
        raise connection.CollectionStoreError(
            "COLLECTION_STORE_UNAVAILABLE", "only the service serving this vault creates a summary collection")
    session = server.session
    fence = session.fence_client.collection_store_fence()
    if not fence.enrolled:
        # Served, so this vault's store was enrolled: its coordinator was replaced, or retired the fence.
        raise admission.unenrolled(fence)
    with server.lent() as lend:
        result = admission.create_new(
            session, server.manager, arguments["manifest_path"], arguments["manifest_text"],
            why=arguments["why"], request_id=writer_lease.active_mutation_request_id(),
            fence_client=session.fence_client, scaffold=arguments.get("scaffold", True),
            facade_profile=facade_profile, automatic=bool(arguments.get("automatic")))
        # The copies below are plain dicts; the answer keeps the tag of a replay that committed nothing.
        replayed = isinstance(result, mutation_terminal._CanonicalRequestReplay)
        if (receipt := result.get("receipt")) and receipt.get("warnings"):
            # The create's own warnings lead, where the tool result shows them.
            result = {**result, "warnings": [*receipt["warnings"], *result.get("warnings", ())]}
        if result.get("status") == "marker_admitted":
            server.pending_create, server._create_held = None, False
        # `unavailable` is a create whose recovery check failed after its commit; the store thread finishes it too.
        # A `routed` create already finished: only a later epoch publication is pending, and the store is no
        # longer the create's, so the rest of the request keeps its checkout.
        if result.get("status") in ("pending", "unavailable") and not result.get("routed"):
            token = server.manager._fencing_token
            # A routine create keeps the tenure admitted, so only its own collection waits (design D1).
            kept = token is not None and server.runtime is not None and server.runtime._admitted_token == token
            if result["status"] == "pending" and not kept:
                # Committed, but its replica publication did not finish: the store stays the
                # create's until this thread's create tick resumes it, so this request ends
                # without a fresh checkout and says so.
                lend.resume = False
            # Set for `unavailable` too: the create tick's turn right after a request waits on it, so under requests
            # that leave no gap the create would otherwise wait for a gap, a restart or a resend.
            server.pending_create = [{"collection_id": result["collection_id"], "manifest_path":
                                      collections._reference_key(root, arguments["manifest_path"])}]
            reason = result.get("reason")
            held = result.get("publication") == "held"
            if kept:
                # Its collection's own refusal, read now, so the answer and that refusal agree; a resend's result
                # carries no publication state of its own (design D6). This runs after the commit, so a read that
                # fails still answers committed, with the wait that the store thread's tick finishes.
                try:
                    with connection.head_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
                        refusal = admission.create_refusal(root, reader, server.runtime)
                except Exception:  # noqa: BLE001 - the create is saved, so its answer must still say so
                    logger.warning("a committed create could not read its collection's refusal", exc_info=True)
                    refusal = connection.busy("this collection's create is still publishing",
                                              lead="This collection is still being set up")
                warning = publication_warning(refusal)
            elif held:
                warning = (
                    f"collection_publication_held ({reason}): the collection is created, but the "
                    "service can finish its publication only once the owner deletes those leftover staging "
                    f"entries; until then reads go on and collection writes refuse as {replica.HELD_CODE}")
            elif result.get("publication") == "retry_pending":
                # The tick keys its back-off on the intent it reads from the head, so read it the same way. This
                # runs after the commit, so the answer stays committed without that read: a server without a runtime,
                # or a read that fails, keys the back-off on no intent, which holds whichever create the tick reads.
                intent = None
                if server.runtime is not None:
                    try:
                        with connection.head_reader(server.runtime.path, server.runtime.reader_pool()) as reader:
                            intent = authority.pending_create(reader)
                    except Exception:  # noqa: BLE001 - the create is saved, so its answer must still say so
                        logger.warning("a committed create could not read its pending intent", exc_info=True)
                warning = (
                    f"collection_publication_pending ({reason}): the collection is created and the service "
                    f"retries its publication in {server.create_failed(intent):g} s; until then reads go on and "
                    "collection writes refuse as COLLECTION_STORE_BUSY")
            else:
                warning = (
                    f"collection_publication_pending ({reason}): the collection is created and the service is "
                    "finishing its publication; until then store requests refuse as COLLECTION_STORE_BUSY, "
                    "so retry them shortly")
            result = {**result, "warnings": [*result.get("warnings", ()), warning]}
        return mutation_terminal._CanonicalRequestReplay(result) if replayed else result


def publication_warning(refusal):
    """The warning of a routine create that committed before the marker named its collection (design D6, D11).

    ``refusal`` is what that collection's requests refuse with meanwhile (``admission.create_refusal``), so the
    warning names its code and cause. It never asks for a retry: this call is saved. The code leads and the cause
    comes last, because a compact or replayed answer cuts each warning to a bound and a held cause lists entries.
    """
    from .admission import failure_reason

    code, cause = failure_reason(refusal)
    return (f"collection_publication_{'held' if code == replica.HELD_CODE else 'pending'} ({code}): the collection "
            f"and any row this call added are saved, so this call need not be sent again; until it is served, its "
            f"requests refuse: {cause}")


def _closed(manager):
    return manager._stop.is_set() or manager._store_closed


def _serving_manager(root):
    """The lease manager of the running service serving ``root``; a closed service's entry is dropped.

    The caller holds ``_SERVERS_LOCK``.
    """
    manager = _SERVED.get(root)
    if manager is not None and _closed(manager):
        del _SERVED[root]
        return None
    return manager


def served(root):
    """Whether a running service in this process serves ``root``."""
    with _SERVERS_LOCK:
        return _serving_manager(Path(root).resolve()) is not None


def store_open(root):
    """Whether a running service in this process serves ``root`` and has its store open."""
    resolved = Path(root).resolve()
    with _SERVERS_LOCK:
        server = _SERVERS.get(resolved)
        return _serving_manager(resolved) is not None and server is not None and server.runtime is not None


def opening_refusal(root):
    """Why a running service in this process that serves ``root`` has no open store, else None.

    ``(tried, code)``: whether its first attempt to open the store has ended, and the code of its last refusal.
    """
    resolved = Path(root).resolve()
    with _SERVERS_LOCK:
        server = _SERVERS.get(resolved)
        if _serving_manager(resolved) is None or server is None or server.runtime is not None:
            return None
        return server._open_tried, server.refusal[0]


def create_retry(root, intent):
    """The seconds until this process next resumes ``root``'s pending create ``intent`` after a failed attempt, else None."""
    server = _SERVERS.get(Path(root).resolve())
    retry = None if server is None else server.create_retry
    if retry is None or not _retry_holds(retry, intent) or (seconds := retry[1] - time.monotonic()) <= 0:
        return None
    return seconds


def _retry_holds(retry, intent):
    """Whether the retry clock ``retry`` holds ``intent``: its own clock, or one whose failed attempt could not read
    which create it was (keyed on None). Without that, an unread intent would let the next attempt run at once."""
    return retry[0] is None or retry[0] == intent


def _server(root):
    with request_budget.store_read_lock(_SERVERS_LOCK):
        server, manager = _SERVERS.get(root), _serving_manager(root)
        if server is None and manager is not None:
            server = _SERVERS[root] = StoreServer(root, manager)
        return server


def offer_unit_anchors(root, requests) -> int:
    """Use an existing store thread only. Return the count that did not fit."""
    server = _SERVERS.get(root) or _SERVERS.get(Path(root).resolve())
    if server is None:
        return len(requests)
    dropped = server._anchor_inbox.offer(requests)
    if dropped < len(requests):
        server._anchor_wake.set()
        _wake_idle(server)
    return dropped


def _wake_idle(server) -> None:
    if server._condition.acquire(blocking=False):
        try:
            server._condition.notify()
        finally:
            server._condition.release()


def wake_store_thread(vault_root) -> None:
    """End the idle wait of ``vault_root``'s store thread, if this process runs one, for work that it owes."""
    server = _SERVERS.get(Path(vault_root).resolve())
    if server is not None:
        _wake_idle(server)


def drop_kept_decisions(vault_root) -> None:
    """Forget the release decisions that the readers of ``vault_root``'s store keep for each other."""
    from . import governance

    server = _SERVERS.get(Path(vault_root).resolve())
    handle = None if server is None or server.runtime is None else server.runtime._handle
    if handle is not None:
        handle.kept_projections.drop(governance._EVERY)


def on_store_thread(vault_root) -> bool:
    """Whether this thread is the store thread of ``vault_root``, which derives what its commits owe
    before it takes a request, one slice at a time (``StoreServer._derive_owed``). A plain dict read."""
    server = _SERVERS.get(Path(vault_root).resolve())
    return server is not None and server.thread is threading.current_thread()


def between_turns(vault_root) -> bool:
    """Whether the store thread of ``vault_root`` runs no request and no tick now, so that each commit of this process
    that a reader could see before this call has ended its turn, with what the turn does after its commit. Of a save
    core's commit it says nothing (`foreign_commits.unoffered`). A plain dict read."""
    server = _SERVERS.get(Path(vault_root).resolve())
    return server is not None and (server._occupant is None or server._occupant is _IDLE)


#: The process's arm of the S1 switch, pinned by its first read (``worker_writes_enabled``).
_WORKER_WRITES: bool | None = None


def worker_writes_enabled() -> bool:
    """Whether this process runs the S1 path of ``keep-saves-off-the-store-thread``; on by default.

    The first call reads ``EVERMATTER_STORE_WRITE_WORKER`` and pins the answer for the process's life.
    Setting it to ``0`` or ``false`` is the rollback.
    In a service that call is the store's start, which starts the background builder on the S1 arm.
    One process holds one resident corpus, one builder and one queue, so it cannot serve both arms.
    On, a store-mode save runs only its leaf on the store thread and filters its reply on the
    worker, the corpus keys on the audit log, and a corpus build or reconcile on the store thread
    is refused and handed to the builder. Off, every one of those paths runs as before the change.
    """
    global _WORKER_WRITES
    pinned = _WORKER_WRITES
    if pinned is None:
        value = os.environ.get("EVERMATTER_STORE_WRITE_WORKER", "1")
        # The switch's closed off spellings, as the other default-on switches read them.
        pinned = _WORKER_WRITES = value.strip().lower() not in ("0", "false", "no", "off")
    return pinned


def request_writer_enrichment(vault_root) -> None:
    """A registry save can change every interpretation while leaving the parsed corpus current."""
    server = _server(vault_root)
    if server is not None and server.runtime is not None:
        from ..find import schedule_writer_enrichment

        schedule_writer_enrichment(server.root, stop=server.manager._stop)


def request_corpus_warm(vault_root) -> bool:
    """Ask the existing store service to warm its corpus outside the writer thread."""
    server = _server(vault_root)
    if server is None or server.runtime is None:
        return False
    from ..find import schedule_store_corpus_warm

    return schedule_store_corpus_warm(server.root, stop=server.manager._stop)


def _wal_mark(handle) -> tuple[int, int]:
    """What the store's commits have moved: ``handle``'s own changes, and the commits of every other connection.

    Neither half covers the other: SQLite counts a connection's own changes only, and moves its
    ``data_version`` only for the commits of others.
    """
    return handle.connection.total_changes, handle.connection.execute("PRAGMA data_version").fetchone()[0]


def drains(vault_root) -> bool:
    """Whether a store thread in this process derives ``vault_root``'s rows soon: it runs, its
    store is open, its lease is not idle-released, and it is deriving, between turns that derive
    first, or running a request, after which its next turn derives. While it runs a unit, a publication
    step or a tick, or serves the queue ahead of a cut slice's next one, the rows cannot arrive within a read's wait
    (``StoreServer.derives_soon``). A read waits for them only when the thread derives soon
    (``vault_store.read.request_snapshot``); otherwise it answers at once from its snapshot and says
    what lags. It takes no lock but the queue's.

    Where another local process has the shared lease, that process derives the rows of what it saved, and the same
    read sees them as soon as they commit."""
    server = _SERVERS.get(Path(vault_root).resolve())
    if server is not None and server.manager.lease_is_with_peers():
        return True
    return (
        server is not None
        and server.thread.is_alive()
        and server.runtime is not None
        and not server._stopping()
        and not server._idle_released()
        and server.derives_soon()
    )


def notify_view_change(root, path, *, destination=None, directory=False):
    """Wake an existing store thread with a filesystem hint, without opening or calling it."""
    watched_root = Path(root)
    root = watched_root.resolve()

    def relative(value):
        candidate = Path(value)
        if not candidate.is_absolute():
            return candidate.as_posix()
        try:
            return candidate.relative_to(watched_root).as_posix()
        except ValueError:
            try:
                return candidate.relative_to(root).as_posix()
            except ValueError:
                return str(candidate)  # A move outside the vault retains its destination hint.

    change = (relative(path), None if destination is None else relative(destination), directory)
    with _SERVERS_LOCK:
        server = _SERVERS.get(root)
    if server is None:
        return
    with server._condition:
        if server._closed:
            return
        if change in server._view_changes or len(server._view_changes) < _VIEW_CHANGE_CAPACITY:
            server._view_changes[change] = False
        else:
            server._view_census_needed = True
        server._condition.notify_all()


#: Frames that only carry a call to the store: this module, its read facade and ownership proof, the
#: admission scope and the wrappers around them. The site is the first caller outside them.
_CALL_PLUMBING = frozenset({
    __name__, f"{__package__}.preview", f"{__package__}.ownership", "evermatter.published_admission",
    "functools", "contextlib",
})


def _call_site(frame):
    """The nearest caller outside the plumbing as ``module:function:line``, without the package prefixes."""
    from ..stack_sites import caller_site

    site = caller_site(frame, skip_modules=_CALL_PLUMBING, module_prefix="evermatter.")
    return site.removeprefix("evermatter.").removeprefix("governance.")


@contextmanager
def _store_thread_occupancy(server, execution, site, request_id=None, command=None):
    from .. import metrics
    from ..log_events import log_event

    started = time.perf_counter()
    cpu_started = time.thread_time()
    # The occupant is what a refusal names as the holder (`StoreServer._queue_refusal_state`). One tuple of
    # fixed labels and a start, read once by any thread; a nested occupancy restores the outer one. The
    # command is the closed registry name of the save that sent the turn, for the many saves that share one site.
    outer, server._occupant = server._occupant, (execution, site, started, command)
    try:
        yield
    finally:
        server._occupant = outer
        elapsed_ms = (time.perf_counter() - started) * 1000
        cpu_ms = (time.thread_time() - cpu_started) * 1000
        labels = {"execution": execution, "site": site}
        metrics.observe_duration_ms("evermatter_store_thread_occupancy_ms", elapsed_ms, labels)
        metrics.observe_duration_ms("evermatter_store_thread_cpu_ms", cpu_ms, labels)
        log_event(logger, logging.DEBUG, "store_thread_occupancy", fields={
            **labels, "request_id": request_id, "elapsed_ms": elapsed_ms, "cpu_ms": cpu_ms,
        })


def _request_connection():
    """The login that the request signed in with, or None on a door without one (design D9).

    A local client token, an OAuth login or a hosted login is one connection, and a save that the
    write intake replays keeps its request's. Remote MCP is stateless, so no door names a chat:
    every chat on one login shares its connection.
    """
    from .. import auth_sessions, write_intake
    from ..governance.principal import effective_principal

    who = effective_principal()
    # An OAuth refresh starts a new origin session in one family, so the family is the connection.
    # A replayed save has no verifier, so its replay binds the family that its request recorded.
    return (write_intake.replayed_login() or auth_sessions.current_receipt_family(who)
            or who.origin_session)


def _same_writer(request, via, client):
    """Whether ``request`` is a write over the reader's connection ``via``, or its door if none."""
    # The client key names a door and its client app, which every login through them shares.
    if request.connection is not None and via is not None:
        return request.connection == via
    return request.client == client


def owed_in_worker(vault_root, collection):
    """A cell can consult its own queue without writing a second copy for a door."""
    server = _SERVERS.get(Path(vault_root).resolve())
    if server is None or server.runtime is None:
        return None
    return len(server._own_writes(_request_connection(), reader_gate.request_client(), collection))


def owed_to_request(vault_root, collection):
    """How many saves of this request's login on ``collection`` the worker's store thread still owes, as a read door
    sees them; None when the worker's word is absent."""
    from .. import client_saves

    owed = client_saves.owed(vault_root)
    if owed is None:
        return None
    read = client_saves.save(_request_connection(), reader_gate.request_client(), collection)
    return sum(_same_writer(written, read.connection, read.client)
               and _may_share_collection(written.collection, read.collection) for written in owed)


def _may_share_collection(written, read):
    """Whether a write naming the selector ``written`` may change the collection ``read`` names."""
    from ..memory_refs import normalize_id

    # Only two collection ids prove two collections apart; a title or a path may name either one.
    written_id, read_id = normalize_id(written), normalize_id(read)
    return written_id is None or read_id is None or written_id == read_id


# The longest one wait of a reply's snapshot open (a lock or an admission) may last before the reply
# queues for the store thread; it bounds waiting, not the open's own work. A coordinator status read under
# it that fails queues the same way, with its own fallback reason.
_TERMINAL_SNAPSHOT_OPEN_SECONDS = 0.1


class _RollingAllowance(request_budget.RequestBudget):
    """A deadline that stays ``seconds`` ahead of now and never passes ``until``.

    Each wait sized from it lasts at most ``seconds``; only ``until`` ends work that keeps running.
    Wall time is the wrong measure of an open that runs beside the store thread: a store unit that
    keeps the interpreter lock busy stretches every statement of the open, and a fallback would queue
    behind that same unit. A loop must not use ``deadline`` as its exit test, because it keeps moving
    until ``until`` (``_admitted_receipt_writer`` in governance/receipts.py re-reads it in such a loop;
    the open reaches no such loop today).
    """

    __slots__ = ("until",)

    def __init__(self, *, seconds: float, until: float) -> None:
        self.until = until
        super().__init__(seconds=seconds)

    @property
    def deadline(self) -> float:
        return min(self.until, time.monotonic() + self.seconds)

    @deadline.setter
    def deadline(self, _fixed: float) -> None:
        """``RequestBudget`` sets a fixed deadline; this one rolls."""

    def remaining(self) -> float:
        # One clock read: a thread that loses the interpreter lock between two reads would see none left.
        now = time.monotonic()
        return max(0.0, min(self.until, now + self.seconds) - now)


class _TerminalSnapshotOpen(request_budget.ReadCheckpoint):
    takes_kept_readers = True

    def __init__(self, until: float) -> None:
        super().__init__(
            _RollingAllowance(seconds=_TERMINAL_SNAPSHOT_OPEN_SECONDS, until=until),
            bound_store_reads=True,
        )
        self.opened = False

    def __call__(self) -> None:
        # The reader's SQL progress handler keeps this object after the work unbinds the checkpoint.
        if not self.opened:
            super().__call__()


class TerminalReadUnavailable(Exception):
    """The store could not release a write's reply. The write owns its own outcome."""

    def __init__(self, reason: str, *, fallback: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        # Why the reply's snapshot open fell back to the store thread, when the fallback is what failed.
        self.fallback = fallback


class _Call:
    """One request handed to the store thread, run in a copy of the caller's context."""

    def __init__(self, work, *, wake_maintenance=True, read_only=False, initial=None, execution="store",
                 take_before=None, site=None):
        import contextvars

        from ..writer_lease import active_store_attempt

        self.context = contextvars.copy_context()
        if not read_only:
            # A write never joins the caller's pinned snapshot on this thread: the pin refuses it once
            # anything has committed past it, its own commit included. Cleared at the leak, not per command.
            from ..vault_store import read as vault_store_read

            self.context.run(vault_store_read.leave_request_scope)
        #: The caller's store attempt, which a caller that leaves on `MUTATION_ACKNOWLEDGEMENT_PENDING` marks
        #: abandoned, so a later refusal of this request keeps its input.
        self.attempt = active_store_attempt()
        self.work = work
        self.wake_maintenance = wake_maintenance
        self.read_only = read_only
        self.checkpoint = request_budget.current_checkpoint() if read_only else None
        self.initial = initial  # the caller's ownership proof, which only a read-only request may carry
        self.execution = execution
        self.site = site
        self.take_before = take_before
        self.client = None
        self.client_write = False  # a client's write, which reads of its connection wait for
        #: A background save (`write_intake.background_call`), whose outcome its own handle names: a queued receipt,
        #: an import id or an acquisition ref. A read owes visibility only to a save that no such handle names.
        self.outcome_named = False
        self.connection = None  # the login that a client write came over, whose reads wait for it
        self.collection = None  # the collection selector that a client write names, if any
        self.thread = threading.get_ident()  # the caller, which keeps any boundary it holds while it waits here
        self.taken = False
        self.queued_at = None  # when the store queue took it in, for ``store.behind@<site>``
        self.done = threading.Event()
        self.result = self.error = None
        #: The open receipt that settles this request after its caller left (`write_intake.OpenReceipt`).
        self.receipt = None
        #: The kept row that this request releases after a different-target redeem's caller leaves.
        self.redeem_owner = None


class StoreServer:
    """The service's store thread for one store-routed vault (S1).

    It opens the production session (custody, lease, coordinator fence and takeover),
    which registers the runtime in ``_SERVING``, and so owns the store writer. Every
    store-routed request runs on it in turn, with the caller's context and principal and
    the writer bound. Between requests, while this release enables records-summary-v1,
    it finishes a create whose publication is pending and advances running import jobs
    one batch at a time; each batch runs under its job's own bound principal, never the
    service's. As the in-process owner, it also advances building projections and rollups
    and publishes pending views, one bounded batch at a time. Between two requests it
    runs one tick, the one that has waited longest, once foreground work has been quiet for
    ``FOREGROUND_GRACE_SECONDS``; a tick that has starved (``_starved``) runs regardless. When
    requests leave no gap, a starved views tick, and a starved create tick while a create is
    pending, still take a turn right after a request (``_starved_turn``); every other tick waits
    for a gap. A request it cannot take within the
    mutation timeout refuses as retryable, so a running batch never holds an
    acknowledgement past that timeout. A vault it cannot open refuses store-routed
    requests with the reason and retries; file collections never wait on it.
    """

    def __init__(self, root, manager):
        from ..vault_store.unit_anchors import AnchorInbox, record_dropped

        self.root, self.manager = root, manager
        self._anchor_inbox = AnchorInbox()
        record_dropped(root, 0)
        self._anchor_wake = threading.Event()
        self._anchor_batch = deque()
        self._anchor_check = None
        self.session = self.runtime = None
        self.refusal = ("COLLECTION_STORE_UNAVAILABLE", "the collection store is opening")
        self._stack = None
        # The request that this thread runs. A record request runs on a worker of its own instead.
        self._running = None
        self._maintenance_running = False
        from ..save_rebuild import Worker as SaveRebuild

        self._save_rebuild = SaveRebuild()
        self._deriving = False  # the thread is inside `_derive_owed`, which also counts as maintenance running
        self._retry_at = 0.0
        self._open_tried = False  # the store thread has made its first attempt to open the store
        self._boundary = None  # this vault's mutation boundary, read only to see whether another thread holds it
        self._held_elsewhere_since = None  # when a starved tick began waiting out another thread's hold
        self._registry_yield_since = None  # when the registry batch first stood aside for waiting saves
        # When each maintenance tick is next due; between two requests the most overdue one runs.
        self._ticks = {
            "create": 0.0, "import": 0.0, "backfill": 0.0, "views": 0.0, "derived": 0.0,
            "registry": 0.0, "anchors": 0.0, "scopes": 0.0, "lineage": 0.0, "merge": 0.0,
            "proofs": 0.0,
        }
        self._merging = None  # the full-text index that the merge tick works on, made at its first tick
        self._scope_retry = None  # when the scope-set pass next tries its unresolved rows, made at its first tick
        self._served_at = 0.0  # when the store thread last finished a request
        self._slice_ended = 0.0  # when the store thread last finished a slice of derivation
        self._slice_cut = False  # whether that slice ended at its deadline with intents still due
        self._derived_handle = None  # the writer handle whose derived file the last derived tick reconciled
        self._derivation_writer = None  # the writer identity whose start made every derivation intent due
        self._derive_failing = False  # whether the last owed drain raised, so a repeat logs at debug
        self._checkpointed = None  # `_wal_mark` at the last WAL copy
        self._wal_pending = 0  # the frames that the last WAL copy left, which a reader's snapshot holds
        self._wal_retry_at = None  # when the next WAL truncation is due, if one is owed
        self._wal_recorded = None  # when the status record last said frames wait past the limit, else None
        self._wal_seen: object = None  # the writer handle whose stored record seeded ``_wal_recorded``
        self._derived_pass = None  # the running rebuild's bulk pass budget, across its steps
        # The key of this thread's bulk passes: a request that waits on the store thread releases them alone.
        self._owner = foreground_priority.store_thread_owner(self.root)
        self._derived_retry = DERIVED_RETRY_SECONDS
        self._views_after = None  # where the current pass over pending views continues
        self._views_passes = 0  # completed passes since the last maintenance wake
        self._views_look_at = 0.0  # when to read the pending rows again after only unpublishable ones were left
        self._views_stopped = frozenset()  # collections whose unpublishable views were logged
        self._views_owed = False  # a publication pass that a wake or a yielding tick left unstarted
        self._edit_back = None  # this store's edit-back settle state, made at its first views tick
        self._edit_handle = None
        # The store, instance, release inputs and head whose history pages the drain has queued.
        self._history_policy = None
        # The first pass of a process over the published history pages (`_compare_history`): what it compares them
        # under, where it goes on, and the head it began at.
        self._history_compared: tuple | None = None
        # A views tick after an idle release looks for edited view files without the lease: where its
        # sweep continues (None between sweeps), when the next sweep is due, the changes it found that
        # a leased pass has not yet run on, and the ones a leased pass ran on (path to what the sweep
        # saw), so a view that stays changed wakes the tick once, and one whose wake failed wakes it again.
        self._sweep_after = None
        self._sweep_due = 0.0
        self._sweep_pending = {}
        self._sweep_seen = {}
        # False waits for exact-path lookup; True retains an unhandled hint for the census.
        self._view_changes = {}
        self._view_census_needed = False
        self._view_retry_at = 0.0
        self._backfill_refused = {}  # collection id -> when its refused backfill is retried
        self._proofs_rest = 0.0  # until when the history proofs rest, whatever wakes the ticks
        self._lease_refused = {}  # maintenance step -> the lease refusal last logged for it
        self._backfill_last = ""  # the collection the last batch advanced; the next one follows it
        self._references_seeded = None  # the writer handle whose reference build states were last seeded
        self._dates_seeded = None  # the writer handle whose date index build states were last seeded
        self._folds_checked = None  # the writer handle whose collections were last checked for an unbuilt folded key
        self._fold_refused = {}  # collection id -> when its refused folded build is retried
        self.pending_create = None  # the marker entries a served create left pending, until it finishes
        self._create_held = False  # whether kept staging entries held that create's last resume
        self._create_failures = 0  # that create's resumes that failed since it last made progress
        self.create_retry = None  # (intent, monotonic time) before which that create is not attempted after a failure
        self.served_import_owner = None  # the run of a served import's job while it finishes its own imports
        self.served_import_job = None  # the job run that last imported, which owns the finish until it ends
        self._requests = deque()
        self._record_requests = set()
        self._record_workers = set()
        #: What the store thread is doing now, `(execution, site, started)`, or None between turns.
        self._occupant = None
        self._closed = False
        self._condition = threading.Condition()
        self._tell_door()  # nothing owed: a saves file that an ended worker left would hold every read of its logins
        self.thread = threading.Thread(target=self._run, name="exomem-collection-store", daemon=True)
        self.thread.start()

    def call(self, work, *, wake_maintenance=True, read_only=False, extend=None, on_refusal=None, initial=None,
             client_write=False, collection=None, _execution="store", _accept_until=None,
             _withdraw_when=None):
        """Run ``work`` on the store thread and return its result or raise its error.

        ``read_only`` says the work changes nothing, so it runs under one view of path
        placement, host configuration and governance policy (``_serve``). ``initial`` is the
        ownership proof the caller routed this read on: the read starts from it instead of proving
        again, and its release proves afresh and refuses the read when the two differ. ``extend`` lets a
        write that is still waiting at its acceptance deadline keep its place: it takes the
        completion deadline and returns a later acceptance deadline, or None to refuse.
        ``on_refusal(error, waited_seconds)`` hears a write refusal this queue makes
        itself, just before the caller gets it: a timeout in the queue, or accepted work
        still running. A refusal the work or ``extend`` raises reaches the caller from there.
        ``client_write`` marks a write that a client sent, and ``collection`` is the selector it
        names: that caller's store reads wait for it (``_await_own_writes``) unless it is a background save
        whose own handle names its outcome (``_Call.outcome_named``).

        One ``store.call@<site>`` span covers admission, queue and serve, so a slow site
        survives the ledger's span cap. ``pages`` is how many pages the work decides
        (``work.pages``, 1 when it does not say), ``refused`` is 1 when the call raised and
        ``wake`` is 1 when it asked to wake maintenance."""
        # `read` marks a read that ran on the store thread's queue, whose exit reason the read's own span names.
        fields = {"pages": getattr(work, "pages", 1), "refused": 0, "wake": int(bool(wake_maintenance)),
                  "read": int(bool(read_only))}
        site = _call_site(sys._getframe(1))
        name = f"store.call@{site}"[:call_spans.NAME_MAX_CHARS]
        with self.manager.peer_turn() if read_only else nullcontext(), call_spans.span(name, fields):
            try:
                return self._call(
                    work, wake_maintenance=wake_maintenance, read_only=read_only,
                    extend=extend, on_refusal=on_refusal, initial=initial, execution=_execution, site=site,
                    accept_until=_accept_until, withdraw_when=_withdraw_when,
                    client_write=client_write, collection=collection,
                )
            except BaseException:
                fields["refused"] = 1
                raise

    def call_record_request(self, work, *, wake_maintenance=True, extend=None, on_refusal=None):
        """Accept one bounded acquisition envelope; its short SQL units still use ordinary store calls."""
        return self.call(work, wake_maintenance=wake_maintenance, extend=extend, on_refusal=on_refusal,
                         _execution="record")

    def call_store_unit(self, work, *, wake_maintenance=True):
        """Return one unit's result, failure and commit observation after checkout cleanup finishes."""
        return self.call(work, wake_maintenance=wake_maintenance, _execution="unit")

    @contextmanager
    def publication_turn(self, *, until, cancelled):
        """Hold this thread between two of its turns while one replica publication step runs on the caller.

        The thread borrows the store for each whole request, so under back-to-back requests a step that
        waits for no borrower never starts. Queued here, the step waits for the turns queued before it,
        and the requests queued after it wait for the step. The step's work stays on its caller: it
        leaves the boundary to hash and fsync the copy (`replica._Publisher.outside`), which must not
        hold this thread. Raises COLLECTION_STORE_BUSY when ``until`` passes, ``cancelled`` fires or the
        store closes before this thread takes the step; it then never runs.
        """
        released = threading.Event()
        request = _Call(released.wait, wake_maintenance=False, read_only=True, execution="publication",
                        site="replica_publication")
        request.checkpoint = None  # no read budget: the step's own patience bounds it
        with self._condition:
            request.queued_at = time.monotonic()
            self._requests.append(request)
            self._condition.notify_all()
            # The wait has no shorter bound: the step starts after the turn before it however long that runs.
            while not request.taken and not self._closed:
                if cancelled() or (remaining := until - time.monotonic()) <= 0:
                    self._requests.remove(request)
                    break
                self._condition.wait(min(0.05, remaining))
            # `_close` marks the requests it refuses taken.
            started = request.taken and not request.done.is_set()
        if not started:
            raise connection.CollectionStoreError(
                "COLLECTION_STORE_BUSY", "the store thread did not reach the publication step")
        try:
            yield
        finally:
            released.set()

    def waits_for_thread(self, threads):
        """Whether a request from one of ``threads`` waits in this thread's queue now."""
        with self._condition:
            return any(request.thread in threads for request in self._requests)

    def read_write_terminal(self, work):
        """Release a write over a snapshot of its store, or queue the same work before it starts."""
        from ..cli_ops import OpError
        from . import capability

        # The open's own work runs to the reply's acceptance deadline, or past it to the request's;
        # a wait that outlasts the allowance, or an open that reaches that deadline, queues the work
        # as before.
        now = time.monotonic()
        until = self._deadlines(now, None)[2]
        if until < now + _TERMINAL_SNAPSHOT_OPEN_SECONDS:
            # A reply past its acceptance deadline cannot queue, so its open may use the delivery
            # reserve rather than be cut.
            budget = request_budget.current()
            until = (budget.deadline if budget is not None
                     else now + self.manager._mutation_timeout_seconds)
        until = max(until, now + _TERMINAL_SNAPSHOT_OPEN_SECONDS)
        allowance = _TerminalSnapshotOpen(until)

        def release():
            allowance()
            allowance.opened = True
            with request_budget.checking(None):
                return work()

        try:
            # The open asks the store several times, and a reply's readers serve the next reply too.
            pool = reader_pool(self.root, connection.store_path(self.root))
            with request_budget.checking(allowance), connection.read_readers(pool):
                return self.read_beside(release, initial=None, progress=False, queue=False, trust_fresh_grant=True)
        except request_budget.ReadBudgetExhausted:
            if allowance.opened:
                raise
            fallback_reason = "snapshot_open_timeout"
        except OpError as error:
            # nosemgrep: ep-word-membership -- OpError codes are closed protocol tokens, not caller values.
            if allowance.opened or error.code not in ("COLLECTION_STORE_BUSY", "WRITER_COORDINATOR_UNAVAILABLE"):
                raise
            if error.code == "WRITER_COORDINATOR_UNAVAILABLE":
                fallback_reason = "coordinator_unavailable"
            else:
                fallback_reason = getattr(error, "store_admission", None) or "snapshot_busy"
            if self._closed or self._stopping():
                raise TerminalReadUnavailable("store_closed") from None
        except connection.CollectionStoreError as error:
            if allowance.opened or error.code != capability.DISABLED:
                raise
            raise TerminalReadUnavailable("store_disabled") from None

        with (
            request_budget.checking(None),
            call_spans.span("store.terminal_fallback", {fallback_reason: 1}),
        ):
            try:
                return self.call(
                    work, wake_maintenance=False, read_only=True, _execution="terminal"
                )
            except TerminalReadUnavailable as refusal:
                refusal.fallback = fallback_reason
                raise
            except connection.CollectionStoreError as error:
                if error.code != capability.DISABLED:
                    raise
                raise TerminalReadUnavailable("store_disabled", fallback=fallback_reason) from None

    def _deadlines(self, entry, checkpoint, *, record_request=False):
        """A request's deadlines from ``entry``: whether it is an accepted unit, its completion deadline, and
        its acceptance deadline (the completion deadline capped at the mutation timeout).

        The explicit read allowance already reserves delivery; mutation acknowledgements reserve it separately.
        The outer accepted envelope owns its acknowledgement; an internal accepted unit keeps its inputs until done.
        """
        from ..writer_lease import acknowledgement_budget_deadline
        from .source_dependencies import request_server

        timeout = self.manager._mutation_timeout_seconds
        accepted_unit = not record_request and request_server() is self
        completion_deadline = entry + timeout if accepted_unit else (
            checkpoint.budget.deadline if checkpoint is not None else acknowledgement_budget_deadline(entry)
        )
        return accepted_unit, completion_deadline, min(completion_deadline, entry + timeout)

    def await_open(self, *, until=None):
        """Wait for the store thread's first attempt to open this store, up to a read's acceptance deadline.

        Whether the store is open. When it is not, ``unserved`` names why, from the attempt that failed. Nothing queues.
        """
        deadline = until if until is not None else self._deadlines(time.monotonic(), request_budget.current_checkpoint())[2]
        with self._condition:
            while self.runtime is None and not self._open_tried:
                if (left := deadline - time.monotonic()) <= 0:
                    break
                self._condition.wait(min(0.05, left))
            return self.runtime is not None

    def _await_admission(self, deadline, checkpoint):
        """Wait out a store handoff, which refuses every checkout until it ends, up to ``deadline``.

        The caller holds nothing here: a waiter at the deep refusals could stall the handoff. Both the
        queue (``call``) and a read beside the thread that may queue (``read_beside``) wait here.
        """
        with foreground_priority.foreground(), foreground_priority.awaiting_bulk(), \
                call_spans.span("store.admission_wait"):
            try:
                self.manager.await_store_admission(deadline)
            except Exception:
                if checkpoint is not None:
                    checkpoint()
                raise
        if checkpoint is not None:
            checkpoint()

    def _call(
        self, work, *, wake_maintenance, read_only, extend, on_refusal, initial,
        execution="store", site=None, accept_until=None, withdraw_when=None, client_write=False,
        collection=None,
    ):
        from .. import save_answer, write_intake
        from ..cli_ops import OpError

        # nosemgrep: ep-word-membership -- These execution modes form the internal request protocol, not caller values.
        if execution not in ("store", "record", "unit", "admit_read", "terminal"):
            raise ValueError("unknown collection request execution mode")
        record_request = execution == "record"
        terminal_read = execution == "terminal"

        checkpoint = request_budget.current_checkpoint() if read_only else None
        # An allowance that starts on take leaves the handoff and queue waits to the unchecked read's bounds.
        starting = checkpoint is not None and checkpoint.starts_on_take
        waiting_check = None if starting else checkpoint
        if waiting_check is not None:
            waiting_check()
        entry = time.monotonic()
        accepted_unit, completion_deadline, deadline = self._deadlines(entry, waiting_check,
                                                                       record_request=record_request)
        if accept_until is not None:
            deadline = min(deadline, accept_until)
            completion_deadline = min(completion_deadline, accept_until)
        # Once taken, the save owns its outcome. Only the wait to take it spends the intake budget.
        take_before = (deadline if terminal_read else None if read_only or accepted_unit
                       else write_intake.busy_wait_cap(initial_attempt=True))
        if take_before is not None:
            deadline = min(deadline, take_before)
            if (ceiling := save_answer.ceiling_deadline()) is not None:
                # A save under the answer budget waits for the request it handed over until the ceiling, no longer.
                completion_deadline = min(completion_deadline, ceiling)
        # The wait ends at the acceptance deadline, which the queue wait below shares.
        self._await_admission(deadline, waiting_check)
        def refuse(error):
            if on_refusal is not None:
                on_refusal(error, time.monotonic() - entry)
            return error

        refusal = None
        request = _Call(work, wake_maintenance=wake_maintenance, read_only=read_only, initial=initial,
                        execution=execution, take_before=take_before, site=site)
        if record_request or client_write:
            # Whom the acquisition pool limits, and whose store reads wait for a client write.
            request.client = reader_gate.request_client()
        if client_write:
            request.client_write = True
            # Read at enqueue, on the invoking thread: a drainer replay and a filer both run under `background_call`.
            request.outcome_named = write_intake.background_call_running()
            request.connection, request.collection = _request_connection(), collection
        if record_request:
            from .. import runtime_resources

            maximum = max(1, runtime_resources.resolve_policy().sync_workers // 2)
        with self._condition:
            if terminal_read and (self._closed or self._stopping()):
                refusal = TerminalReadUnavailable("store_closed")
            elif terminal_read and time.monotonic() >= take_before:
                refusal = TerminalReadUnavailable("terminal_read_not_taken")
            elif take_before is not None and time.monotonic() >= take_before:
                refusal = self._busy_refusal(
                    "the collection store did not take this request within the intake wait", "intake")
            elif record_request and (len(self._record_requests) >= maximum
                    or any(active.client == request.client for active in self._record_requests)):
                # One client cannot occupy every acquisition worker; plain reads and writes bypass this pool.
                refusal = self._busy_refusal(
                    "original input acquisition is busy; retry this request shortly", "record_pool")
            if not self._closed:
                if refusal is None:
                    if record_request:
                        self._record_requests.add(request)
                    request.queued_at = time.monotonic()
                    self._requests.append(request)
                    if client_write:
                        self._tell_door()
                    self._condition.notify_all()
        if refusal is not None:
            raise refuse(refusal)
        # Between two rebuild steps this thread waits as a bulk pass while other requests run;
        # a request waiting to be taken waits on it, so it releases the pass (``_derived_tick``).
        refusal = None
        withdrawn = False
        with foreground_priority.foreground(), foreground_priority.awaiting_bulk(owner=self._owner), \
                self._condition, call_spans.span("store.queue_wait"):
            while not request.taken:
                if withdraw_when is not None and not self._closed and withdraw_when():
                    # Only the empty admission unit passes this. Untaken, it never ran, so
                    # dropping it changes nothing.
                    self._withdraw(request)
                    withdrawn = True
                    break
                now = time.monotonic()
                remaining = deadline - now
                intake_expired = take_before is not None and now >= take_before
                if remaining <= 0 and not intake_expired and not self._closed and extend is not None:
                    # Work the store has not taken never ran, so waiting longer cannot repeat it.
                    try:
                        later = extend(completion_deadline)
                    except BaseException:
                        # A caller that sees an error must leave nothing queued to run later.
                        self._withdraw(request)
                        raise
                    if later is not None and later > deadline:
                        deadline = min(later, take_before) if take_before is not None else later
                        continue
                if remaining <= 0 or self._closed:
                    self._withdraw(request)
                    # Built here, where the queue is stable; journaled below, off the lock the store thread takes.
                    wait_name = "intake wait" if intake_expired else "mutation timeout"
                    if terminal_read:
                        reason = "store_closed" if self._closed else "terminal_read_not_taken"
                        refusal = TerminalReadUnavailable(reason)
                    else:
                        refusal = self._busy_refusal(
                            f"the collection store did not take this request within the {wait_name}",
                            "intake" if intake_expired else "queue",
                        )
                    break
                # The queue's own events wake a wait. A writer that another request
                # admitted does not, so the unit looks again.
                self._condition.wait(remaining if withdraw_when is None
                                     else min(remaining, _WRITER_LOOK_SECONDS))
        if withdrawn:
            return _WITHDRAWN
        if refusal is not None:
            if waiting_check is not None:
                waiting_check()
            raise refuse(refusal)
        if starting:
            completion_deadline = checkpoint.budget.deadline
        # The worker owns accepted work's priority; a waiting caller must not park its bulk dependencies.
        # Unkeyed: the store thread runs no pass of its own while it serves, and a dependency may be any pass.
        waiting = (foreground_priority.awaiting_bulk
                   if foreground_priority._holds_a_boundary() else foreground_priority.outside_foreground)
        with waiting(), call_spans.span("store.serve"):
            completed = request.done.wait(max(0.0, completion_deadline - time.monotonic()))
            if not completed and accepted_unit:
                request.done.wait()
                completed = True
        if (not completed and execution != "admit_read" and checkpoint is not None
                and checkpoint.completion_requires_wait()):
            # Audited reads unwind in place. A queued Records read waits only for its disclosure commit.
            # The empty admission unit discloses nothing and can finish reopening the store on its own.
            with waiting():
                request.done.wait()
            if request.error is not None:
                raise request.error
            checkpoint.result_ready()
            completed = True
        if not completed and terminal_read:
            raise TerminalReadUnavailable("terminal_read_not_finished")
        if not completed and read_only:
            # A read changes nothing, so a missed deadline is a retryable refusal, not an uncertain commit.
            if checkpoint is not None:
                checkpoint.result_ready()
            raise self.missed_read()
        if not completed:
            # Receipt first: the open receipt is written before the request is marked abandoned. Then, under the
            # store's condition, `done` and this mark cannot both be missed: a request that ended after the wait but
            # before this check is this caller's own outcome, and one that ends after the mark reaches the completion
            # hook, which settles the receipt, or keeps the input if there is none and the request is refused.
            from .. import write_intake_redeem

            receipt = write_intake.receipt_before_abandon()
            with self._condition:
                completed = request.done.is_set()
                if not completed:
                    request.redeem_owner = write_intake_redeem.detach(self.root)
                    if receipt is not None:
                        request.receipt = receipt
                        if request.attempt is not None:
                            request.attempt.receipted = True
                    elif request.attempt is not None:
                        request.attempt.abandoned = True
            if completed and receipt is not None:
                # The request ended while the receipt was written: this caller settles it with that outcome.
                try:
                    receipt.settle(request.result, request.error, answered=True)
                finally:
                    receipt.release()
        if not completed:
            # Accepted work survives the wait deadline so its outcome and replay remain owned.
            raise refuse(OpError(
                "MUTATION_ACKNOWLEDGEMENT_PENDING",
                "the accepted collection-store operation is still executing and may still commit",
                details={"status": "uncertain", "committed": None},
            ))
        if request.error is not None:
            raise request.error
        return request.result

    def read_beside(self, work, *, initial, collection=None, progress=True, queue=True, records_query=False,
                    sql_profile=None, records_exit=None,
                    row_list=False, borrow=True, title_preflight=None, slot=True, trust_fresh_grant=False):
        """Run a read-only ``work`` on the caller's thread, over a pooled reader of the store's last commit.

        For import status, which must answer while a batch keeps the store thread busy. The
        caller borrows the store as a checkout does, so the writer handle and its readers stay
        open, and passes the same admission (``CollectionStoreRuntime.checkout``). The work runs
        under the views of placement, policy and ownership a store-thread read runs under
        (``_serve``), with a writer over a ``connection.SnapshotHandle``, which refuses every write.
        Where this process holds no admitted writer, the read sends an empty admission unit, whose
        checkout on the store thread opens one, then reads beside it (design D5). Where local processes share
        the lease, such a read therefore takes its turn first (``LeaseManager.peer_turn``). ``collection`` is
        the request's selector: a collection the store keeps in full needs no read of the derived
        file. Work that reads no import progress, as title resolution reads titles alone, passes
        ``progress`` False and skips that file. A background reader passes ``queue`` False: where no
        admitted writer is open it is refused as busy instead, so it never runs on the store thread,
        takes back a lease the store released or reads a takeover's writer that is not admitted. A pass that
        must answer on an idle service passes ``queue`` True (``read_slice``), which runs one short slice
        through the admission unit above.

        An ordinary Records query uses its query session for the store snapshot too. ``row_list`` binds the read to
        the Records deadline, row-visit allowance and lifetime on either snapshot route; ``records_query`` also
        reads on the detached Records snapshot under its release proof (a Records query is both). ``borrow`` False is the
        snapshot route of every store read (design D2). It takes no writer checkout. Inside the reader gate,
        the writer's pool can lend an idle reader to successive requests for their checks and ordinary read
        bodies. The query engine uses a private connection for its temporary tables.
        A read that may queue first waits, to its acceptance deadline, for the saves of its connection
        on this store (``_await_own_writes``), so its snapshot holds them.

        ``records_exit`` is the reason routing found that this Records query's body would leave the detached snapshot
        (`records_snapshot_exit`). A try that the snapshot route would serve then reads by the ordinary release path at
        once, so the body and its receipt run once; a try that the snapshot cannot serve leaves as it would anyway.

        For title preflight, pass the selector and profile. A resolved path routes the request internally.
        An ambiguity names its candidates in the reply and checks their release before emitting a receipt.
        A write's title preflight passes ``slot`` False: it is one bounded catalogue read for a
        write, so it takes no store-read slot and never waits behind its client's reads (design D6).
        ``trust_fresh_grant`` lets a write's reply admit beside the writer on a fresh local grant.
        """
        # The span carries the asking site and the counts `call` records, so a read moved beside the queue
        # stays attributable; a fallback onto the store thread also records its own `store.call` span.
        # A read beside never wakes maintenance; `served` becomes 1 once the snapshot route answers it.
        fields = {"pages": getattr(work, "pages", 1), "refused": 0, "wake": 0, "served": 0}
        from ..cli_ops import OpError, _AuditBudgetExhausted
        from .source_dependencies import request_server

        on_path = call_spans.MCP_CALL_TOKEN.get() is not None
        name = (f"store.read_beside@{_call_site(sys._getframe(1))}"[:call_spans.NAME_MAX_CHARS] if on_path
                else "store.read_beside")
        turn = self.manager.peer_turn() if queue else nullcontext()
        with turn, call_spans.span(name, fields), ExitStack() as bounds:
            deadline = None
            # The read's slot sits in its own stack, so a pause between two tries can give it back (design D6).
            held = bounds.enter_context(ExitStack())
            try:
                entry = time.monotonic()
                initial_checkpoint = request_budget.current_checkpoint()
                acceptance = self._deadlines(entry, initial_checkpoint)[2]
                lock_waits = _LeaseLockWaits(acceptance - entry, self._owner)
                if (queue and slot and (records_query or not borrow)
                        and reader_gate.current() is None
                        and threading.current_thread() is not self.thread
                        and request_server() is not self):
                    # A snapshot cannot hold a save of this caller that the store thread runs or
                    # has queued. A read inside a store request or another read is that save's own.
                    self._await_own_writes(acceptance, collection)
                borrowed = borrow and not records_query
                if queue and borrowed:
                    # A read that borrows the checkout waits out a store handoff as the queue does, to the same
                    # deadline, before a Records budget starts. The snapshot route waits only for a move of the lease.
                    self._await_admission(acceptance, initial_checkpoint)
                if not borrow:
                    with call_spans.span("store.snapshot_prepare"):
                        self._prepare_snapshot_attempt(acceptance)
                if slot and (records_query or not borrow):
                    # Before the Records allowance starts, so waiting for a slot never spends query time.
                    held.enter_context(self._read_slot(until=acceptance))
                if records_query or row_list or sql_profile:
                    from ..query_engine import runtime as query_runtime

                    deadline = query_runtime.Deadline(query_runtime.PROFILES[sql_profile or "records"]["timeout_ms"])
                    deadline.records = not sql_profile
                    bounds.enter_context(query_runtime.deadline_scope(deadline))
                    # A second SQL copy and its release must fit the first attempt's budget.
                    check = deadline.release_checkpoint() if sql_profile else deadline.admission_checkpoint()
                    bounds.enter_context(request_budget.checking(check))
                exits = []
                # All the tries of one read end together at its lifetime (design D6): a Records or Planning query
                # keeps the Records deadline. Another read keeps its completion budget until it gets a read
                # lifetime of its own (task 3.2): for an MCP read, its request budget less the delivery reserve.
                until = (deadline.wall_until() if deadline is not None
                         else self._deadlines(entry, initial_checkpoint)[1])
                inherited = request_budget.current_checkpoint()
                if (title_preflight is not None or not borrow and deadline is None
                        and (inherited is None or not inherited.bound_disclosure)):
                    if inherited is not None:
                        until = min(until, time.monotonic() + inherited.remaining())
                    # This read runs on its caller's thread, so a coordinator sample waits within the read's own
                    # allowance for the sole slot that another read holds, as a Records query does under its
                    # admission checkpoint. A read queued for the store thread refuses at once instead, so that it
                    # never holds the thread and the writes queued behind it (`request_budget.ReadCheckpoint.queued`).
                    check = request_budget.ReadCheckpoint(
                        request_budget.RequestBudget(seconds=until - time.monotonic()), bound_disclosure=True,
                        bound_store_reads=True, wait_for_coordinator_slot=True,
                    )
                    # A lookup waits out a brief store lock as the store opens, as a Records query does; the wait
                    # is bounded by the allowance and holds no slot, so it never queues a write behind a read.
                    check.waits_for_store_locks = True
                    bounds.enter_context(request_budget.checking(check))
                refreshed = []
                kept_changing = "the collection kept changing until this read's deadline"
                answer = self._read_beside(work, initial=initial, collection=collection, progress=progress,
                                           queue=queue, records_query=records_query, records_read=records_query,
                                           exits=exits, borrow=borrow, trust_fresh_grant=trust_fresh_grant,
                                           refreshed=refreshed, title_preflight=title_preflight,
                                           accept_until=acceptance, lock_waits=lock_waits, records_exit=records_exit)
                attempt = sent = 0
                withdrawn = False
                refreshing = False
                while answer is _COMMIT_MOVED or isinstance(answer, (_StaleSnapshot, _WriterAdmission)):
                    # A commit moved a collection this read opened a second reader on (design D6). Read again from a
                    # fresh pin until the read's lifetime ends. The pause gives the slot back, so a collection under
                    # constant writes never keeps the readers of the others waiting; it doubles, so a writer that
                    # commits on every try does not cost a full read each time.
                    moved = answer is _COMMIT_MOVED
                    reopen = isinstance(answer, _WriterAdmission)
                    unit_ran = False
                    reached = []
                    refreshing = refreshing or moved or bool(refreshed)
                    held.close()
                    if moved:
                        left = until - time.monotonic()
                        if left <= 0:
                            raise connection.release_changed(kept_changing)
                        time.sleep(min(_REREAD_PAUSE_SECONDS * 2 ** min(attempt, 8), _REREAD_PAUSE_MAX_SECONDS, left))
                        attempt += 1
                        connection.note_read_again("commit_moved")
                    try:
                        if initial is not None and isinstance(answer, _StaleSnapshot):
                            from . import ownership

                            # The routing proof is a source of the release: a fresh try routes by
                            # a fresh one, so a moved binding never fails it twice.
                            initial = ownership.fresh_proof(self.root)
                        if reopen:
                            acceptance = min(acceptance, until)
                            # The units wait outside the read's own allowance, so their
                            # deadline, not a Records timeout, ends a wait for a writer (D8).
                            with request_budget.checking(None):
                                while answer.open_writer:
                                    if sent:
                                        # After a unit that ran, the next one pauses first, as
                                        # a reread does, so units that leave no writer keep to
                                        # a pace on the store thread.
                                        pause = _REREAD_PAUSE_SECONDS * 2 ** min(sent - 1, 8)
                                        left = acceptance - time.monotonic()
                                        if left > 0:
                                            time.sleep(min(pause, _REREAD_PAUSE_MAX_SECONDS, left))
                                        if time.monotonic() >= acceptance:
                                            raise self._no_snapshot_writer()
                                    # A unit that another request's checkout made needless is
                                    # withdrawn once. The next unit runs, so a writer that
                                    # keeps failing admission ends the tries.
                                    unit_ran = self._open_snapshot_writer(
                                        acceptance, withdraw=not withdrawn)
                                    withdrawn = withdrawn or not unit_ran
                                    sent += unit_ran
                                    # A unit that ran and left no writer sends the next one (D5).
                                    if (not unit_ran
                                            or self._snapshot_writer_admitted(rechecked=True)):
                                        break
                            if sent and time.monotonic() >= acceptance:
                                # No wait for the lease or a reader slot starts past the deadline.
                                raise self._no_snapshot_writer()
                        else:
                            acceptance = min(until, self._deadlines(
                                time.monotonic(), request_budget.current_checkpoint(),
                            )[2])
                        if borrowed:
                            # A borrowing read waits out a handoff, as its first try did.
                            self._await_admission(acceptance, None)
                        else:
                            self._prepare_snapshot_attempt(acceptance)
                            if slot:
                                held.enter_context(self._read_slot(until=acceptance))
                        answer = self._read_beside(
                            work, initial=initial, collection=collection, progress=progress, queue=queue,
                            records_query=False if moved else answer.records_query, records_read=records_query,
                            exits=exits,
                            borrow=borrowed, trust_fresh_grant=trust_fresh_grant,
                            refreshing=refreshing, refreshed=refreshed, title_preflight=title_preflight,
                            accept_until=acceptance, lock_waits=lock_waits, unit_ran=unit_ran,
                            reached=reached, records_exit=records_exit)
                    except (request_budget.ReadBudgetExhausted, _AuditBudgetExhausted) as spent:
                        from ..governance import store as governance_store

                        if isinstance(spent, governance_store.GovernanceStoreBusy):
                            raise  # a lock on the governance store, not the moving commit, stopped this try
                        # The deadline ended inside a try that a commit made necessary: the read did not time out
                        # on its own work, the collection kept changing under it.
                        if moved:
                            raise connection.release_changed(kept_changing) from None
                        # A try after the read's units that the deadline ends before it reaches a
                        # writer, while none is open: the read spent its time waiting for one (D8).
                        if (reopen and sent and not reached and time.monotonic() >= acceptance
                                and not self._snapshot_writer_admitted(rechecked=True)):
                            raise self._no_snapshot_writer() from None
                        raise
                    except OpError as error:
                        # The lifetime ends such a try as `QUERY_TIMEOUT` (the query's own
                        # bound), `QUERY_BUSY` (no slot for the next try) or
                        # `COLLECTION_STORE_BUSY` (no lease lock for it) at the same instant:
                        # the collection kept changing under it.
                        ended = ("QUERY_TIMEOUT", "QUERY_BUSY", "COLLECTION_STORE_BUSY")
                        if moved and error.code in ended and time.monotonic() >= until:
                            raise connection.release_changed(kept_changing) from None
                        # A writer that looks open keeps the wait's own answer, such as a full
                        # reader gate's.
                        if (reopen and sent and not reached and error.code in ended
                                and time.monotonic() >= acceptance
                                and not self._snapshot_writer_admitted(rechecked=True)):
                            raise self._no_snapshot_writer() from None
                        raise
                fields["served"] = int(not exits)
                return answer
            except (request_budget.ReadBudgetExhausted, _AuditBudgetExhausted) as error:
                fields["refused"] = 1
                from ..governance import store as governance_store

                if isinstance(error, governance_store.GovernanceStoreBusy):
                    raise connection.stopped_read(error) from None
                if sql_profile:
                    from ..query_engine import route, sql_copy

                    refusal = sql_copy.cost_limit("the SQL read exceeded its release budget", profile=sql_profile)
                    raise OpError(refusal.code, refusal.message, details=route.details(refusal)) from None
                if deadline is not None:
                    error = deadline.expired() or query_runtime.QueryError("QUERY_TIMEOUT")
                    refusal = query_runtime.records_refusal(error, deadline)
                    raise OpError(refusal.code, refusal.reason, details=refusal.details) from None
                if title_preflight is not None:
                    raise connection.read_allowance_spent("the collection title could not be released within its allowance") from None
                if not borrow:
                    raise connection.read_allowance_spent("the store read could not be released within its allowance") from None
                raise
            except BaseException:
                fields["refused"] = 1
                raise

    def _prepare_snapshot_attempt(self, until):
        # A lease move or an unopened store can wait without using a reader slot. No wait for
        # page derivation: a read on this route reads committed collection rows, and a check of a
        # page whose rows still derive reads its stored bytes (design D10).
        entry = time.monotonic()
        admission = request_budget.ReadCheckpoint(
            request_budget.RequestBudget(seconds=until - entry, entry=entry),
            bound_store_reads=True,
        )
        with request_budget.checking(admission):
            try:
                self.manager.admit_snapshot_read(until)
            except request_budget.ReadBudgetExhausted:
                # Only the wait for the lease's lock spends this allowance, and a coordinator
                # call on the lease holds that lock. The read has not started its own allowance.
                raise connection.busy(_LEASE_LOCK_BUSY) from None
        if self.runtime is None and not self.await_open(until=until):
            raise self.unserved()

    def _snapshot_writer_admitted(self, *, rechecked=False):
        """Whether a writer looks admitted, read without the lease's lock.

        The read's next try proves it under that lock. During a takeover, a writer counts once a
        unit ``rechecked`` it, or while reads may go on beside it with no recheck (design D5).
        """
        runtime, manager = self.runtime, self.manager
        if runtime is None:
            return False
        token, handle = manager._fencing_token, runtime._handle
        return (token is not None and handle is not None and not handle._closed
                and runtime._writer_token == token
                and not manager._store_lease_moving and not manager._store_closed
                and (rechecked or not runtime._bootstrap or runtime._admitted_token == token
                     or runtime.reads_pending_takeover(token)))

    @staticmethod
    def _no_snapshot_writer():
        return connection.busy(
            "the collection store had no writer ready for this read before its deadline; "
            "send the same read again")

    def _open_snapshot_writer(self, until, *, withdraw):
        """Send one empty admission unit within the read's acceptance window; whether it ran.

        With ``withdraw``, the unit leaves the queue untaken once another request's checkout
        admits a writer, such as the first save after an idle release. The read then goes on
        beside that writer, not behind the save.
        """
        from ..cli_ops import OpError

        try:
            look = self._snapshot_writer_admitted if withdraw else None
            return self.call(lambda: None, wake_maintenance=False, read_only=True,
                             _execution="admit_read", _accept_until=until,
                             _withdraw_when=look) is not _WITHDRAWN
        except OpError as error:
            if error.code == "WRITER_FENCED":
                raise connection.busy(
                    "the store's writer lease moved before the read could be released; send the same read again"
                ) from None
            if error.code == "COLLECTION_STORE_BUSY" and time.monotonic() >= until:
                # The queue took or finished no unit by the deadline. A refusal of the unit's own,
                # such as a collection create that is still publishing, keeps its message.
                raise self._no_snapshot_writer() from None
            raise

    @contextmanager
    def _read_slot(self, *, until=None):
        """One slot of the store's reader gate for the whole snapshot read, reruns beside the store included.

        A read inside a store read reuses the outer slot. Otherwise the read waits for a free slot, in FIFO
        order, up to its acceptance deadline, or ``until`` (a ``time.monotonic`` instant) when that comes first,
        and never queues for the store thread: a read with no slot then answers ``QUERY_BUSY``
        (design D6), or the refusal of what closed the gate: the WAL copy (D7) or an adoption (D15).
        """
        if reader_gate.current() is not None:
            yield
            return
        path = connection.store_path(self.root)
        gate = reader_gate.gate_for(path)
        wait_until = until if until is not None else self._deadlines(time.monotonic(), request_budget.current_checkpoint())[2]
        with call_spans.span("store.reader_wait"):
            slot = gate.take_store_read(client=reader_gate.request_client(),
                                        until=wait_until)
        if slot is None:
            raise connection.readers_busy("the store's readers are in use; send the same read again shortly")
        # A writer's idle readers close with its handle before file replacement.
        # Without a writer, all readers still close before this slot is given back.
        with slot, reader_gate.holding(slot), connection.read_readers(reader_pool(self.root, path)):
            yield

    def _read_beside(self, work, *, initial, collection, progress, queue, records_query, records_read, exits,
                     accept_until, lock_waits, borrow=True, trust_fresh_grant=False, refreshing=False, refreshed,
                     title_preflight=None, unit_ran=False, reached=None, records_exit=None):
        """One try of ``read_beside``. ``refreshing`` makes it a rerun, which never queues for the store thread.

        ``refreshed`` is shared by every try of one read, and holds a mark once a stale release gave the read its
        one fresh snapshot (design D4): a second stale release ends the read, whichever route runs it.
        ``unit_ran`` marks the try after the read's empty admission unit ran on the store thread.
        ``reached`` takes a mark once the try has an admitted writer to read beside.
        ``records_read`` marks every try of a Records query, including a rerun on the ordinary release path
        (`read_inside`) and a try after a commit moved, which clear ``records_query``.
        """
        from ..cli_ops import OpError
        from ..collection_refs import TitleAmbiguity
        from ..governance import connector_boundary, lifecycle, policy
        from ..governance.authorization_request import require_current_wire_origin
        from ..vault_store import mode as vault_store_mode
        from ..vault_store import read as vault_store_read
        from ..writer_lease import lease_lock_waits, progress_check
        from . import capability, derived_rows, ownership
        from .governance import _StaleQueryHistoryProjection
        from .preview import preview_store

        if self.runtime is None and not self.await_open(until=accept_until):
            raise self.unserved()
        manager, runtime = self.manager, self.runtime

        def ordinary(scope, reason, *, bounded_records=False, rules_changed=None, admission=None):
            scope.close()
            if (slot := reader_gate.current()) is not None:
                slot.release()  # a read that queues holds no reader while it waits for the store thread
            if refreshing:
                # A rerun never queues, so each exit refuses for its own cause (design D8): no free reader, a change
                # of the rules, or a collection that no longer suits this route. `COLLECTION_STORE_BUSY` stays with
                # the lease.
                raise connection.release_changed(
                    rules_changed or f"the collection changed so that this read could not stay on the last commit "
                                     f"({reason}); send the same read again")
            if not queue:
                raise connection.busy(
                    "the store has no open writer to read beside, and this read never queues",
                    admission=admission,
                )
            connection.note_read_exit(reason)
            exits.append(reason)
            if records_read and not bounded_records:
                # The snapshot cannot serve this Records read at all, or not for this caller's release, so the store
                # thread runs it as an ordinary query, with that query's own deadline and row visits. An exit of the
                # read's rerun (`read_inside`) or of a later try queues here too, under this bound. The queue bounds
                # its wait as it bounds any unchecked read. The allowance ends when the caller stops waiting, at that
                # bound, and the caller leaves with the queue's answer unless the read has begun to commit its
                # disclosure. The allowance is queued, so the thread never waits for the governance store's lock, and it
                # bounds store reads, so a coordinator sample takes the passive slot without waiting. The queued Records
                # allowance would refuse every caller but the owner.
                from ..governance import store as governance_store

                now = time.monotonic()
                store_check = request_budget.ReadCheckpoint(
                    request_budget.RequestBudget(seconds=self._deadlines(now, None)[1] - now, entry=now),
                    bound_disclosure=True, bound_store_reads=True, waits_for_store_locks=True, queued=True,
                    leaves_at_deadline=True,
                )
                try:
                    with request_budget.checking(store_check):
                        return self.call(work, wake_maintenance=False, read_only=True, initial=initial)
                except request_budget.ReadBudgetExhausted as error:
                    # The allowance is only the queue's bound, so the read that it ends gets the queue's answer.
                    if isinstance(error, governance_store.GovernanceStoreBusy) or store_check.remaining() > 0:
                        raise
                    raise self.missed_read() from None
            elif records_query:
                from ..query_engine import runtime as query_runtime

                # Every caller falls back before charging a row visit. The store thread's take starts the
                # fallback's allowance, as it did for every ordinary query, so queue wait never spends query time.
                store_check = query_runtime.current_deadline().queued_checkpoint()
            else:
                # A read that is not a Records query keeps its allowance on the store thread in the form that never
                # holds that thread waiting for a slot or a lock (`request_budget.ReadCheckpoint.queued`). The queued
                # Records allowance is not that form: the release under it serves only the owner's whole release and
                # refuses any other caller.
                store_check = request_budget.checkpoint_for_queue()
            with request_budget.checking(store_check):
                return self.call(work, wake_maintenance=False, read_only=True, initial=initial)

        def read_inside(scope, reason):
            # A query that the Records snapshot proof does not cover needs the ordinary release path, which
            # reads the same commit on this thread as it would on the store thread. The read keeps one Records deadline,
            # row visits included (design D11): what the first attempt visited stays charged to
            # the rerun.
            connection.note_read_inside(reason)
            scope.close()
            return self._read_beside(
                work, initial=initial, collection=collection, progress=progress, queue=queue,
                records_query=False, records_read=records_read, exits=exits, borrow=False, refreshing=refreshing,
                refreshed=refreshed, accept_until=accept_until, lock_waits=lock_waits,
                unit_ran=unit_ran)

        holder = f"{READ_BESIDE_HOLDER}@{_call_site(sys._getframe(1))}"
        # The snapshot route can borrow a pooled reader without a writer checkout (design D2).
        borrow = borrow and not records_query
        snapshot_release = not borrow and not records_query and title_preflight is None
        restricted = False
        unproven = None
        with ExitStack() as scope:
            scope.enter_context(state_paths.resolution_scope())
            if not borrow and not title_preflight:
                from .. import access
                from ..governance.authorization_request import current_records_release
                from ..governance.principal import effective_principal

                with call_spans.span("store.policy_proof"):
                    access_state = access.bounded_policy_state(self.root)
                    # A check that ran out of time raises from its own checkpoint. True names a proved empty
                    # policy, False known governance and None a policy that the check could not prove, such as
                    # past its entry cap or at an unfamiliar entry.
                    empty_policy = scope.enter_context(policy.bounded_empty_release_policy(self.root))
                    who = effective_principal()
                    wire = current_records_release() if records_query else None
                    # A release that can differ by row, by path or by connector reads by the ordinary release path,
                    # on the read's own snapshot (design D5): the Records snapshot proof covers only the owner's
                    # uniform release. A delegated session, a lifecycle marker and a policy or Access rules that the
                    # bounded check cannot prove read there too. The read first takes the owner's admission and
                    # collection check below.
                    restricted = records_query and (empty_policy is not True or access_state is None
                                                    or access_state[1]["excluded"]
                                                    or not self.permits_records_snapshot()
                                                    or wire is not None and not wire.before[1]
                                                    or not lifecycle.receipt_markers_absent(self.root,
                                                                                            request_budget.checkpoint))
                    if access_state is not None:
                        scope.enter_context(access.bind_bounded_policy(self.root, access_state))
                if snapshot_release:
                    decided = True
                    with call_spans.span("store.release_decision"):
                        from . import unproven_release

                        connector_stamp = connector_boundary.release_stamp(self.root)
                        try:
                            # A release policy is part of what the release decided: its stamp is compared again
                            # under the receipt's transaction (design D4).
                            policy_stamp = (policy.disclosure_authority_stamp(self.root, who, session_unproven=True)
                                            if empty_policy is False else None)
                            policy_unproven = empty_policy is None or empty_policy is False and policy_stamp is None
                            # A policy or Access rules that the bounded check cannot prove decide under the whole
                            # policy and Access file, and the release proves them in two phases (design D4).
                            unproven = (scope.enter_context(unproven_release.decide(
                                self.root, who, policy_unproven=policy_unproven, access_state=access_state))
                                if policy_unproven or access_state is None else None)
                        except policy.SessionReleaseUnproven:
                            decided = False
                        else:
                            if unproven is not None and unproven.access_state is not None:
                                access_state = unproven.access_state
                                scope.enter_context(access.bind_bounded_policy(self.root, access_state))
                            session_decisions = scope.enter_context(policy.recording_session_decisions())
                    if not decided:
                        # A session part that no fixed value names fails alike on every try, so the read queues,
                        # where the store thread decides (task 4.7). Outside the span: `ordinary` runs the whole read.
                        return ordinary(scope, "release_policy_unproven",
                                        rules_changed="the release policy changed while this read ran")
            checkout = scope.enter_context(ExitStack())
            handle = None
            # A runtime that is not yet reporting resolves its takeover in a checkout on the store
            # thread, which the read's empty admission unit opens. A pending takeover that a unit
            # rechecked, or that needs no recheck yet, admits the token for reads, and the read
            # proves that admission under the lease's lock (D5). A background read sends no unit, so
            # it keeps off the writer of a takeover that the store has not admitted.
            opening = runtime is None or (
                not unit_ran and runtime._bootstrap
                and not runtime.reporting_ready(manager._fencing_token)
                and (not queue or not runtime.reads_pending_takeover(manager._fencing_token))
            )
            token = None

            def admitted_handle(token):
                """The open writer handle this token reads beside, else None."""
                handle = runtime._handle
                if token is None or handle is None or handle._closed or runtime._writer_token != token:
                    return None
                try:
                    if refreshed:
                        # The release that refused this read's first try may have found no fresh grant.
                        manager.renew_lapsed_grant(token, lock_waits.holding)
                    if borrow:
                        # A write's reply trusts a fresh grant: its leaf just committed under this token after a
                        # fence check that asked the coordinator, and its snapshot refuses every store write.
                        with progress_check() if trust_fresh_grant else nullcontext():
                            runtime._admit(token, reads=True)
                    else:
                        # A snapshot read bounds its waits for the lease's lock. Its admission
                        # trusts a fresh local grant: its release asks the coordinator before the
                        # page leaves (D4).
                        with lease_lock_waits(lock_waits.holding), progress_check():
                            runtime._admit(token, reads=True)
                except OpError as error:
                    if error.code != "WRITER_FENCED":
                        raise
                    return None  # the store thread's checkout reacquires, as it does for any read
                return handle

            # Retirement closes idle readers and lets each active lend finish without waiting for it.
            if not opening:
                if borrow:
                    capability.require_not_disabled(self.root)
                    with request_budget.store_read_lock(manager._lock):
                        # A new borrow waits out a settlement's drain, as a release pin does (D15).
                        if not runtime.await_retire_drain(accept_until):
                            raise runtime.drain_refusal()
                        checkout.enter_context(manager._collection_store_checkout(
                            wait_for_publication=request_budget.store_read_checkpoint() is None))
                    # A rollback between the first check and borrowing must also refuse this read, as in ``checkout``.
                    capability.require_not_disabled(self.root)
                    with request_budget.store_read_lock(manager._lock):
                        token = manager._fencing_token
                else:
                    with call_spans.span("store.snapshot_admit"), lock_waits.holding(manager._lock):
                        try:
                            token = manager.admit_snapshot_read(time.monotonic())
                        except OpError as error:
                            if error.code == "COLLECTION_STORE_BUSY":
                                # Leave the slot before waiting for a lease that started
                                # moving during admission.
                                return _WriterAdmission(records_query, open_writer=False)
                            raise
                    # One rollback check after admission, as a borrow checks after its checkout.
                    with call_spans.span("store.snapshot_capability"):
                        capability.require_not_disabled(self.root)
                with call_spans.span("store.writer_handle"):
                    handle = admitted_handle(token)
                if handle is not None and reached is not None:
                    reached.append(True)
            # A background read, which never queues, is refused where no writer is admitted.
            if handle is None and borrow and not queue:
                if self._idle_released():
                    admission = "store_idle_release"
                elif opening:
                    admission = "store_bootstrap"
                else:
                    admission = (
                        "store_idle_release" if token is None else "store_writer_unavailable"
                    )
                return ordinary(scope, "no_admitted_writer", bounded_records=records_query,
                                admission=admission)
            if handle is None:
                # No admitted writer: the lease was released when the store went idle, or the
                # takeover is still pending. One empty request opens the store thread's checkout,
                # which takes the lease again or resolves the takeover, and the read goes on beside
                # the thread, on either route. A unit that ran and left no writer sends the next
                # one, until the acceptance deadline (D8).
                return _WriterAdmission(records_query)
            entry = None if initial is None or collection is None else initial.selected(self.root, collection)
            if records_query and entry is None:
                # The queued Records allowance serves only the owner's whole release, so a restricted read queues as
                # a read that the snapshot cannot serve at all, under the ordinary release.
                return ordinary(scope, "collection_not_routed", bounded_records=not restricted)
            if not records_query:
                scope.enter_context(policy.request_policy_snapshot())
            query = None
            query_scope = None
            if records_query:
                from ..query_engine import runtime as query_runtime

                deadline = query_runtime.current_deadline()
                try:
                    request_budget.checkpoint()
                    query_scope = scope.enter_context(ExitStack())
                    with call_spans.span("store.snapshot_open"):
                        query_scope.enter_context(connection.pinned_read(runtime.path, holder))
                        query = query_scope.enter_context(query_runtime.query_snapshot(
                            runtime.path, limits=query_runtime.QueryLimits(profile="records"), deadline=deadline,
                            wait_for_lock=False))
                    reader = query.connection
                    # A cold items catalogue or held-row census enumerates subjects
                    # before query admission. Keep both on the ordinary path.
                    with call_spans.span("store.snapshot_eligible"):
                        qualified = connection.records_snapshot_eligible(reader, entry["collection_id"])
                        snapshot_store_id = self._store_ids(reader)[0]
                    request_budget.checkpoint()
                except sqlite3.OperationalError as error:
                    if query_runtime._sqlite_refusal(error).code != "QUERY_BUSY":
                        raise
                    raise connection.readers_busy("no snapshot reader was free; send the same read again") from None
                except query_runtime.QueryError as error:
                    if error.code == "QUERY_BUSY":
                        raise connection.readers_busy("no snapshot reader was free; send the same read again") from None
                    refusal = query_runtime.records_refusal(error, deadline)
                    raise OpError(refusal.code, refusal.reason, details=refusal.details) from None
                # Derived and typed-v1 collections queue for every caller until S3 moves them. A collection
                # that the snapshot route reads whole, and a restricted read of any collection, read by the
                # ordinary release path on this commit (design D5).
                off_route = None if qualified else (
                    connection.records_snapshot_exit(reader, entry["collection_id"])
                    or connection.RecordsSnapshotIneligible("collection_not_served"))
                if off_route is not None and not off_route.beside:
                    return ordinary(scope, off_route.reason, bounded_records=not restricted)
                if restricted or off_route is not None:
                    return read_inside(scope, "restricted_release" if restricted else off_route.reason)
                if records_exit is not None:
                    # Only here, once the snapshot proved it could serve this collection: one it cannot serve leaves
                    # above, some for the store thread, which the ordinary path on this thread must not replace.
                    return read_inside(scope, records_exit)
            else:
                with call_spans.span("store.snapshot_open"):
                    scope.enter_context(connection.pinned_read(runtime.path, holder))
                    reader = scope.enter_context(
                        connection.store_reader(runtime.path, handle.readers if borrow else None))
            with call_spans.span("store.snapshot_bind"):
                # Read before the snapshot begins; a selection this proof cannot name reads the derived file.
                derived = (not records_query and progress
                           and (entry is None or derived_rows.is_derived(reader, entry["collection_id"])))
                production = runtime._session is not None and runtime._session.production
                snapshot = connection.SnapshotHandle(
                    runtime.path, reader, handle, derived=derived, query_snapshot=query,
                    release_query_reader=query_scope.close if query_scope is not None else None,
                    own_reader=not borrow,
                )
                scope.enter_context(preview_store(self.root, snapshot, production=production))

            def current_query_writer():
                with lock_waits.holding(manager._lock):
                    # The lend survives retirement and reopening of the writer under the same lease.
                    return (manager._fencing_token == token and not manager._stop.is_set()
                            and not manager._store_closed and not manager._store_lease_moving)

            def verify_lease_held():
                capability.require_not_disabled(self.root)
                if not current_query_writer():
                    raise authority_changed()
                return True

            def verify_query_authority():
                if not current_query_writer():
                    raise authority_changed()
                try:
                    with lease_lock_waits(lock_waits.holding):
                        runtime._admit(token, reads=True)
                except OpError as error:
                    if error.code != "WRITER_FENCED":
                        raise
                    raise authority_changed() from None
                return verify_lease_held()

            def verify_release_writer():
                # The snapshot must be of the store this read was routed to, not of one that replaced it at the path.
                if runtime._identity is not None and snapshot_store_id != runtime._identity[0]:
                    raise authority_changed()
                if manager.config.enabled:
                    # Take a current coordinator sample after receipt preparation, before the local pin.
                    try:
                        with request_budget.checking(deadline.admission_checkpoint()):
                            with lease_lock_waits(lock_waits.holding):
                                manager.validate_fencing_token(token)
                    except OpError as error:
                        if error.code != "WRITER_FENCED":
                            raise
                        # The lease moved or was taken over during the read: its authority changed, as at the pin.
                        raise authority_changed() from None

            def authority_changed():
                """The first change withholds the page and lets one fresh snapshot decide; the second ends the read."""
                if refreshed:
                    return connection.release_changed("writer authority changed again before the Records release")
                from .governance import _StaleQueryHistoryProjection

                return _StaleQueryHistoryProjection("COLLECTION_NOT_FOUND", "collection was not found")

            drain_awaited = False

            def await_settlement_drain():
                """Wait out a settlement's drain of release pins, with the manager lock held (D15).

                The read's own deadline ends the wait first, as busy: the store held the read.
                """
                nonlocal drain_awaited
                from ..query_engine import runtime as query_runtime

                query = query_runtime.current_deadline()
                ends = [] if query is None else [query.wall_until()]
                if (check := request_budget.current_checkpoint()) is not None:
                    ends.append(time.monotonic() + check.remaining())
                if not runtime.await_retire_drain(min(ends, default=None)):
                    raise runtime.drain_refusal()
                drain_awaited = True

            def prove_unproven_walk():
                """The first phase of a release that the bounded check could not prove (design D4): the walk of the
                policy files and the read of the Access file, before the receipt and outside the release pin."""
                if unproven is None:
                    return
                with (state_paths.outside_resolution_scope(), state_paths.resolution_scope(),
                      policy.outside_request_policy_snapshot()):
                    current = unproven.walk_current()
                if not current:
                    raise _StaleQueryHistoryProjection("COLLECTION_NOT_FOUND", "collection was not found")

            def release_drain():
                """Wait out a settlement's drain before the release's receipt append, which holds
                the vault's receipt lock: the pin taken inside the append then waits no more."""
                prove_unproven_walk()
                with lock_waits.holding(manager._lock):
                    await_settlement_drain()

            @contextmanager
            def pin_release(refusal=authority_changed):
                with lock_waits.holding(manager._lock):
                    if not drain_awaited:
                        await_settlement_drain()
                    if not current_query_writer():
                        raise refusal()
                    manager._store_release_pins += 1
                try:
                    yield
                finally:
                    with manager._store_condition:
                        manager._store_release_pins -= 1
                        manager._store_condition.notify_all()

            def admit_release(refusal=authority_changed):
                with lock_waits.holding(manager._lock):
                    if not current_query_writer() or manager.config.enabled and not manager._grant_fresh():
                        raise refusal()

            snapshot_released = False

            def release_policy_current():
                """Whether the release policy is the one this read decided under: the empty policy, the same
                stamp read through the receipt's own transaction when the receipt holds one, or the fixed
                inputs of a policy that the bounded check could not prove."""
                if unproven is not None and unproven.policy is not None:
                    return unproven.policy_current(session_decisions)
                if policy_stamp is None:
                    with policy.bounded_empty_release_policy(self.root) as empty:
                        return bool(empty)
                from ..governance import store as governance_store

                stamp = policy.disclosure_authority_stamp(
                    self.root, who, connection=governance_store.receipt_policy_connection(self.root),
                )
                return stamp == policy_stamp and policy.session_decisions_current(stamp, session_decisions)

            def access_current():
                if unproven is not None and unproven.access_state is not None:
                    return unproven.access_current()
                current = access.publication_policy_snapshot(self.root)
                return current is not None and current.fingerprint == access_state[0]

            def recheck_snapshot_release():
                with (state_paths.outside_resolution_scope(), state_paths.resolution_scope(),
                      policy.outside_request_policy_snapshot()):
                    if (not release_policy_current() or not access_current()
                            or unproven is not None and not unproven.areas_current()
                            or connector_boundary.release_stamp(self.root) != connector_stamp
                            or not lifecycle.pinned_tombstones_current(self.root, tombstones)):
                        raise _StaleQueryHistoryProjection("COLLECTION_NOT_FOUND", "collection was not found")
                    with connection.store_reader(runtime.path) as fresh:
                        fresh.execute("BEGIN")
                        if self._store_ids(fresh) != pinned_identity or not snapshot.release_contributors_current(fresh):
                            raise _StaleQueryHistoryProjection("COLLECTION_NOT_FOUND", "collection was not found")
                    admit_release()

            @contextmanager
            def admit_snapshot_release(read_scope):
                nonlocal snapshot_released
                prove_unproven_walk()  # once, before the pin, where the receipt found no drain to run it
                with pin_release():
                    request_budget.checkpoint()
                    # The login lookup may wait while the local policy, lease or store advances,
                    # so every check of the release follows it: one recheck after the last wait
                    # proves the release.
                    require_current_wire_origin()
                    read_scope.finish()
                    recheck_snapshot_release()
                    request_budget.checkpoint()
                    yield
                    snapshot_released = True

            snapshot.refreshing = bool(refreshed)
            if records_query:
                snapshot.verify_release_writer = verify_release_writer
                snapshot.pin_release = pin_release
                snapshot.admit_release = admit_release

            if initial is not None or not borrow:
                # Every snapshot read ends with the lease check, whether or not routing proved the binding first: a read
                # with no proof (title lookup, the curation reads) proves it when its body asks, and is released after.
                with call_spans.span("store.ownership_scope"):
                    ownership_scope = scope.enter_context(ownership.read_scope(
                        self.root, initial=initial,
                        verify=None if borrow else verify_query_authority,
                        records_snapshot=snapshot if records_query else None,
                        snapshot_release=admit_snapshot_release if snapshot_release else None,
                        release_drain=None if borrow else release_drain,
                        own=not borrow,
                    ))
            if records_query:
                checkout.close()
                try:
                    return work()
                except connection.RecordsSnapshotIneligible as exit:
                    if exit.beside:
                        return read_inside(scope, exit.reason)
                    if snapshot.query_deadline is not None and snapshot.query_deadline.records_visits:
                        raise connection.readers_busy("Records needs another reader to finish this query") from None
                    return ordinary(scope, exit.reason, bounded_records=True)
                except _StaleQueryHistoryProjection:
                    # Also before the query began: a create that ended after routing refuses its collection there.
                    if refreshed:
                        raise connection.release_changed(
                            "the collection changed again before the query could be released") from None
                    refreshed.append(True)
                    return _StaleSnapshot(True)
            if snapshot_release:
                # Every read of the vault's tombstones in the body answers from this one snapshot, which the release
                # compares again under the receipt (design D4).
                tombstones = scope.enter_context(lifecycle.pinned_tombstones(self.root))
                if (tombstones.marker_revision is None and lifecycle.FAIL_CLOSED_TOMBSTONE not in tombstones.paths
                        and (tombstones.paths
                             or not lifecycle.receipt_markers_absent(self.root, request_budget.checkpoint))):
                    # Markers whose revision cannot be named, such as below a reparse point on Windows, would fail
                    # every release's recheck; the store thread reads them as it did before task 4.4. An empty set
                    # that the absence check proves reads here, and its release proves the absence again.
                    return ordinary(scope, "lifecycle_markers_unproven")
            # One read transaction, so the job row and every check of it read the same commit.
            with call_spans.span("store.snapshot_pin"):
                reader.execute("BEGIN")
                if not borrow:
                    # Name the commit before the body opens a query session of its own (`connection.session_at_pin`).
                    snapshot.pinned_commit = connection.pin_commit(reader)
            if snapshot_release:
                pinned_identity = self._store_ids(reader)
                scope.enter_context(snapshot.tracks_release())

            if title_preflight:
                from ..governance import egress

                # The first snapshot decides routing. Only the final candidate reply can disclose.
                scope.enter_context(egress.decide_without_receipt(self.root))
            moved = stale = False
            ambiguous = None
            try:
                with ExitStack() as page_scope:
                    if not borrow and page_scope.enter_context(vault_store_mode.read_mode_scope(self.root)):
                        page_scope.enter_context(vault_store_read.page_snapshot_at_pin(self.root, runtime.path, reader))
                    answer = work()
                    if snapshot_release and not snapshot_released:
                        with admit_snapshot_release(ownership_scope):
                            pass
                    if title_preflight:
                        verify_lease_held()  # The routed request proves its own binding before it releases content.
            except TitleAmbiguity as error:
                if not title_preflight:
                    raise
                ambiguous = error
            except connection.CollectionStoreError as error:
                # A read path that writes is a defect of that path (design D3). Until it moves its write out of
                # the read, the read runs on the store thread and its exit reason names the path for the drill.
                if borrow or error.code != "COLLECTION_STORE_SNAPSHOT_READ_ONLY":
                    raise
            except connection.CommitMoved:
                # A commit landed on a collection that a reader opened by this read's body reads, between the
                # read's pin and that reader (design D6). `read_beside` reads again from a fresh pin. Each attempt
                # keeps its own single commit, so the answer is never a mix.
                if borrow:
                    raise
                moved = True
            except _StaleQueryHistoryProjection:
                # The sources of the release changed before it was released (design D4): one fresh snapshot, as on
                # the Records route. It is no commit move, so it never reads again until the deadline.
                if borrow:
                    raise
                if refreshed:
                    raise connection.release_changed(
                        "the release changed again before this read could be answered") from None
                refreshed.append(True)
                stale = True
            else:
                return answer
            finally:
                if reader.in_transaction:
                    reader.execute("ROLLBACK")
            # Its own name: the release closures above read `unproven` when they run.
            title_unproven = False
            if ambiguous is not None:
                try:
                    with pin_release():
                        ownership_scope.require_release_current()
                        title_unproven = not self._release_title_ambiguity(
                            ambiguous, reader, title_preflight, admit_release, verify_query_authority,
                        )
                        if not title_unproven:
                            ownership_scope.finish()
                except _StaleQueryHistoryProjection:
                    refreshed.append(True)
                    stale = True
                except OpError as error:
                    if error.code != "QUERY_RELEASE_CHANGED" or refreshed:
                        raise
                    refreshed.append(True)
                    stale = True
                else:
                    if not title_unproven:
                        raise ambiguous
            if moved:
                scope.close()
                return _COMMIT_MOVED
            if stale:
                return _StaleSnapshot(False)
            if title_unproven:
                return ordinary(scope, "title_release_unproven",
                                rules_changed="the release rules changed while this title was read")
            return ordinary(scope, "read_wrote_store")

    def _release_title_ambiguity(self, error, reader, title_preflight, admit_release, verify_writer):
        """Authorize one candidate list and commit its matching disclosure at the release cutoff.

        True once released. False, before any disclosure, where the state that the cutoff compares
        cannot be read, such as a legacy policy walk past its entry cap: that fails alike on every
        try, so the read queues (design D5). A change of that state during the release still
        withholds the candidates.
        """
        from .. import access, record_governance
        from ..governance import connector_boundary, egress, lifecycle, policy
        from ..governance.authorization_request import require_current_wire_origin
        from ..governance.principal import effective_principal

        root = self.root
        selector, profile, command, arguments = title_preflight
        paths = tuple(error.details["candidates"])
        who = effective_principal()

        def proof_changed():
            return connection.release_changed("the collection title candidates changed before the read could be released")

        with (state_paths.outside_resolution_scope(), state_paths.resolution_scope(),
              policy.outside_request_policy_snapshot(), policy.request_policy_snapshot(),
              egress.disclosure_boundary(root, "record_inspection") as disclosure):
            access_state = access.bounded_policy_state(root)
            policy_state = policy.disclosure_authority_stamp(root, who, title_release=True)
            policy_guard = policy.disclosure_authority_stamp(
                root, who, title_release=True, walk=False,
            )
            connector = connector_boundary.release_stamp(root)
            tombstones = lifecycle.tombstone_snapshot(root)
            if (access_state is None or policy_state is None or policy_guard is None
                    or tombstones.marker_revision is None
                    or lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones.paths):
                return False
            with access.bind_bounded_policy(root, access_state):
                candidates = record_governance.require_current_title_candidates(
                    root, paths, selector=selector, profile=profile,
                )
                egress.postfilter_error(command, error, root, request_kwargs=arguments, released=paths)
            if tuple(error.details.get("candidates", ())) != paths:
                raise proof_changed()

            def recheck(receipt_connection, *, walk):
                with state_paths.outside_resolution_scope(), state_paths.resolution_scope():
                    current_access = access.publication_policy_snapshot(root)
                    if (current_access is None or current_access.fingerprint != access_state[0]
                            or connector_boundary.release_stamp(root) != connector
                            or lifecycle.tombstone_marker_revision(root) != tombstones.marker_revision
                            or not record_governance.title_candidate_manifests_current(root, reader, candidates)
                            or policy.disclosure_authority_stamp(
                                root, who, connection=receipt_connection,
                                title_release=True, walk=walk,
                            ) != (policy_state if walk else policy_guard)):
                        raise proof_changed()
                    admit_release()

            def at_cutoff(receipt_connection=None):
                # The receipt is prepared after the discovery lease check. Sample the live
                # coordinator under the release pin, prove local contributors, recheck the login.
                # That login check waits on the client, so the local proof runs again after it.
                # The second proof skips only the policy-file walk, which keeps it bounded under
                # the receipt lock: a policy write that the guard journal records waits for this
                # receipt transaction.
                verify_writer()
                wire = require_current_wire_origin()
                recheck(receipt_connection, walk=True)
                if wire:
                    require_current_wire_origin()
                    recheck(receipt_connection, walk=False)

            if not egress.emit_boundary_receipt(disclosure, admit_connection=at_cutoff):
                at_cutoff()
        error.released = True
        return True

    def missed_read(self):
        """The retryable refusal of a read that did not finish within its completion deadline."""
        return self._busy_refusal(
            "the collection store did not finish this read within its completion deadline", "own_deadline")

    def derives_soon(self):
        """Whether the thread derives owed rows before it starts work that outlasts a read's wait.

        True while it derives (`_derive_owed`), between turns, and while it runs a request: a turn
        derives first and takes the queue after, and the next turn starts when the request ends.
        False while it runs a unit, a publication step or a tick, which can outlast the read's wait,
        and between two turns that serve the queue first (`_serves_queue_first`): the derivation then
        comes after the queued requests, which a read cannot outwait.
        """
        with self._condition:
            if self._deriving:
                return True
            unit = self._running is not None and self._running.execution in ("unit", "publication")
            return not (unit or self._maintenance_running or self._serves_queue_first())

    def _serves_queue_first(self):
        """Whether the next turn takes the queued requests before it derives the rows that are owed.

        A slice that its deadline cut leaves the queue to be served first, until a slice's worth of serving has
        passed since it ended. A slice that finished the queue yields to nothing. `_derive_owed` and
        `derives_soon` both read this, so a read never waits for a turn that skips derivation.
        """
        from ..vault_store import derivation

        return (bool(self._requests) and self._slice_cut
                and time.monotonic() - self._slice_ended < derivation.SLICE_SECONDS)

    def _own_writes(self, via, client, collection):
        """The writes of the caller's connection that the store thread runs or queued (design D9).

        It walks the queue under its lock and visits each queued or running request once. The number
        of request workers bounds them, so it reads no store and costs no query. An acquisition
        request is not one: it runs beside the store thread for as long as its download, so waiting
        for it would hold every read of its caller as the queue did. A background save is not one either
        (``_Call.outcome_named``): the intake's replay or a filer's save, whose own handle names the outcome. A
        save whose caller left on ``MUTATION_ACKNOWLEDGEMENT_PENDING`` still holds the read, with an open receipt
        or without, until task 6.1's block names it: that receipt promises the outcome on the next call.
        """
        with self._condition:
            return [request for request in self._owed_writes()
                    if _same_writer(request, via, client)
                    and _may_share_collection(request.collection, collection)]

    def _owed_writes(self):
        """Every write that a read of its connection waits for (`_own_writes`), under the condition."""
        return [request for request in (self._running, *self._requests)
                if request is not None and request.client_write and not request.outcome_named
                and not request.done.is_set()]

    def _withdraw(self, request):
        """Take ``request`` off the queue, under the condition, unless the store thread already took it."""
        if request in self._requests:
            self._requests.remove(request)
            self._record_requests.discard(request)
            if request.client_write:
                self._tell_door()

    def _tell_door(self):
        """Tell a read door which writes this thread owes, under the condition, each time that they change."""
        from .. import client_saves

        if client_saves.told():
            client_saves.publish(self.root, [
                client_saves.save(request.connection, request.client, request.collection)
                for request in self._owed_writes()])

    def _await_own_writes(self, until, collection):
        """Wait beside the store thread until the writes of the caller's connection end (design D9).

        The read then takes its snapshot, which holds them. A write that outlasts ``until``, the
        read's acceptance deadline, ends the read with ``QUERY_BUSY``: never rows without it.
        """
        via, client = _request_connection(), reader_gate.request_client()
        pending = self._own_writes(via, client, collection)
        if not pending:
            return
        with call_spans.span("store.own_write_wait"):
            while pending:
                left = until - time.monotonic()
                if left <= 0:
                    # A connection is the login (`_request_connection`): the save may be another chat's,
                    # so the text names the login and never says this chat sent it.
                    raise connection.readers_busy(
                        "a save from this login, which may be another chat's, "
                        "is still running on this store, so this read waited for it; "
                        "send the same read again shortly to see it")
                pending[0].done.wait(min(left, _OWN_WRITE_LOOK_SECONDS))
                pending = self._own_writes(via, client, collection)

    def has_queued_requests(self):
        """Whether a request waits for the store thread now. Work that visits the thread in units
        ends its unit for one (``maintenance_jobs.hold_is_spent``)."""
        with self._condition:
            return bool(self._requests)

    def permits_records_snapshot(self):
        """Whether this caller's release is the owner's whole release, which the Records snapshot proof covers."""
        from ..governance.authorization_request import records_snapshot_principal
        from ..governance.egress import unrestricted_source_access
        from ..governance.principal import effective_principal

        principal = effective_principal()
        return (records_snapshot_principal(principal)
                and unrestricted_source_access(self.root, purpose=principal.purpose, principal=principal))

    def _busy_refusal(self, message, wait):
        """The retryable refusal for a request this store thread did not serve in time.

        `wait` says which wait ended: `queue` (the request was never taken within the mutation timeout),
        `intake` (never taken within the intake wait), `record_pool` (the acquisition pool was full) or
        `own_deadline` (the read's own deadline passed, taken or not).
        """
        error = connection.busy(message)
        try:
            error.details["store_thread"] = self._queue_refusal_state(wait)
        except Exception:  # noqa: BLE001 - optional diagnostics must not replace the original refusal
            pass
        return error

    def _queue_refusal_state(self, wait):
        """Observe the worker at refusal, without paths, source text or frame locals."""
        from ..stack_sites import package_frames

        alive = self.thread.is_alive()
        state = {"alive": alive, "queued_requests": len(self._requests), "wait": wait,
                 "stack_status": "unavailable", "frames": [], "frames_truncated": None}
        # The occupant explains only a request that waited for the thread and was never taken. A taken read that
        # ran past its own deadline would name itself, and a full acquisition pool has nothing to do with the turn.
        if wait in _WAITS_ON_THE_THREAD:
            occupant = self._occupant
            if occupant is None and alive:
                # Busy outside every tracked turn, such as opening the store: not idle, and no site to name.
                state["occupant"] = {"execution": "untracked"}
            elif occupant is None or occupant is _IDLE:
                state["occupant"] = None
            else:
                # The holder, by its fixed labels: which kind of turn, which call site and command, and how long.
                state["occupant"] = {
                    "execution": occupant[0], "site": occupant[1], "command": occupant[3],
                    "held_ms": round((time.perf_counter() - occupant[2]) * 1000, 1)}
        frame = sys._current_frames().get(self.thread.ident)
        if frame is None or not alive:
            return state
        # Bound the diagnostic walk; only shipped package symbols leave this process.
        frames, truncated = package_frames(frame)
        state.update(stack_status="captured", frames=frames, frames_truncated=truncated)
        return state

    def _stopping(self):
        return _closed(self.manager)

    def _run(self):
        from .. import thread_roles
        from ..command_surface import canonical_request_id, peek_request_id
        from ..writer_lease import active_mutation_request_id, active_mutation_trace

        thread_roles.mark_shared()
        try:
            while not self._stopping():
                # Routing demand can precede queue insertion; yield outside every checkout before checking the queue.
                # The wait ends where the most overdue tick starves, so the starvation bound holds under demand.
                foreground_priority.yield_to_foreground(
                    max_wait=self._yield_allowance(time.monotonic()), owner=self._owner)
                now = time.monotonic()
                if self.runtime is None and now >= self._retry_at:
                    self._open()
                    with self._condition:
                        self._open_tried = True
                        self._condition.notify_all()
                self._follow_core()
                self._save_rebuild.turn(self, now)
                # Derived rows first, a slice a turn: a request and a tick below read the rows of every
                # earlier commit, except while a cut slice yields to the requests that are queued.
                self._derive_owed()
                if self._view_work_due(now):
                    self._ticks["views"] = min(self._ticks["views"], now)
                if self._anchor_wake.is_set():
                    self._anchor_wake.clear()
                    self._ticks["anchors"] = min(self._ticks["anchors"], now)
                name = self._next_tick(now)
                # The explicit idle marker: without it a refusal could not tell an idle thread from one busy
                # outside every tracked turn (`_queue_refusal_state`).
                self._occupant = _IDLE
                try:
                    request = self._take(self._idle_wait(name, now))
                finally:
                    self._occupant = None
                if request is not None:
                    request_id = canonical_request_id(request.context.run(active_mutation_request_id))
                    if request_id is None:
                        request_id = canonical_request_id(request.context.run(peek_request_id))
                    trace = request.context.run(active_mutation_trace)
                    command = trace[1] if trace is not None else None
                    with _store_thread_occupancy(self, request.execution, request.site, request_id, command):
                        if request.execution == "record":
                            self._start_record_request(request)
                            continue
                        if request.execution == "publication":
                            self._hold_for_publication(request)
                            continue
                        self._serve(request)
                    served = self._served_at = time.monotonic()
                    if request.wake_maintenance:
                        # The request may have started a job, revised a declaration or left views pending.
                        self._wake_ticks(served)
                    if (starved := self._starved_turn(served)) is not None:
                        # A starved tick gets one bounded turn per starvation bound even when requests never stop.
                        self._held_elsewhere_since = None  # a started tick ends any wait; a later hold starts anew
                        with self._maintaining(starved):
                            tick = getattr(self, f"_{starved}_tick")
                            # Only the create tick's turn here differs from its turn at a gap, and only its own head
                            # read tells whether this create's attempt could hold the boundary for a whole copy.
                            wait = tick(after_request=True) if starved == "create" else tick()
                            self._ticks[starved] = time.monotonic() + wait
                elif self._tick_may_start(name, time.monotonic()):
                    # One tick per turn, so a waiting request is taken between any two.
                    self._held_elsewhere_since = None
                    with self._maintaining(name):
                        self._ticks[name] = time.monotonic() + getattr(self, f"_{name}_tick")()
                self._checkpoint()
        finally:
            # A clean stop derives what is owed in the lease's own flush (``CollectionStoreRuntime.flush``).
            self._close()

    def _follow_core(self):
        """Follow what the save core committed, and do what a save of this process leaves for after its reply.

        Heat, the ledger row and the anchors of new units need the request, so the door hands those on itself.
        """
        from .. import (
            due_state,
            due_state_queue,
            semantic_drain,
            semantic_writes,
            working_set_runtime,
        )
        from ..vault_store import derivation, foreign_commits
        from ..vault_store import ownership as vault_ownership
        from .preview import preview_store

        if self.runtime is None or self._idle_released():
            return
        try:
            owed = foreign_commits.look(self.root)
            if owed is None:
                return
            # The commit left views and classes to work out, as one of this process does. An idle tick would wait for long.
            self._wake_ticks(time.monotonic())
            # The due items first: the look counts its commits as offered, so nothing may fail before they are.
            paths, governed, rows, points = owed
            # A page that kept its text while its relations changed is not among the paths: the audit log has no row for it.
            pages = [path for path in dict.fromkeys((*paths, *governed)) if vault_ownership.is_markdown(path)]
            try:
                batch = due_state_queue.Batch(points)
                # Every page of a commit is refreshed. Python counts, reviews and observes only the one that the save was for.
                due_state.refresh_after_writes(
                    self.root, [due_state.PageWrite(path) for path in pages], points=batch, governed=governed)
                semantic_writes.follow_observations(self.root, tuple(dict.fromkeys(governed)), points=batch)
                # Off the S1 arm the step reads the rows here, where no request has bound the store.
                with nullcontext() if not rows or worker_writes_enabled() else preview_store(self.root, self.runtime):
                    due_state.refresh_after_rows(self.root, rows, points=batch)
                if paths or governed or rows:  # an exported pack changes nothing due, so it moves no point, as in Python
                    batch.submit(self.root)
            finally:
                foreign_commits.offered(self.root)
            self.runtime._note_commit()
            # The audit log owes the embeddings; this only ends the drain's idle wait.
            semantic_drain.signal(self.root)
            derivation.fold_skills(self.root, paths)
            working_set_runtime.schedule_after_write(self.root)
        except Exception:  # noqa: BLE001 - the commit stands, and each consumer finds it at its own next pass
            logger.warning("the save core's commits could not be followed on the store thread", exc_info=True)

    def _derive_owed(self):
        """Derive the rows that committed store pages still owe (``vault_store.derivation``).

        A writing request derives its own intents after it releases the vault boundary; this step
        derives what one left (a deadline, a kill, a failure whose retry fell due) and what a plain
        write on this thread queued, before the thread takes other work, for at most
        ``derivation.SLICE_SECONDS`` a turn, so a backlog never holds a queued request past its
        mutation timeout. A slice that its deadline cut leaves the queued requests to be served before
        the next one. It holds no vault boundary. A new writer handle (a start, a takeover) first makes
        every intent due, so a start retries each failed one. After an idle release it waits, as every
        tick does, for a request to take the lease again: the release derived what was due.
        """
        from ..vault_store import derivation

        if self.runtime is None or self._idle_released() or not derivation.owed(self.root):
            return
        # After a slice that its deadline cut, every queued request is served before the next slice,
        # unless a slice's worth of serving has passed since it ended: a burst is served in turn, and
        # derivation still gets about half the thread under steady load. A slice that finished the queue
        # yields to nothing: the next request reads the rows of the write before it.
        if self._serves_queue_first():
            return
        from ..governance import policy, principal
        from ..vault_store import mode as store_mode
        from .preview import preview_store

        try:
            if not store_mode.store_mode_for_reads(self.root):
                derivation.settled(self.root)
                return
            with (self._competing_maintenance("derive", deriving=True), principal.library_scope(),
                  preview_store(self.root, self.runtime) as writer, state_paths.outside_resolution_scope(),
                  policy.outside_request_policy_snapshot()):
                if self._derivation_writer is not writer.handle.writer_identity:
                    with derivation.scope(self.root):
                        derivation.started(self.root, writer)
                    self._derivation_writer = writer.handle.writer_identity
                # One bounded stretch: what stays due is owed at once, so the next turn takes a queued
                # request first and then derives the next stretch.
                self._slice_cut = False
                self._slice_cut = derivation.drain(
                    self.root, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS
                ).cut
        except Exception:  # noqa: BLE001 - the intents stay queued, and a later turn derives them
            # The first failure of a run warns; its repeats, one per retry, log at debug.
            (logger.debug if self._derive_failing else logger.warning)(
                "the derived rows of the vault store could not advance; retrying later", exc_info=True)
            self._derive_failing = True
            derivation.owe_after_failure(self.root, time.monotonic() + DERIVED_RETRY_SECONDS)
        else:
            self._derive_failing = False
        finally:
            self._slice_ended = time.monotonic()

    def _checkpoint(self):
        """Copy the WAL into the store once it passes ``CHECKPOINT_WAL_PAGES``, holding no boundary.

        One stat when the WAL is small. The copy never waits on a reader: a blocked one leaves the
        rest for the next turn. A reader on an older snapshot keeps every later commit in the WAL, and
        no copy resets it past that reader. Frames left past the limit start a truncation retry.
        The retry stays due until the file shrinks, even if a passive copy catches up in the meantime.
        ``wal_record`` says how many frames wait and whose snapshot is the oldest.
        """
        from .. import metrics
        from ..vault_store import derivation
        from .preview import preview_store

        now = time.monotonic()
        # Move the next try on first, so a turn that cannot reach the WAL never makes ``_idle_wait`` spin.
        retry_due = self._wal_retry_at is not None and now >= self._wal_retry_at
        if retry_due:
            self._wal_retry_at = now + WAL_RETRY_SECONDS
        runtime = self.runtime
        if runtime is None or runtime._handle is None:
            return
        try:
            wal = runtime.path.with_name(runtime.path.name + "-wal")
            small = not wal.exists() or wal.stat().st_size <= wal_limit_bytes()
            if small:
                self._wal_pending = 0
                self._wal_retry_at = None
                if self._wal_recorded is None and self._wal_seen is runtime._handle:
                    return
            # Another thread may retire the writer (an export, an admission, a stop's flush), and a
            # close during a read of its connection can crash the process. Every retire waits for or
            # refuses beside a store borrower, so this thread reads the connection only as one. The
            # look never waits on a publication: the next turn looks again.
            with runtime.manager._collection_store_checkout(wait_for_publication=False):
                handle = runtime._handle
                if handle is None or handle._closed:
                    return
                self._seed_wal_record(handle, now)
                if small and self._wal_recorded is None:
                    return
                mark = _wal_mark(handle)
            # SQLite reuses a checkpointed WAL without shrinking it, so its size alone would repeat a
            # copy that has nothing left to do. Copy only with new changes or when a truncation is due.
            if not small and mark == self._checkpointed and not retry_due:
                return
            # Only a turn that attempts the truncating copy closes the gate to new snapshots, so a unit that holds
            # this thread never ties a read to it: no copy can run then, and the gate stays open (design D7).
            # A turn that new changes bring, with the retry not yet due, copies passively instead: a truncating
            # attempt closes the gate for up to one read lifetime, so it never repeats before its backoff.
            # A collection copy's snapshot keeps its frames until the copy ends, so a truncating attempt could only
            # close the gate to new reads, once per retry; passive copies go on, and the retry stays due (D3).
            with (self._competing_maintenance("checkpoint"), preview_store(self.root, runtime) as writer,
                  derivation.scope(self.root)):
                if not small:
                    # The gate is closed for the copy alone (design D7): the writer is bound and the record is
                    # written with it open. A truncating attempt follows the passive copy of the last turn, so it
                    # copies only the frames past the oldest snapshot's mark and the commits since.
                    with reader_gate.gate_for(runtime.path).checkpoint(
                            due=retry_due, refusal=connection.copying_busy,
                            door=runtime.door_transition()) as truncating:
                        finished, self._wal_pending = writer.handle.checkpoint_frames(passive=not truncating)
                    metrics.set_gauge("evermatter_store_wal_frames_last_copy", self._wal_pending)
                    if truncating:
                        if finished:
                            self._wal_retry_at = None
                        else:
                            # Leave the gate open for a read lifetime plus the backoff. A sooner retry
                            # could close it again before a read it admitted could end (design D7).
                            self._wal_retry_at = time.monotonic() + reader_gate.default_lifetime() + WAL_RETRY_SECONDS
                    elif self._wal_retry_at is None and self._wal_pending > CHECKPOINT_WAL_PAGES:
                        self._wal_retry_at = now
                self._record_wal(writer.handle, runtime.path, now)
                # Own changes are read after the record's commit, which the next copy does not owe. The other
                # half stays as it was before the copy: a commit that the save core made since is still owed.
                self._checkpointed = (writer.handle.connection.total_changes, mark[1])
        except Exception:  # noqa: BLE001 - the WAL keeps every commit; the next turn copies it
            logger.debug("the store WAL could not be copied this turn", exc_info=True)

    def _seed_wal_record(self, handle, now):
        """On the first turn with a writer, treat a stored record that says frames wait as ours to clear.

        An earlier run of the store thread wrote it for a reader that has since gone, so the turn that
        sees a small WAL replaces it with the real state (``_record_wal``).
        """
        from ..vault_store import wal_record

        if self._wal_seen is handle:
            return
        if wal_record.holds_frames(wal_record.read(handle.connection)):
            self._wal_recorded = now
        self._wal_seen = handle

    def _record_wal(self, handle, store_path, now):
        """Record the frames that wait past the limit, whose snapshot is the oldest, and when none does."""
        from ..vault_store import wal_record

        over = self._wal_pending > CHECKPOINT_WAL_PAGES
        if over:
            if self._wal_recorded is not None and now - self._wal_recorded < WAL_RECORD_SECONDS:
                return
        elif self._wal_recorded is None:
            return
        # Once no frame waits past the limit, no snapshot holds one, whichever reader happens to be open.
        pin = connection.oldest_pin(store_path) if over else None
        wal_record.record(
            handle, pending_frames=self._wal_pending, limit_frames=CHECKPOINT_WAL_PAGES, pin=pin
        )
        if over and self._wal_recorded is None:
            logger.warning(
                "a read snapshot keeps %d frames of the vault store's WAL from being copied; "
                "the oldest read snapshot of this service is %s",
                self._wal_pending, "none" if pin is None else f"{pin[1]} open for {pin[0]:.0f} s",
            )
        elif not over:
            logger.info("the vault store's WAL is back under its frame limit")
        self._wal_recorded = now if over else None

    @staticmethod
    def _after_request(request):
        """Settle a request's receipt or custody after its caller left."""
        from ..writer_lease import keep_abandoned_request

        if request.redeem_owner is not None:
            from .. import write_intake_redeem

            write_intake_redeem.release_detached(request.redeem_owner)
        if request.receipt is not None:
            # A late commit settles the receipt as applied. A late refusal that proves nothing committed keeps
            # nothing: the drainer's replay under the original identity runs the save again.
            try:
                request.receipt.settle(request.result, request.error, answered=False)
            finally:
                request.receipt.release()
        elif request.attempt is not None and request.attempt.abandoned:
            # The request's own context names the login whose held files the kept save takes.
            request.context.run(keep_abandoned_request, request.attempt, request.error)

    def _hold_for_publication(self, request):
        """Wait, borrowing nothing, until the publication step that queued ``request`` ends (`publication_turn`)."""
        try:
            request.work()
        finally:
            with self._condition:
                self._running = None
                request.done.set()
                self._condition.notify_all()

    def _start_record_request(self, request):
        """Accepted execution owns its slot and inputs after a caller's acknowledgement deadline."""
        from .source_dependencies import request_execution

        if self.runtime is None:
            with self._condition:
                self._record_requests.discard(request)
                request.error = self.unserved()
                request.done.set()
                self._condition.notify_all()
            self._after_request(request)
            return

        def unbound():
            with request_budget.checking(None), request_execution(self):
                return request.work()

        def execute():
            try:
                request.result = request.context.run(unbound)
            except BaseException as error:  # noqa: BLE001 - the original failure returns through the existing request
                request.error = error
            finally:
                with self._condition:
                    self._record_requests.discard(request)
                    self._record_workers.discard(threading.current_thread())
                    if request.wake_maintenance:
                        self._wake_ticks(time.monotonic())
                    request.done.set()
                    self._condition.notify_all()
                self._after_request(request)

        worker = threading.Thread(target=execute, name="exomem-record-acquisition", daemon=True)
        with self._condition:
            self._record_workers.add(worker)
        try:
            worker.start()
        except BaseException as error:  # noqa: BLE001 - an accepted request must receive its thread-start failure
            with self._condition:
                self._record_workers.discard(worker)
                self._record_requests.discard(request)
                request.error = error
                request.done.set()
                self._condition.notify_all()
            self._after_request(request)

    @contextmanager
    def _competing_maintenance(self, site, *, deriving=False):
        self._maintenance_running = True
        self._deriving = deriving
        started = time.monotonic()
        try:
            with _store_thread_occupancy(self, "tick", site):
                yield
        finally:
            self._maintenance_running = self._deriving = False
            self._charge_waiting(f"store.behind@{site}", started)

    def _charge_waiting(self, name, started):
        """Record on each queued request's call the part of one maintenance turn it waited behind.

        A turn runs in no call, so a request queued behind it showed only ``store.queue_wait``. The
        span names the turn (``derive``, ``checkpoint`` or a tick), so a slow call's ledger row says
        what held the store thread. The record runs in the request's own context, which carries its
        call token; the cost is one in-memory record per queued request.
        """
        ended = time.monotonic()
        with self._condition:
            for request in self._requests:
                waited_ms = (ended - max(started, request.queued_at or started)) * 1000
                if waited_ms > 0:
                    try:
                        request.context.run(call_spans.record_span, name, waited_ms)
                    except RuntimeError:
                        # A context entered on another thread refuses a second entry. The span is only a
                        # measurement, so it never fails the store thread's turn.
                        pass

    @contextmanager
    def _maintaining(self, name):
        """Run one tick whose boundary waits end once a queued store request needs this thread.

        A tick waits for the vault boundary before it writes. A command that holds the boundary and
        then sends a store request waits for this thread, while this thread waits for the command's
        boundary, and only the boundary timeout would end either wait. In this scope, a tick that
        has not starved stops waiting when any request is queued. A starved tick, whose turn is due
        even beside requests, stops at once for a request from the boundary's holder. For any other
        request it keeps its wait for one slice (``derivation.SLICE_SECONDS``) after the request queued:
        stopping at once could keep a starved tick from ever running, and waiting the hold out would
        keep every save behind it for up to the boundary timeout. A tick that waits
        while it checks out the store, starved or not, also stops once something drains the store's
        borrowers: a publication step, a handoff, or a retire, such as the boundary holder's. The tick
        then ends with its due time unchanged, so it runs again after the request or the drain.
        """
        from ..vault_store import derivation

        starved = self._starved(name, time.monotonic())
        manager, thread = self.manager, threading.get_ident()

        def waited_on(holder):
            # Without this, the drain waits for this checkout and the checkout waits for the boundary: only the
            # boundary timeout ends both. Read without the manager's lock, as `_aside` does: this runs inside a
            # boundary wait, and a thread under the manager's lock asks for boundary state.
            if thread in manager._store_borrowers and (
                    manager._store_publishing or manager._store_handoff
                    or (self.runtime is not None and self.runtime._retire_drain_until is not None)):
                return True
            with self._condition:
                patience = time.monotonic() - derivation.SLICE_SECONDS
                return any(not starved or request.thread == holder or (request.queued_at or patience) <= patience
                           for request in self._requests)

        try:
            with self._competing_maintenance(name), mutation_lock.ending_waits(waited_on):
                yield
        except mutation_lock.WaitEnded:
            pass  # the caller's `_ticks` assignment did not run, so the tick keeps its age

    def _starves_at(self, name, now):
        """When a tick starves: ``MAINTENANCE_DEFER_SECONDS`` after it fell due, or, for a views tick
        with no view work due, which only checks history pages' release inputs, ``VIEWS_POLL_DEFER_SECONDS``."""
        polling = name == "views" and not self._view_work_due(now)
        return self._ticks[name] + (VIEWS_POLL_DEFER_SECONDS if polling else MAINTENANCE_DEFER_SECONDS)

    def _starved(self, name, now):
        """Whether a due tick has waited out its starvation bound without a quiet gap to run in."""
        return now >= self._starves_at(name, now)

    def _next_tick(self, now):
        """The tick the gate is asked about: the most overdue starved one, else the most overdue.

        A views poll starves later than other ticks, so the most overdue tick need not be the one starved.
        """
        starved = [name for name in self._ticks if self._starved(name, now)]
        return min(starved or self._ticks, key=self._ticks.get)

    def _starved_turn(self, now):
        """The tick that takes a turn right after a request, or None: the most overdue starved one that
        ``_turn_after_request`` admits, unless another thread holds the vault boundary (``_boundary_held_elsewhere``).

        A tick otherwise runs only when the queue is empty, which requests that never pause leave no time for.
        """
        starved = [name for name in self._ticks if self._turn_after_request(name) and self._starved(name, now)]
        if not starved or self._boundary_held_elsewhere(now):
            return None
        return min(starved, key=self._ticks.get)

    def _turn_after_request(self, name):
        """Whether a starved ``name`` tick may take its turn right after a request.

        The views tick always may. The create tick may while a create is pending, so its collection does not
        wait for a gap in the queue. That turn goes on only for a routine create: it costs one head read until a
        copy covers the create, and takes the vault boundary only to cut over (design D4). Any other create's
        resume, and a served import's finish, can hold the boundary up to its copy deadline, so that turn ends
        after its head read and they wait for a gap (``_create_tick``). Every tick but views waits out a lease
        handoff here, as at the gate (``_tick_may_start``). The import and derived-rows ticks may too: a
        turn of either is bounded by ``derived_rows.STEP_SECONDS`` and one batch, and it takes only a store
        checkout, never a boundary hold across several requests. Without it a queue that never empties kept
        both waiting as long as requests came, so their starvation bound ended nothing. Any other tick
        still waits for an empty queue.
        """
        if name == "views":
            return True  # its turn here never asked about a handoff
        if self.manager._store_handoff:
            return False
        return name in _BOUNDED_TURN_TICKS or (name == "create" and self.pending_create is not None)

    def _tick_may_start(self, name, now):
        """Whether the gate admits a due tick: foreground work has been quiet, or the tick starved.

        It runs outside every checkout and boundary, and no foreground thread waits on it. Quiet follows
        ``foreground_priority.bulk_free_since``, so a thread that awaits bulk work opens it after the gap,
        and the gap also counts from the end of this thread's own last request. Here a lease handoff
        holds back even a starved tick, so the handoff drains the store first. The starved turn after a
        request (``_starved_turn``) asks about a handoff too, except for views, whose turn there never did.
        Both also hold back while another thread holds the vault boundary (``_boundary_held_elsewhere``).
        """
        if now < self._ticks[name]:
            return False
        if (self._starved(name, now) and not self.manager._store_handoff
                and not self._boundary_held_elsewhere(now)):
            return True
        free_since = foreground_priority.bulk_free_since()
        return (free_since is not None and not self._aside()
                and now - max(free_since, self._served_at) >= FOREGROUND_GRACE_SECONDS)

    def _boundary_held_elsewhere(self, now):
        """Whether a starved tick waits while another thread holds the vault boundary.

        Maintenance proves collection ownership under that boundary. Started during
        another thread's hold, it would only reach its boundary wait and stop there for the
        holder's next store read (``_maintaining``). Waiting here spares those reads the
        tick's work up to that wait. The wait ends one mutation timeout after it began, so
        back-to-back holders cannot starve maintenance. A tick that starts ends the wait
        (``_run``), so the next hold gets a full one.
        """
        if self._boundary is None:
            self._boundary = self.manager._mutation_coordinator_for(self.root)
        if not self._boundary.held_by_another_thread():
            self._held_elsewhere_since = None
            return False
        if self._held_elsewhere_since is None:
            self._held_elsewhere_since = now
        return now - self._held_elsewhere_since < self.manager._mutation_timeout_seconds

    def _idle_wait(self, name, now):
        """Seconds to wait for a request before the next look at the tick gate, or at an owed drain."""
        from ..vault_store import derivation

        owed = None if self._idle_released() else derivation.owed_in(self.root)
        wait = self._tick_wait(name, now)
        if self._wal_retry_at is not None:
            wait = min(wait, max(0.0, self._wal_retry_at - now))
        if not self._idle_released():
            wait = min(wait, self._save_rebuild.wait(now))
        return wait if owed is None else min(wait, owed)

    def _tick_wait(self, name, now):
        due = self._ticks[name]
        if due > now:
            return min(due, now + IMPORT_IDLE_SECONDS) - now
        if self._tick_may_start(name, now):
            return 0.0
        # Closed: look again when the quiet gap ends. While foreground work holds bulk work, or when the
        # gap has ended and the gate is still shut (a handoff, a writer at the boundary), look again after
        # one gap, or this loop would spin. The loop's yield (``_yield_allowance``) ends at starvation.
        free_since = foreground_priority.bulk_free_since()
        quiet_in = (FOREGROUND_GRACE_SECONDS if free_since is None
                    else max(free_since, self._served_at) + FOREGROUND_GRACE_SECONDS - now)
        return quiet_in if quiet_in > 0 else FOREGROUND_GRACE_SECONDS

    def _yield_allowance(self, now):
        """How long the loop may wait for foreground work to end: until the first tick starves."""
        starves = min(self._starves_at(name, now) for name in self._ticks) - now
        return max(0.0, min(foreground_priority.MAX_YIELD_SECONDS, starves))

    def _take(self, timeout):
        with self._condition:
            if not self._requests and timeout > 0:
                self._condition.wait(timeout)
            while self._requests:
                request = self._requests.popleft()
                # The worker can win the lock before the waiting caller wakes at its deadline.
                if request.take_before is not None and time.monotonic() >= request.take_before:
                    self._record_requests.discard(request)
                    self._condition.notify_all()
                    continue
                request.taken = True
                if not request.read_only:
                    # A save under the answer budget has started once the store took it: it runs to its end, and
                    # the budget caps no later wait of its own (`save_answer.note_started`).
                    from .. import save_answer

                    request.context.run(save_answer.note_started)
                if request.checkpoint is not None:
                    request.checkpoint.take()
                self._running = None if request.execution == "record" else request
                self._condition.notify_all()
                return request
            return None

    def _wake_ticks(self, now):
        """Make every tick due from ``now``. One already overdue keeps its age: a stream of writes must not restart its
        starvation clock. The publication pass is views work until a tick starts it, even if no request ever pauses."""
        self._ticks = {tick: min(due, now) for tick, due in self._ticks.items()}
        self._wake_views()

    def _wake_views(self):
        # Restarting at the first path on every save starves the later ones. Finish this pass, then
        # give writes behind the cursor both full passes (install and confirm).
        self._views_passes = -1 if self._views_after is not None else 0
        self._views_owed = True

    def _view_work_due(self, now):
        if now < self._view_retry_at:
            return False
        with self._condition:
            notified = any(not checked for checked in self._view_changes.values())
        return notified or (self._ticks["views"] <= now and (
            self._views_owed or self._views_after is not None or self._views_passes == 1
            or self._edit_back is not None and self._edit_back.wait(now) <= 0
        ))

    def take_view_hints(self):
        """Transfer retained path/move/directory hints and the overflow flag to the store's census.

        The caller takes responsibility for these hints. A watcher never invokes this or expands
        directories. Both checked and unchecked hints share the one bounded mailbox until taken.
        """
        with self._condition:
            hints, census = tuple(self._view_changes), self._view_census_needed
            self._view_changes.clear()
            self._view_census_needed = False
        return hints, census

    def _open(self):
        from ..cli_ops import OpError
        from . import admission

        stack = ExitStack()
        try:
            session = stack.enter_context(admission.production_session(self.root))
            # The writer credential reads the coordinator's fence; moving it is the operator's.
            fence_client = self.manager.client
            if fence_client is None:
                raise admission.coordination_required("serving the collection store")
            fence = fence_client.collection_store_fence()
            if not fence.enrolled:
                # A copied vault, or a replaced coordinator, that never enrolled this store: the
                # fence cut is the owner's offline step, which the writer credential cannot make.
                # A retired fence means this host's marker predates the vault's export to files.
                raise admission.unenrolled(fence)
            # A create left pending before a restart: its requests are busy, not missing.
            self.pending_create = _durable_create(self.root)
            try:
                admission.open_store(session, self.manager, fence_client=fence_client)
            except (OpError, connection.CollectionStoreError):
                if self.manager._collection_store is None:
                    raise
                # Bound and registered: its checkout resolves the takeover once the lease allows.
                logger.info("collection store takeover is pending", exc_info=True)
        except Exception as error:  # noqa: BLE001 - store-routed requests refuse with the reason
            stack.close()
            code = getattr(error, "code", "COLLECTION_STORE_UNAVAILABLE")
            # Store errors read "CODE: message"; the refusal adds the code once.
            self.refusal = (code, str(error).removeprefix(f"{code}: "))
            self._retry_at = time.monotonic() + OPEN_RETRY_SECONDS
            logger.warning("the collection store could not be served; retrying", exc_info=True)
            return
        self._stack, self.session, self.runtime = stack, session, self.manager._collection_store
        self._proofs_rest = 0.0  # a new writer handle holds no proof
        if not connection.wal_reset_fixed():
            # Reported here and refused only to a save core (`save_door.serve`): this process stays the one writer.
            logger.info("this service's SQLite %s cannot share the collection store with a save core",
                        sqlite3.sqlite_version)
        from . import served_import

        try:
            intent = served_import.pending_intent(self.root)
        except (connection.CollectionStoreError, sqlite3.Error, OSError):
            intent = None
        if served_import.is_served(intent):
            # A served import left pending before a restart: its finish, not a takeover, readmits writes.
            self.runtime._served_finish = intent["request_id"]
        from ..vault_store import derivation, foreign_commits

        foreign_commits.begin(self.root)
        self._save_rebuild.resume(self)
        # A start retries the intents that the last run left, before it takes any request.
        derivation.owe(self.root)
        if worker_writes_enabled():
            from .. import due_state_queue
            from ..find import schedule_store_corpus_warm
            from ..vault_store import mode as vault_store_mode

            schedule_store_corpus_warm(self.root, stop=self.manager._stop)
            try:
                if vault_store_mode.store_mode_active(self.root):
                    # Due-state deltas apply off the store thread, in commit order (design D8).
                    due_state_queue.start(self.root)
            except Exception:  # noqa: BLE001 - without the queue, deltas apply inline as before the change
                logger.warning("the due-state projection queue could not start", exc_info=True)

    def unserved(self):
        """The refusal for a request that arrives while this vault's store is not open."""
        from ..cli_ops import OpError

        code, message = self.refusal
        return OpError(code, message, "Retry once the service serves the collection store.")

    def _serve(self, request):
        from ..governance import policy
        from ..query_engine.runtime import queued_worker_scope
        from . import ownership
        from .preview import preview_store

        def bound():
            with ExitStack() as scope:
                scope.enter_context(request_budget.checking(None))
                if request.read_only:
                    # Opened here, inside the work, so each view lives exactly as long as the work
                    # does: a caller that gets MUTATION_ACKNOWLEDGEMENT_PENDING returns while this
                    # still runs. Governance policy stays pinned through the release, which a read's
                    # snapshot allows. Path resolution and the connector ceiling are pinned for the
                    # body only: the terminal egress filter re-reads them live, and decides the store-owned
                    # pages in a decision scope of its own (`published_admission.deciding(own=True)`), so it
                    # asks the store again rather than replaying the body's verdict. A write opens neither:
                    # it can wait for the mutation boundary and must then decide on the policy and ceiling
                    # it finds, not on the ones it read before the wait.
                    scope.enter_context(state_paths.resolution_scope())
                    scope.enter_context(policy.request_policy_snapshot())
                scope.enter_context(preview_store(self.root, self.runtime))
                if request.read_only and request.initial is not None:
                    # After the checkout, so its own ownership reads still prove afresh. The release in
                    # `invoke_command` proves again and compares, so a change since routing withholds the read.
                    scope.enter_context(ownership.read_scope(self.root, initial=request.initial))
                # Checkout and cleanup may maintain canonical state; only the accepted read is cancellable.
                with request_budget.checking(request.checkpoint), queued_worker_scope():
                    if request.checkpoint is not None:
                        request.checkpoint()
                    result = request.work()
                    if request.checkpoint is not None:
                        request.checkpoint.result_ready()
                    return result

        try:
            if self.runtime is None:
                raise self.unserved()
            request.result = request.context.run(bound)
        except BaseException as error:  # noqa: BLE001 - raised again on the caller's thread
            if isinstance(error, connection.CollectionStoreError) and error.code == "COLLECTION_STORE_BUSY":
                error = connection.busy(str(error).removeprefix("COLLECTION_STORE_BUSY: "),
                                        lead=getattr(error, "lead", None))
            request.error = error
        finally:
            if request.execution == "unit":
                from ..writer_lease import active_mutation_committed, active_requested_commit
                from .source_dependencies import StoreUnitOutcome

                committed = request.context.run(active_mutation_committed)
                requested = request.context.run(active_requested_commit)
                request.result = StoreUnitOutcome(request.result, request.error, committed, requested)
                request.error = None
            with self._condition:
                self._running = None
                request.done.set()
                if request.client_write:
                    self._tell_door()
            self._after_request(request)

    @contextmanager
    def lent(self):
        """Step the current request's checkout aside while the serving producer writes.

        The producer opens its own writer, which retires the one this request borrowed, so
        the rest of the request is bound to a fresh checkout. Its mutation boundary and
        active mutation stay held throughout, so no release or publication runs meanwhile, and
        no save core commits between two steps of the producer.
        """
        from .preview import source_metadata_phase

        phase = source_metadata_phase(self.root)
        if phase is None:
            raise connection.CollectionStoreError("COLLECTION_STORE_CHECKOUT_CLOSED", "producer lending requires the request checkout")
        with save_door.window(self.root), phase.lent() as lend:
            yield lend

    def _create_tick(self, *, after_request=False):
        """Finish a create whose replica publication did not complete; returns the seconds until the next tick.

        A routine create keeps the tenure admitted, so only its own collection waits (design D1).
        This tick reads, without the vault boundary, whether the installed replica covers it, and
        takes the boundary only to cut over once it does (D4, D5). A copy still running is not a
        failure, and nor is a cutover refused as busy, so each checks again after the idle interval; a failed
        cutover after the retry interval, without growing that interval or any deadline.

        Any other create owns the store until it finishes: collection writes refuse, and while it
        resumes every store request refuses as busy. It resumes through the create's own
        recovery and publication, as the in-process owner, never waiting for an owner step.
        Each such resume holds the vault boundary for up to its copy deadline, so after one whose copy
        gave up it backs off (``create_failed``); meanwhile reads go on and writes refuse as busy.
        A refusal before any copy retries after the idle interval. Each such resume after a copy that
        gave up may take longer to copy the store, doubling up to the back-off's cap. While kept staging
        entries hold its publication, only the owner's deletion of them lets it finish, so it
        resumes once they are gone; meanwhile writes refuse with that remedy
        (``admission._routed_store``).

        ``after_request`` is a turn right after a request (``_turn_after_request``): it goes on only for a
        routine create. Each attempt that fails sets the create's one retry clock (``create_retry``): the retry
        interval, or the back-off after a non-routine copy that gave up. The next attempt waits for it, even under
        requests that move every tick's due time to now. A copy still on its way, a cutover refused as busy and
        a refusal before any copy that leaves the create pending set no clock.
        """
        from ..governance import principal
        from . import admission, authority, capability, served_import

        if self.runtime is None or self.session is None or self._idle_released():
            return IMPORT_IDLE_SECONDS
        intent = None
        try:
            # The resume migrates a store an earlier release left with this intent; until then only its head reads.
            with connection.head_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                intent = authority.pending_create(reader)
                held = intent is not None and self._create_held and replica.standing_hold(self.root, reader)
            if held:
                # A resume would hold the vault boundary only to hold again; this check reads no store copy.
                return IMPORT_IDLE_SECONDS
            if intent is None:
                self.pending_create, self._create_held = None, False
                self._create_failures, self.create_retry = 0, None
                self.runtime.create_failure = None
                return IMPORT_IDLE_SECONDS
            if (retry := self.create_retry) is not None and _retry_holds(retry, intent):
                if (wait := retry[1] - time.monotonic()) > 0:
                    return wait
            if after_request and not authority.routine_create(intent):
                return IMPORT_IDLE_SECONDS
            if served_import.is_served(intent):
                # A served import rolls forward here once no live job owns its finish; it never restores.
                if served_import.owns_finish(self) or not capability.collections_migrate_enabled():
                    return IMPORT_IDLE_SECONDS
                found = served_import.tick_finish(self)
                if found["status"] == "pending":
                    logger.warning("a served collection import is still pending: %s", found.get("reason"))
                    return self._retry_create(intent)
                return 0.0
            if not capability.records_summary_enabled(self.root):
                return IMPORT_IDLE_SECONDS
            if intent["kind"] != authority.CREATE:
                # Only the owner's `evermatter collections migrate --apply` finishes a migration: it
                # first rechecks each collection's files against the basis it imported. Only the
                # owner's `evermatter collections export` finishes an export, with the service stopped.
                return IMPORT_IDLE_SECONDS
            if self.pending_create is None:
                # Its requests reach this thread, which refuses them with what the create waits for.
                self.pending_create = [{"collection_id": entry["collection_id"], "manifest_path": entry["manifest_path"]}
                                       for entry in intent["collections"]]
            if authority.routine_create(intent):
                # The takeover owns a new instance until admission. Bootstrap recovery would reject its predecessor.
                if not self.runtime.reporting_ready(self.manager._fencing_token):
                    with principal.library_scope():
                        self.runtime._resolver()
                    return IMPORT_IDLE_SECONDS
                return self._cut_over(intent)
            # Writes already refuse while the create is pending. A longer copy refuses reads for longer during this
            # one attempt, but a copy that a loaded host cannot stage in the request's deadline still finishes.
            seconds = max(admission.PUBLICATION_SECONDS, min(
                admission.PUBLICATION_SECONDS * 2 ** self._create_failures, CREATE_RETRY_CAP_SECONDS))
            with principal.library_scope():
                result = admission.resume_local(self.session, self.manager, fence_client=self.session.fence_client,
                                                publication_seconds=seconds)
        except Exception:  # noqa: BLE001 - the create stays pending and is retried
            logger.warning("a pending collection create could not finish; retrying later", exc_info=True)
            return IMPORT_RETRY_SECONDS if intent is None else self._retry_create(intent)
        if result["status"] == "marker_admitted":
            self.pending_create, self._create_held = None, False
            self._create_failures, self.create_retry = 0, None
            return 0.0
        if result.get("publication") == "held":
            self._create_held = True
            self._create_failures, self.create_retry = 0, None
            logger.warning("a pending collection create cannot finish until the owner deletes the leftover staging "
                           "entries that hold replica publication; it resumes once they are gone: %s",
                           result.get("reason"))
            return IMPORT_IDLE_SECONDS
        self._create_held = False
        if result.get("publication") != "retry_pending":
            # A refusal before any copy, such as one that waits on the owner's repair of a marker conflict, held the
            # vault boundary only briefly, so it keeps the idle retry and the repair takes effect within a second.
            logger.warning("a pending collection create is still %s: %s", result["status"], result.get("reason"))
            return IMPORT_IDLE_SECONDS if result["status"] == "pending" else self._retry_create(intent)
        wait = self.create_failed(intent)
        logger.warning("a pending collection create is still %s (%s); the service retries it in %g s, and until "
                       "then reads go on and collection writes refuse as busy", result["status"], result.get("reason"), wait)
        return wait

    def create_failed(self, intent):
        """Back off after a non-routine pending create's attempt whose replica copy gave up; returns the seconds
        until its next resume.

        Only such an attempt can have held the vault boundary for its whole copy deadline.
        """
        self._create_failures += 1
        return self._retry_create(intent, min(IMPORT_RETRY_SECONDS * 2 ** (self._create_failures - 1),
                                              CREATE_RETRY_CAP_SECONDS))

    def _retry_create(self, intent, seconds=None):
        """Hold ``intent``'s next attempt for ``seconds``, by default the retry interval, after one failed; returns them.

        A request's wake moves every tick's due time to now (``_run``), so the returned delay alone would let
        a failing attempt run again at every gap between requests; ``_create_tick`` checks this clock first.
        """
        seconds = IMPORT_RETRY_SECONDS if seconds is None else seconds
        self.create_retry = (intent, time.monotonic() + seconds)
        return seconds

    def _cut_over(self, intent):
        """Name a routine create's collection in the marker once the installed replica covers it (D4)."""
        from ..governance import principal
        from . import admission, authority

        with connection.head_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
            due = replica.covering_head(reader, intent) is not None
        if not due:
            # The publisher's copy is still on its way; the boundary is taken only once it covers the create.
            return IMPORT_IDLE_SECONDS
        try:
            with principal.library_scope():
                result = admission.cut_over_local(self.session, self.manager, fence_client=self.session.fence_client)
        except Exception as error:  # noqa: BLE001 - the create stays pending and its collection names the failure
            logger.warning("a pending collection create could not cut over; retrying later", exc_info=True)
            # A check after the cutover ended the intent fails no create: the next create's collection must not
            # refuse with it.
            with connection.head_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                if (authority.pending_create(reader) or {}).get("txn_id") == intent["txn_id"]:
                    self.runtime.create_failure = admission.failure_reason(error)
            if getattr(error, "code", None) == "COLLECTION_STORE_BUSY":
                # A read or a handoff held the store just then. The cutover copies nothing, so, as while a copy is on
                # its way, it tries again after the idle interval: the retry interval would hold it back under reads.
                return IMPORT_IDLE_SECONDS
            return self._retry_create(intent)
        if result is None:
            return IMPORT_IDLE_SECONDS
        self.pending_create, self._create_held = None, False
        # The marker now admits the collection's views, which the views pass publishes.
        self._wake_views()
        self._ticks["views"] = min(self._ticks["views"], time.monotonic())
        return 0.0

    def _import_tick(self):
        """Advance running import jobs for one step budget; returns the seconds until the next tick."""
        from .. import serving_vault
        from . import capability, derived_rows, importer
        from .preview import preview_store

        if self.runtime is None or self._idle_released() or not capability.records_summary_enabled(self.root):
            return IMPORT_IDLE_SECONDS
        if serving_vault.read_only(self.root):
            # A batch is new vault content, so a running job waits for a process that serves writes.
            return IMPORT_IDLE_SECONDS
        try:
            # A plain read first: an idle store takes no lease and no checkout.
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                if reader.execute("SELECT 1 FROM import_jobs WHERE state='running' LIMIT 1").fetchone() is None:
                    return IMPORT_IDLE_SECONDS
            with preview_store(self.root, self.runtime):
                # Batches run until the step budget is spent, each in its own transaction, so a derived
                # import keeps its pace with small batches even when foreground demand spaces ticks out.
                # It does not stop for a waiting request, as the views slice does: under steady demand
                # that would leave one batch per tick. A request waits at most the budget and one batch.
                done = importer.run_jobs(self.root, deadline=time.monotonic() + derived_rows.STEP_SECONDS)
        except Exception as error:  # noqa: BLE001 - a refused tick leaves its jobs for a later one
            code = getattr(error, "code", None)
            # A store refusal a later tick outlives is expected while it lasts; only a defect needs its traceback.
            if code in importer.STORE_STATE:
                logger.warning("import jobs could not advance (%s); retrying later", code)
            else:
                logger.warning("import jobs could not advance; retrying later", exc_info=True)
            return IMPORT_RETRY_SECONDS
        return 0.0 if done["batches"] else IMPORT_RETRY_SECONDS

    def _backfill_tick(self):
        """Advance one building projection or rollup by one batch; returns the seconds until the next tick.

        Like imports, it runs only while this release enables records-summary-v1, so slice
        rollback stops it, except for the date index that the recall agenda reads: that index
        belongs to no summary slice, so its seeding and batches run whatever the slice. A plain read finds the work, so an idle store takes no lease and
        no checkout. Each tick runs one collection's projection and rollup batch in one
        writer transaction under the mutation boundary, as the in-process owner, taking the
        building collections in turn; a waiting request is taken before the next batch. A
        collection whose batch is refused waits the retry interval; the others keep advancing.
        """
        from ..governance import principal
        from . import capability, date_index, index_migrations, reference_index, timeline_index
        from .preview import _mutate, preview_store
        from .typed_storage import TypedStorageError

        if self.runtime is None or self._idle_released():
            return IMPORT_IDLE_SECONDS
        summary = capability.records_summary_enabled(self.root)
        # Each index keeps its own mark: a reference seeding skipped while the summary slice is off must still run
        # once the slice is back within the same writer handle.
        references_due = summary and self._references_seeded is not self.runtime._handle
        dates_due = self._dates_seeded is not self.runtime._handle
        if references_due or dates_due:
            # A restored or assembled store may hold declarations with no build state; once per
            # writer handle, seed them so the reference index and the date index warm and build like any
            # other. A plain read finds them first, so a store with nothing to seed takes no checkout.
            try:
                handle = self.runtime._handle
                with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                    unseeded = references_due and reference_index.unseeded(reader)
                    dates_unseeded = dates_due and date_index.unseeded(reader)
                if unseeded or dates_unseeded:
                    with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                        if unseeded:
                            _mutate(self.root, writer.seed_references, _holder_kind="background")
                        if dates_unseeded:
                            _mutate(self.root, writer.seed_dates, _holder_kind="background")
                        handle = writer.handle
                if references_due:
                    self._references_seeded = handle
                if dates_due:
                    self._dates_seeded = handle
            except Exception:  # noqa: BLE001 - a store that cannot seed now is retried next tick
                logger.warning("reference or date index seeding could not run; retrying later", exc_info=True)
                return IMPORT_RETRY_SECONDS
        if summary and timeline_index.requested(self.runtime.path):
            # A timeline query asked for a field's index; its state row makes the field due below.
            try:
                with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                    _mutate(self.root, writer.seed_timeline_indexes, _holder_kind="background")
            except Exception:  # noqa: BLE001 - the asking query asks again when it is retried
                self._retrying("timeline index seeding could not run")
        now = time.monotonic()
        if summary and (self._folds_checked is not self.runtime._handle
                        or any(at <= now for at in self._fold_refused.values())):
            # Once per writer handle, like the seeding above, and again when a refused build's delay ends: a
            # collection whose manifest derives a folded key that its ready plan lacks gets a targeted build,
            # which the batches below then advance. A build that ends starts the next one itself, so this one
            # read is the only per-handle cost.
            try:
                with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                    folded = index_migrations.folded_due(reader)
                self._fold_refused = {cid: at for cid, at in self._fold_refused.items() if cid in folded}
                folded = [cid for cid in folded if self._fold_refused.get(cid, 0.0) <= now]
                if folded:
                    with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                        for collection_id in folded:
                            try:
                                _mutate(self.root, writer.begin_folded_build, collection_id,
                                        _holder_kind="background")
                                self._fold_refused.pop(collection_id, None)
                            except (ValueError, KeyError, TypeError, TypedStorageError):
                                # This collection's own data refused the build. It is retried after the delay
                                # and the others still start theirs. A wrong refusal costs that collection its
                                # title index: its lookup reports it as being prepared until a retry succeeds.
                                logger.warning("folded index build of %s could not start; retrying later",
                                               collection_id, exc_info=True)
                                self._fold_refused[collection_id] = time.monotonic() + IMPORT_RETRY_SECONDS
                # A writer's `handle` is a new proxy on each access and never matches, so record the runtime's own.
                self._folds_checked = self.runtime._handle
            except Exception:  # noqa: BLE001 - a store that cannot check now is retried next tick
                logger.warning("folded index check could not run; retrying later", exc_info=True)
                return IMPORT_RETRY_SECONDS
        try:
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                due = index_migrations.backfill_due(reader)
        except Exception:  # noqa: BLE001 - an unreadable store is retried later
            logger.warning("derived backfill could not read its work; retrying later", exc_info=True)
            return IMPORT_RETRY_SECONDS
        if not summary:
            # Only the date index runs outside the summary slice; its batch leaves the other builds alone.
            due = [(cid, False, False, False, False, dates) for cid, *_, dates in due if dates]
        now = time.monotonic()
        self._backfill_refused = {cid: at for cid, at in self._backfill_refused.items()
                                  if at > now and any(cid == row[0] for row in due)}
        due = [row for row in due if row[0] not in self._backfill_refused]
        if not due:
            return min((at - now for at in (*self._backfill_refused.values(), *self._fold_refused.values())),
                       default=IMPORT_IDLE_SECONDS)
        collection_id, projection, rollup, references, timelines, dates = next(
            (row for row in due if row[0] > self._backfill_last), due[0])
        self._backfill_last = collection_id
        try:
            with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                try:
                    _mutate(self.root, writer.backfill_derived, collection_id, limit=BACKFILL_BATCH_ROWS,
                            projection=projection, rollup=rollup, references=references,
                            timeline=timelines, dates=dates, _holder_kind="background")
                except Exception:  # noqa: BLE001 - one refused collection leaves the others to advance
                    logger.warning("derived backfill of %s could not advance; retrying later",
                                   collection_id, exc_info=True)
                    self._backfill_refused[collection_id] = time.monotonic() + IMPORT_RETRY_SECONDS
        except Exception:  # noqa: BLE001 - a store that cannot be checked out is retried later
            self._retrying("derived backfill could not check out the store")
            return IMPORT_RETRY_SECONDS
        return 0.0

    def _retrying(self, step):
        """Log a maintenance step that failed and retries later, from inside its handler.

        A replica without the writer lease is refused each time a request wakes this thread, and
        in store mode every request does: that refusal is its expected state, so it is said once
        per step and holder, without a traceback. Any other failure is logged in full.
        """
        from ..cli_ops import OpError

        error = sys.exc_info()[1]
        if isinstance(error, OpError) and error.code == "WRITER_LEASE_REQUIRED":
            if self._lease_refused.get(step) != error.message:
                self._lease_refused[step] = error.message
                logger.info("%s until this replica holds the writer lease: %s", step, error.message)
            return
        logger.warning("%s; retrying later", step, exc_info=True)

    def _derived_tick(self):
        """Reconcile a new writer handle's derived file and advance a rebuild one bounded step.

        A restart or a takeover opens a new writer handle, whose first derived tick reconciles
        each derived collection (``derived_rows``). After that, a plain read of the derived file
        finds the rebuilds still running, so an idle store takes no checkout. A rebuild waiting
        on a missing source backs off from ``DERIVED_RETRY_SECONDS`` to ``IMPORT_RETRY_SECONDS``;
        one that finishes lets the import jobs it held continue at once.
        A rebuild is background work: a step ends after
        its batch when another request waits or runs, and the next step waits for it.
        """
        from ..governance import principal
        from . import capability, derived_rows
        from .preview import preview_store

        # The running rebuild's pass continues only from a step that advanced; any other return ends it.
        rebuild, self._derived_pass = self._derived_pass, None
        if self.runtime is None or self._idle_released() or not capability.records_summary_enabled(self.root):
            return IMPORT_IDLE_SECONDS
        try:
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                if reader.execute("SELECT 1 FROM collections WHERE derived=1 LIMIT 1").fetchone() is None:
                    return IMPORT_IDLE_SECONDS
            if self._derived_handle is not None and self._derived_handle is self.runtime._handle \
                    and not derived_rows.rebuilds_pending(self.runtime.path):
                return IMPORT_IDLE_SECONDS
            if rebuild is not None:
                # A rebuild is one bulk pass across its steps: before the next one it waits while
                # another request runs (``foreground_priority``), holding no boundary and no store
                # checkout, so a handoff or a publication never waits on it. A store request ends
                # the wait (``call``), and the step then ends after one batch (``_aside``).
                foreground_priority.give_way(rebuild, owner=self._owner)
            with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                outcome = derived_rows.step(self.root, writer, aside=self._aside)
                self._derived_handle = writer.handle
        except Exception:  # noqa: BLE001 - a refused step leaves the rebuild for a later tick
            logger.warning("derived collection rows could not advance; retrying later", exc_info=True)
            return IMPORT_RETRY_SECONDS
        if outcome == "advanced":
            self._derived_pass = rebuild or foreground_priority.PassBudget()
        if outcome == "done":
            self._ticks["import"] = 0.0
        if outcome == "stopped":
            # Preserve a quick transient retry without repeatedly taking the boundary for persistent missing sources.
            retry = self._derived_retry
            self._derived_retry = min(retry * 2, IMPORT_RETRY_SECONDS)
            return retry
        self._derived_retry = DERIVED_RETRY_SECONDS
        return {"advanced": 0.0, "done": 0.0,
                "mismatched": IMPORT_RETRY_SECONDS}.get(outcome, IMPORT_IDLE_SECONDS)

    def _anchors_tick(self):
        """Retain hand-offs and run one bounded unit of authority or page work."""
        from ..governance import principal
        from ..vault_store import mode as store_mode
        from ..vault_store import projector, unit_anchors
        from .preview import preview_store

        if self.runtime is None:
            return IMPORT_RETRY_SECONDS
        try:
            if not store_mode.store_mode_for_reads(self.root):
                return IMPORT_RETRY_SECONDS
            if self._anchor_inbox.pending():
                with (principal.library_scope(), preview_store(self.root, self.runtime) as writer,
                      projector._holding_boundary(self.root, "retain-unit-anchors")):
                    unit_anchors.persist(self._anchor_inbox, writer)
            if self._anchor_check is not None and self._anchor_check[1].done():
                request, check = self._anchor_check
                checked, prepared = check.result()
                if time.monotonic() - checked > self.manager._mutation_timeout_seconds:
                    prepared = unit_anchors.Outcome.RETRY
                with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                    landed = unit_anchors.run(writer, request, prepared)
                if landed:
                    self._anchor_batch = deque(item for item in self._anchor_batch if item.unit_ref not in landed)
                self._anchor_check = None
                return 0.0
            if self._anchor_check is not None:
                return IMPORT_IDLE_SECONDS
            if not self._anchor_batch:
                with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                    self._anchor_batch.extend(unit_anchors.pending(reader, time.time()))
                    if not self._anchor_batch:
                        (due,) = reader.execute(
                            "SELECT min(next_attempt_at) FROM store_unit_anchor_requests"
                        ).fetchone()
                        return IMPORT_RETRY_SECONDS if due is None else max(0.0, due - time.time())
            request = self._anchor_batch.popleft()
            if request.expires_at is not None and request.expires_at <= time.time():
                with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                    unit_anchors.run(writer, request, unit_anchors.Outcome.EXPIRED)
                return 0.0
            check = self._start_anchor_check(request)
            self._anchor_check = request, check
            return IMPORT_IDLE_SECONDS
        except projector.BoundaryBusy:
            return IMPORT_IDLE_SECONDS
        except Exception:  # noqa: BLE001 - this step never loses a request on a failed commit
            self._anchor_check = None
            logger.debug("unit anchor request could not advance", exc_info=True)
            return IMPORT_RETRY_SECONDS

    def _start_anchor_check(self, request):
        """Prepare one anchor without retaining a writer checkout or vault boundary."""
        from ..vault_store import unit_anchors

        result = Future()

        def verify():
            try:
                authority = unit_anchors.origin_authority(request)
                checked = time.monotonic()
                prepared = authority
                if not isinstance(authority, unit_anchors.Outcome):
                    prepared = unit_anchors.prepare(self.root, request, authority, time.time())
                    if time.monotonic() - checked > self.manager._mutation_timeout_seconds:
                        current = unit_anchors.origin_authority(request)
                        checked = time.monotonic()
                        if current != authority:
                            prepared = current if isinstance(current, unit_anchors.Outcome) else unit_anchors.Outcome.RETRY
            except Exception:  # noqa: BLE001 - loss of the authority service is retryable
                logger.debug("unit anchor could not be prepared", exc_info=True)
                checked = time.monotonic()
                prepared = unit_anchors.Outcome.RETRY
            result.set_result((checked, prepared))
            self._anchor_wake.set()
            _wake_idle(self)

        threading.Thread(target=verify, name="exomem-unit-anchor-authority", daemon=True).start()
        return result

    def _registry_batch_yields(self, now):
        """Whether the next batch of a registry pass stands aside for the saves that wait in the write intake.

        The thread serves a queued request before a tick, but the intake hands its saves over one at a
        time, so a batch started in the gap between two of them made the next save wait for the whole
        batch. The batch yields while the intake holds a save, until ``REGISTRY_YIELD_SECONDS`` after it
        first yielded; a pass that has yielded that long runs one batch, so it still finishes.
        """
        from .. import write_intake

        drainer = write_intake.drainer_for(self.root)
        if drainer is None or not drainer.has_backlog():
            self._registry_yield_since = None
            return False
        if self._registry_yield_since is None:
            self._registry_yield_since = now
        return now - self._registry_yield_since < REGISTRY_YIELD_SECONDS

    def _registry_tick(self):
        """Derive a store-mode vault's pages again after a commit changed its registries or policy.

        The job is ``vault_store.rederive``: one bounded transaction per tick, resumed from the
        store's own cursor after a restart. A batch holds the thread for about one derivation slice
        (``derivation.SLICE_SECONDS``), or for one piece of up to four pages where that takes longer. It
        ends sooner between its pieces when a request waits (``_aside``), so a save sent during a batch
        waits for one piece, not the whole batch. A
        plain read decides first, as the import and derived
        ticks do: a file-mode vault costs one stat of the manifest, and a store-mode vault whose
        rows already reflect the overlay, or that waits for the projector, costs one read. Only a
        batch that can run takes the store checkout, under the derived-row authority that a drain
        holds: no batch takes the vault's mutation boundary, and none runs while an intent is due.
        """
        from ..governance import policy, principal
        from ..vault_store import derivation, rederive
        from ..vault_store import mode as store_mode
        from .preview import preview_store

        if self.runtime is None or self._idle_released():
            return IMPORT_IDLE_SECONDS
        try:
            if not store_mode.store_mode_for_reads(self.root):
                return IMPORT_RETRY_SECONDS
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                outcome = rederive.pending(reader, self.root)
                if outcome == rederive.READY and derivation.due(reader):
                    # Committed pages derive first; the job re-derives rows that are current.
                    outcome = rederive.WAITING
            if outcome == rederive.READY and self._registry_batch_yields(time.monotonic()):
                # A save that waits in the intake reaches the thread before this batch does.
                return IMPORT_IDLE_SECONDS
            if outcome == rederive.READY:
                # Derived rows only, so the batch holds no vault boundary, as a drain does.
                with (principal.library_scope(), preview_store(self.root, self.runtime) as writer,
                      state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot(),
                      derivation.scope(self.root)):
                    # The drain's slice, below the intake wait (`write_intake.intake_wait_seconds`) that a save
                    # waits for this thread: a longer batch, such as one long piece, makes a save sent during it queue.
                    outcome = rederive.settle(self.root, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS,
                                              stop=self._aside)
                self._registry_yield_since = None
        except Exception:  # noqa: BLE001 - a refused batch leaves the rows behind the store, and a later tick retries
            logger.warning(
                "the registry state of the vault store could not advance; retrying later",
                exc_info=True,
            )
            return IMPORT_RETRY_SECONDS
        return {rederive.ADVANCED: 0.0, rederive.WAITING: DERIVED_RETRY_SECONDS}.get(
            outcome, IMPORT_IDLE_SECONDS
        )

    def _scopes_tick(self):
        """Derive the stored scope sets that a commit did not write, or that a new epoch made old.

        The job is ``vault_store.scope_pass``: one bounded transaction per tick, resumed from the store's own
        cursor after a restart, and never while the registry pass or an intent is due. A plain read decides
        first, as the registry tick does, so a tick with nothing to do opens no writer.
        """
        from ..governance import policy, principal
        from ..vault_store import derivation, rederive, scope_pass
        from ..vault_store import mode as store_mode
        from .preview import preview_store

        if self.runtime is None or self._idle_released():
            return SCOPES_IDLE_SECONDS
        if self._scope_retry is None:
            self._scope_retry = scope_pass.Retry()
        try:
            if not store_mode.store_mode_for_reads(self.root):
                return IMPORT_RETRY_SECONDS
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                outcome = scope_pass.pending(reader, self.root, self._scope_retry)
                if outcome == rederive.READY and derivation.due(reader):
                    # Committed pages derive first; the pass derives rows that are current.
                    outcome = rederive.WAITING
            if outcome == rederive.READY:
                # Derived rows only, so the batch holds no vault boundary, as a drain does. It reads the host's
                # configuration live, once: each page of the batch asks for it once for each registry.
                with (principal.library_scope(), preview_store(self.root, self.runtime) as writer,
                      state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot(),
                      derivation.scope(self.root), state_paths.resolution_scope()):
                    outcome = scope_pass.settle(self.root, writer, self._scope_retry)
        except Exception:  # noqa: BLE001 - a refused batch leaves the rows behind the store, and a later tick retries
            logger.warning(
                "the scope sets of the vault store could not advance; retrying later",
                exc_info=True,
            )
            return IMPORT_RETRY_SECONDS
        if outcome in (rederive.ADVANCED, rederive.WAITING):
            return 0.0 if outcome == rederive.ADVANCED else DERIVED_RETRY_SECONDS
        # Rows that stayed unresolved wait for their own delay, which may fall due before the next look at the epoch.
        retry = self._scope_retry
        return min(SCOPES_IDLE_SECONDS, retry.wait(time.monotonic())) if retry.due else SCOPES_IDLE_SECONDS

    def _merge_tick(self):
        """Merge a full-text index that holds many old entries, one short step per tick.

        The job is ``vault_store.text_merge``. It waits for the queue of pages to derive, because each derived page adds
        entries, and it rests after each step. A plain read decides first, so a tick with nothing to do opens no writer.
        """
        from ..governance import policy, principal
        from ..vault_store import derivation, rederive, text_merge
        from ..vault_store import mode as store_mode
        from .preview import preview_store

        if self.runtime is None or self._idle_released():
            return text_merge.LOOK_SECONDS
        if self._merging is None:
            self._merging = text_merge.Merging()
        try:
            if not store_mode.store_mode_for_reads(self.root):
                return text_merge.LOOK_SECONDS
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                if derivation.due(reader):
                    return DERIVED_RETRY_SECONDS
                if not self._merging.look(reader, time.monotonic()):
                    return text_merge.LOOK_SECONDS
            began = time.monotonic()
            # Index segments only, so the step holds no vault boundary, as a drain does.
            with (principal.library_scope(), preview_store(self.root, self.runtime) as writer,
                  state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot(),
                  derivation.scope(self.root)):
                outcome = text_merge.step(writer, self._merging)
        except Exception:  # noqa: BLE001 - an index that is not merged still answers, and a later tick retries
            logger.warning("a full-text index of the vault store could not be merged; retrying later", exc_info=True)
            self._merging = None
            return text_merge.LOOK_SECONDS
        return (time.monotonic() - began) * text_merge.REST_SHARE if outcome == rederive.ADVANCED else 0.0

    def _proofs_tick(self):
        """Prove each collection's history after a start, one short step per tick (`ReleaseCache.prove_histories`).

        A proof lives as long as the writer handle. Without this step the first request that inspects a collection
        after a start checks its whole history, which takes many seconds for a large one.
        """
        from ..governance import policy, principal
        from . import history
        from .preview import preview_store

        if self.runtime is None or self._idle_released():
            self._proofs_rest = 0.0  # the next writer handle holds no proof
            return IMPORT_IDLE_SECONDS
        now = time.monotonic()
        if now < self._proofs_rest:
            return self._proofs_rest - now  # every write wakes the ticks, and a commit keeps its own proof
        ends, rest = now + PROOF_SLICE_SECONDS, PROOF_REST_SECONDS
        try:
            # It writes nothing, so it holds no vault boundary.
            with (principal.library_scope(), preview_store(self.root, self.runtime) as writer,
                  state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot()):
                # One snapshot, so a commit of another process cannot fall between two reads of one history.
                with writer.read_snapshot():
                    writer.handle.release_cache.prove_histories(
                        pause=lambda: time.monotonic() >= ends or self._aside())
        except history.Paused:
            return 0.0
        except Exception:  # noqa: BLE001 - a request proves for itself what this step could not
            logger.warning("the histories of the collections could not be checked ahead; retrying later", exc_info=True)
            rest = IMPORT_RETRY_SECONDS
        self._proofs_rest = time.monotonic() + rest
        return rest

    def _lineage_tick(self):
        """Derive the sensitivity lineage that commits left owed: page debt, Records rows and rechecks.

        The job is ``vault_store.sensitivity_lineage``: one bounded transaction per tick, never while an intent is
        due, so a saved page's own derivation writes its lineage first. A plain read decides first, so a tick with
        nothing to do opens no writer.
        """
        from ..governance import policy, principal
        from ..vault_store import derivation, rederive, sensitivity_lineage
        from ..vault_store import mode as store_mode
        from .preview import preview_store

        if self.runtime is None or self._idle_released():
            return SCOPES_IDLE_SECONDS
        try:
            if not store_mode.store_mode_for_reads(self.root):
                return IMPORT_RETRY_SECONDS
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                outcome = sensitivity_lineage.pending(reader, self.root)
                if outcome == rederive.READY and derivation.due(reader):
                    # Committed pages derive first, and their derivation writes their lineage.
                    outcome = rederive.WAITING
            if outcome == rederive.READY:
                # Derived rows only, so the batch holds no vault boundary, as a drain does.
                with (principal.library_scope(), preview_store(self.root, self.runtime) as writer,
                      state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot(),
                      derivation.scope(self.root)):
                    outcome = sensitivity_lineage.settle(
                        self.root, writer, deadline=time.monotonic() + derivation.SLICE_SECONDS, stop=self._window_stop())
        except Exception:  # noqa: BLE001 - a refused batch leaves the debt rows, and a later tick retries
            logger.warning("the sensitivity lineage of the vault store could not advance; retrying later", exc_info=True)
            return IMPORT_RETRY_SECONDS
        return {rederive.ADVANCED: 0.0, rederive.WAITING: DERIVED_RETRY_SECONDS}.get(outcome, SCOPES_IDLE_SECONDS)

    def _aside(self):
        """Whether background work ends after its current batch or window, which only frees the store sooner.

        A derived rebuild step and a views tick's run of edit-back windows both ask it. It is
        true when a store request is queued, a lease handoff drains the store's borrowers, a writer
        waits for the boundary, or another request runs. The
        waiter count is checked on its own: a request that awaits bulk work releases the passes it
        waits on, so ``foreground_elsewhere`` is then false, however many writers wait.
        """
        return (bool(self._requests) or self.manager._store_handoff
                or self.manager._mutation_coordinator_for(self.root).waiter_count() > 0
                or foreground_priority.foreground_elsewhere(owner=self._owner))

    def _write(self, method, *args, **kwargs):
        """Run one of a views tick's store writes on live placement and policy, not the tick's read scope.

        The same rule as ``_serve``: a write decides on the policy and placement it finds after
        waiting for the mutation boundary, never on the ones the tick read before the wait.
        """
        from ..governance import policy
        from .preview import _mutate

        with state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot():
            # The store thread's own writes hold as "background", the kind this process's bookkeeping
            # holds use: no interactive waiter and no governed write feeds on them.
            return _mutate(self.root, method, *args, _holder_kind="background", **kwargs)

    def _window_stop(self, minimum=None):
        """The stop test of one views window or lineage batch: `_aside`, but only once it has run its minimum.

        The clock starts at the first question, which a window asks at its entry, so a window that
        starts always does its first rows however busy the store is (`VIEWS_WINDOW_MIN_SECONDS`).
        """
        opened = []

        def stop():
            now = time.monotonic()
            if not opened:
                opened.append(now)
            return now - opened[0] >= (VIEWS_WINDOW_MIN_SECONDS if minimum is None else minimum) and self._aside()

        return stop

    def _views_tick(self):
        """Apply settled view edits, then publish pending views; returns the seconds until the next tick,
        negative for a tick that yielded and stays overdue.

        It runs while the release enables ``collection-views-v1`` or ``records-summary-v1``,
        unless the vault's rollback disabled it. Under ``collection-views-v1``, edit-back
        (``edit_back``) reads every item, manifest and log view at its first tick and every 60 s
        after, outside the write transaction, and turns each settled edit into a governed
        update or a held correction. Then a committed change's pending views, such as
        summary pages and log views, publish a window at a time through the store's reconcile path, as
        the in-process owner. A window holds at most
        ``VIEW_BATCH_PATHS`` paths, so one collection's summary pages at their bounds. A
        view installed by one pass is confirmed current by the next, so two passes follow
        each maintenance wake; views still pending then, which cannot publish yet, wait for
        the next wake or the retry interval. Import status polling preserves these passes
        and retry deadlines. Watcher notifications force exact-path reads. Every edit-back or
        census turn uses one bounded window. While no request waits (``_aside``), one checkout
        runs further windows for up to ``VIEW_SLICE_SECONDS``, so a census pays its checkout,
        policy and release checks once per slice, not once per window.

        A history too long for one turn keeps its place and goes on in the next one, in a starved
        turn too: no turn walks it to its end while a request waits.

        The tick reads under one view of path placement and governance policy, opened per tick
        and never kept across two. Its store writes decide live (``_write``).

        After this process released the lease on idle, a tick takes the lease again only for work
        it proved without it (``_view_work_needs_lease``); the store thread's own ticks must not
        undo the release. Otherwise it does nothing. A request or a watcher hint takes it as before.

        A tick that starts after a quiet gap (``_tick_may_start``) works as above, but returns
        before its first publication path when a request waits, and a window a request reaches
        mid-pass ends between its rows the same way. The pass then stays owed and the tick keeps
        its age, so the starvation bound still counts from when it fell due. A starved tick
        (``_starved``) runs a single bounded window and publishes a single path, even beside
        a waiting request, so each pass still moves under continuous demand.
        """
        from ..governance import policy

        try:
            with state_paths.resolution_scope(), policy.request_policy_snapshot():
                return self._views_work()
        except mutation_lock.WaitEnded:
            self._views_owed = True  # the pass that stopped for a request stays views work (`_maintaining`)
            raise

    def _views_work(self):
        from .. import reserved_paths
        from ..governance import principal
        from . import capability, chain, edit_back
        from .preview import preview_store

        # A starved tick runs one bounded turn whatever else is going on; any other yields at its next seam.
        starved = self._starved("views", time.monotonic())
        owed, self._views_owed = self._views_owed, False  # this tick runs the owed pass, unless it yields
        if self.runtime is not None and self._idle_released():
            # Decided before any store read, from the release alone. Proven work goes on to the checks below,
            # which read the store, so a per-vault rollback still ends the tick there.
            views = capability.collection_views_enabled()
            self._view_retry_at = 0.0 if views else time.monotonic() + IMPORT_IDLE_SECONDS
            if not self._view_work_needs_lease(views, owed):
                return IMPORT_IDLE_SECONDS
        if self.runtime is None or not capability.views_published(self.root):
            self._view_retry_at = time.monotonic() + IMPORT_IDLE_SECONDS
            return IMPORT_IDLE_SECONDS
        views = capability.collection_views_enabled(self.root)
        self._view_retry_at = 0.0 if views else time.monotonic() + IMPORT_IDLE_SECONDS
        if views and (self._edit_back is None or self._edit_handle is not self.runtime._handle):
            self._edit_back = edit_back.EditBack()
        with self._condition:
            changes = [change for change, checked in self._view_changes.items() if not checked][:VIEW_BATCH_PATHS]
            for change in changes:
                self._view_changes[change] = True
            dirty = self._view_census_needed
            self._view_census_needed = False
        paths = {path for path, destination, directory in changes if destination is None and not directory}
        # Without edit-back, the publication pass alone sets the next tick, as before it existed.
        wait = self._edit_back.wait(time.monotonic()) if views else float("inf")
        if views and (changes or dirty):
            wait = 0.0
        if views and wait <= 0:
            try:
                with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                    defer_physical = bool(reserved_paths.identity_projection_wait(self.root))
                    owned = self._edit_back.notify(writer, paths)
                    self._edit_back.hints(writer, [change for change in changes
                                                  if change[0] not in owned or change[1] is not None or change[2]], dirty)

                    def mutate(method, *args, **kwargs):
                        before = chain.recorded_head(writer.connection)
                        result = self._write(method, *args, **kwargs)
                        if chain.recorded_head(writer.connection) != before:
                            # A new canonical edit needs its own install and confirmation passes.
                            self._wake_views()
                        return result

                    started = time.monotonic()
                    wait = self._edit_back.run(writer, now=started, mutate=mutate, limit=VIEW_BATCH_PATHS,
                                               defer_physical=defer_physical)
                    self._edit_handle = self.runtime._handle
                    self._sweep_seen.update(self._sweep_pending)  # a leased pass has now run on what woke it
                    self._sweep_pending = {}
                    with self._condition:
                        for change in changes:
                            if self._view_changes.get(change) is True:
                                del self._view_changes[change]
                    # The census holds these hints now, so a later window's failure must not return them.
                    changes, dirty = [], False
                    # Each window still proves ownership and authorizes its own writes; only the
                    # checkout's admission is shared, and a waiting request ends the slice.
                    while (wait <= 0 and not starved and not self._aside() and not self._stopping()
                           and time.monotonic() - started < VIEW_SLICE_SECONDS):
                        wait = self._edit_back.run(writer, now=time.monotonic(), mutate=mutate,
                                                   limit=VIEW_BATCH_PATHS, defer_physical=defer_physical)
            # An edit that cannot be classified now is read again later. A wait that ended for a
            # request (`_maintaining`) is no failure: the hints go back with no retry delay.
            except (Exception, mutation_lock.WaitEnded) as error:  # noqa: BLE001
                stopped = isinstance(error, mutation_lock.WaitEnded)
                if not stopped:
                    self._retrying("collection view edits could not be applied")
                    wait = IMPORT_RETRY_SECONDS
                    self._view_retry_at = time.monotonic() + IMPORT_RETRY_SECONDS
                self._sweep_pending, self._sweep_seen = {}, {}  # the next sweep finds the edits again
                with self._condition:
                    self._view_census_needed |= dirty
                    for change in changes:
                        if change in self._view_changes:
                            self._view_changes[change] = False
                if stopped:
                    raise
        with self._condition:
            if views and self._view_retry_at <= time.monotonic() \
                    and any(not checked for checked in self._view_changes.values()):
                wait = 0.0
        if projection_wait := reserved_paths.identity_projection_wait(self.root):
            self._views_owed |= owed
            return min(wait, projection_wait, IMPORT_IDLE_SECONDS)
        try:
            from . import history
            from . import views as view_files  # `views` is this tick's edit-back switch

            # Every file-held input of a history release, not the policy alone: no census render repairs the rest.
            inputs = history.release_inputs(self.root)
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                queued = self._history_queued(reader, inputs)
            if not queued and views and self._history_policy is None:
                # A start: nothing says that the release inputs moved, so compare before writing a page again.
                if not self._compare_history(inputs, starved=starved):
                    # A tick that gave way keeps its age, so a run of requests cannot hold the pass at one place.
                    self._views_owed = True
                    wait = self._ticks["views"] - time.monotonic() if not starved and self._aside() else 0.0
            elif not queued:
                self._history_compared = None
                with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                    inputs = self._write(writer.invalidate_history_pages)
                    self._history_policy = (*self._store_ids(writer.connection), inputs,
                                            *chain.recorded_head(writer.connection))
                self._views_look_at = 0.0  # the pages queued just now are due, whatever the last idle look found
            if queued and not owed and self._views_passes >= 2 and time.monotonic() < self._views_look_at:
                return min(wait, IMPORT_IDLE_SECONDS)  # only files that can never be written, and no write since
            if self._views_after is None:
                # A pass under way goes on from its place without reading every pending row again.
                with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                    publishable, unpublishable = view_files.pending_views(reader)
                self._say_views_stopped(unpublishable)
                if not publishable:
                    # A write starts at pass 0 again. A row that something else queues waits for the later look.
                    self._views_passes = 2 if unpublishable else 0
                    self._views_look_at = time.monotonic() + IMPORT_RETRY_SECONDS
                    return min(wait, IMPORT_IDLE_SECONDS)
            if not starved and self._aside():
                # Leave the pass where it is and owed, so it stays views work, and keep this tick's age, so
                # a run of yields cannot reset the starvation clock: a starved tick still publishes a path.
                self._views_owed = True
                return self._ticks["views"] - time.monotonic()
            with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
                # Finish one path even under continuous demand; release its boundary before checking for readers.
                pause, paused = self._window_stop(STARVED_WALK_SECONDS if starved else None), False
                for _ in range(VIEW_BATCH_PATHS):
                    result = self._write(writer.reconcile_views, limit=1,
                                         after=self._views_after, pending_only=True,
                                         # A window ends between its rows when the store is wanted, as the
                                         # handoff drain's windows do; a starved tick finishes the path it began.
                                         stop=None if starved else self._window_stop(),
                                         # A pass over a long history keeps its place, so it gives way even then.
                                         pause=pause, history_waits=self._history_waits,
                                         missing_ready=writer.handle.census(self.root).missing_ready if views else None)
                    self._views_after = result["next_path"]
                    paused |= result.get("paused", False)
                    if (starved and not result["examined"] and self._views_after is not None
                            and not self._stopping()):
                        # A paused history published nothing and keeps its place. Look past it on the same clock.
                        continue
                    if self._views_after is None or self._aside() or self._stopping():
                        break
        except Exception:  # noqa: BLE001 - views a tick cannot publish stay pending for a later one
            self._retrying("pending collection views could not publish")
            self._views_after = None
            return min(wait, IMPORT_RETRY_SECONDS)
        if not starved and self._views_after is not None and self._aside():
            # A request that arrived mid-window stopped it between rows: the rest stays pending and
            # owed, and the tick keeps its age, exactly as when `_aside()` fired before the pass.
            self._views_owed = True
            return self._ticks["views"] - time.monotonic()
        if self._views_after is None and paused:
            # A history that keeps its place is not done, so this was no completed pass: go on in the next turn.
            self._views_owed = True
            return min(wait, 0.0)
        if self._views_after is None:
            self._views_passes += 1
            if self._views_passes == 0:
                self._views_owed = True
        return min(wait, 0.0 if self._views_after is not None or self._views_passes < 2 else IMPORT_RETRY_SECONDS)

    def _say_views_stopped(self, stopped):
        """Log once per collection that its pending views are not tried; inspect and doctor say it too."""
        from . import views

        for cid, (_count, fault) in stopped.items():
            if cid not in self._views_stopped:
                logger.warning("collection %s: %s", cid, views.refused_sentence(fault))
        self._views_stopped = frozenset(stopped)

    def _idle_released(self):
        """Whether this process released the lease on idle and has not taken it again.

        While it holds, a tick opens neither the store nor the lease: the release drained the work, and
        a request takes the lease again (a views tick also, for work it proved without it).
        A lost lease or a standby store is not this: its ticks run as before."""
        return self.manager._store_released and self.manager._fencing_token is None

    @staticmethod
    def _store_ids(conn):
        ids = dict(conn.execute("SELECT key,value FROM store_meta WHERE key IN (?,?)",
                                (schema.META_STORE_ID, schema.META_INSTANCE_ID)))
        return ids.get(schema.META_STORE_ID), ids.get(schema.META_INSTANCE_ID)

    def _history_queued(self, reader, inputs):
        """Whether the drain already queued the history pages of this store, instance and release inputs.

        The writer handle is not part of the answer: taking the lease again opens a new one over the
        same store, whose pages are as current as before. A store that moved on from the head the
        drain saw is the same store; one that forked or went back, another instance, or other
        release inputs call for every page again."""
        from . import chain

        if self._history_policy is None:
            return False
        store_id, instance_id, queued_inputs, *head = self._history_policy
        if queued_inputs != inputs or self._store_ids(reader) != (store_id, instance_id):
            return False
        # nosemgrep: ep-word-membership -- chain.head_relation returns these closed relation tokens.
        return chain.head_relation(reader, *head) in ("same", "ancestor")

    def _compare_history(self, inputs, *, starved):
        """Queue the history pages that a start finds outdated, a window at a time; whether every page was compared.

        A new process cannot know whether the release inputs, or the code that renders a page, changed while no
        process ran. A page that still holds its render needs no write. Each write takes the mutation boundary
        and makes every kept read stale, so writing all pages again slows every request for as long as it takes.
        Edit-back finds a page file that somebody changed, so without it a start queues every page."""
        from ..governance import principal
        from . import chain
        from .preview import preview_store

        started = time.monotonic()
        with principal.library_scope(), preview_store(self.root, self.runtime) as writer:
            basis = (*self._store_ids(writer.connection), inputs)
            if self._history_compared is None or self._history_compared[0] != basis:
                self._history_compared = basis, ("", ""), chain.recorded_head(writer.connection)
            _, after, head = self._history_compared
            while after is not None:
                if not starved and (self._aside() or self._stopping() or time.monotonic() - started >= VIEW_SLICE_SECONDS):
                    return False
                stale, after = writer.stale_history_pages(after, limit=VIEW_BATCH_PATHS, pause=self._window_stop(
                    STARVED_WALK_SECONDS if starved else None))
                if stale:
                    self._write(writer.queue_history_pages, stale)
                    self._views_look_at = 0.0  # these pages are due, whatever the last idle look found
                self._history_compared = basis, after, head
                if starved:
                    break
        if after is not None:
            return False
        self._history_policy, self._history_compared = (*basis, *head), None
        self._wake_views()  # pages that waited for the comparison (`_history_waits`) are due now
        return True

    def _history_waits(self, cid):
        """Whether a start has yet to compare this collection's history pages, so that a save there queues them all."""
        return self._history_compared is not None and self._history_compared[1][0] <= cid

    def _view_work_needs_lease(self, views, owed):
        """Whether a views tick after an idle release has work that needs the lease, proven without it.

        Watcher hints, a publication pass left owed, a first pass never run, release inputs the
        queued history pages predate, and an edited view file all prove work. Nothing else does:
        the release drained the views, and only a leased writer commits new ones."""
        from . import history

        with self._condition:
            hinted = self._view_census_needed or any(not checked for checked in self._view_changes.values())
        if hinted or owed or self._views_after is not None or self._history_policy is None \
                or (views and self._edit_back is None):
            return True
        try:
            if history.release_inputs(self.root) != self._history_policy[2]:
                return True
        except Exception:  # noqa: BLE001 - inputs that cannot be read go to the leased tick, which reports them
            return True
        return views and self._view_file_changed()

    def _view_file_changed(self):
        """Whether a view file differs from the store's record, by a sweep that takes no lease.

        It stands in for the leased full pass of edit-back and repeats at the same cadence, so an
        owner's edit is absorbed with the watcher off. It yields to any waiting request between pages and
        continues from where it stopped. A change found wakes the tick once, and the tick's leased pass
        then remembers it: a view that pass left changed does not wake the tick again until its file or
        its record changes. A wake that fails before that pass runs forgets it, and the next sweep finds it."""
        from . import edit_back

        started = time.monotonic()
        if self._sweep_after is None:
            if started < self._sweep_due:
                return False
            self._sweep_after = ""
        found = False
        try:
            with connection.store_reader(self.runtime.path, self.runtime.reader_pool()) as reader:
                while self._sweep_after is not None:
                    changed, self._sweep_after = edit_back.changed_views(reader, self.root, after=self._sweep_after)
                    fresh = {path: seen for path, seen in changed.items() if self._sweep_seen.get(path) != seen}
                    if fresh:
                        self._sweep_pending = fresh
                        self._sweep_after, found = None, True
                    elif self._sweep_after is not None and (
                            self._aside() or self._stopping() or time.monotonic() - started >= VIEW_SLICE_SECONDS):
                        return False
        except Exception:  # noqa: BLE001 - a store that cannot be read now proves no work; the next sweep retries
            logger.warning("view files could not be compared with the idle store; retrying later", exc_info=True)
            self._sweep_after = None
        self._sweep_due = started + edit_back.FULL_PASS_SECONDS
        return found

    def _close(self):
        from .. import due_state_queue
        from ..vault_store import foreign_commits
        from ..vault_store.unit_anchors import record_dropped

        try:
            # No core may commit to a store that nobody follows (`save_door.serve`), and the queue's last stamp
            # covers the core's last commit only once that is followed.
            with save_door.window(self.root):
                self._follow_core()
                due_state_queue.stop(self.root)
                foreign_commits.stop(self.root)
        except connection.CollectionStoreError:
            logger.warning("the save core could not be stopped, so its commits are followed to the end", exc_info=True)
            # Drain and save the projection while the store still serves its snapshots.
            due_state_queue.stop(self.root)
        record_dropped(self.root, self._anchor_inbox.close())
        with self._condition:
            self._closed = True
            for request in self._requests:
                request.taken = True
                request.error = (
                    TerminalReadUnavailable("store_closed")
                    if request.execution == "terminal"
                    else connection.busy("the collection store is shutting down")
                )
                request.done.set()
                self._record_requests.discard(request)
            self._requests.clear()
            self._tell_door()
            self._condition.notify_all()
        with _SERVERS_LOCK:
            if _SERVERS.get(self.root) is self:
                del _SERVERS[self.root]
        if self.runtime is not None:
            self.runtime.retire_idle_handle()
        if self._stack is not None:
            self._stack.close()
