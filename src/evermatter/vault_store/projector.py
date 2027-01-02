"""The projector of a store-mode vault (OpenSpec make-vault-store-canonical D4 and D5, task 4.1).

The store holds each page's exact bytes and the Markdown files are its projection. A commit queues
one intent for each path it changed, and the projector makes the file on disk say what the store
says: it writes a page, removes a deleted file, or renames a moved one. A file is durable before the
projection manifest records it, so a kill at any point leaves an intent for the next start.

The projector never overwrites a person's work. Before it replaces or removes a file it compares
the file's hash with the manifest. A file that matches is Evermatter's own projection. A file with the
hash of bytes that the audit trail shows Evermatter wrote for this path in its current life, which a
kill left unrecorded, is Evermatter's own projection too. Any other file is held in ``store_held`` and
left alone, and so is a projected file that has gone missing, unless the audit trail shows that
Evermatter removed it. A held path stays unprojected until something resolves the hold. This module
does not resolve holds.

Every manifest, queue and hold write runs as store-thread work, one short transaction each, inside
the vault mutation guard that the store thread takes for it (``store_thread_runner``). The
projector thread holds no mutation boundary while it waits for the store thread. At a busy boundary
it asks again, a bounded time, and then leaves the intent queued for the next pass.
"""

from __future__ import annotations

import enum
import hashlib
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING, Protocol, TypeVar

from .. import held_fs, mutation_lock, request_budget, reserved_paths, vault
from ..collection_store import preview, runtime
from ..governance import artifact_census
from . import mode, ownership, read, relationship_files, relationships, write

if TYPE_CHECKING:
    from ..collection_store.writer import CollectionWriter
    from ..kbdir import Managed

log = logging.getLogger(__name__)

POLL_SECONDS = 1.0
#: How long one step of a pass waits out a busy vault boundary, and how long it pauses between two asks.
#: Saves that overlap leave the boundary free for short moments only, which a poll as rare as the one
#: above misses. Each ask waits for nothing, so a writer that waits still goes first.
BUSY_WAIT_SECONDS = 5.0
BUSY_POLL_SECONDS = 0.05
#: Intents listed per query. A listing carries no bodies, so this bounds only the rows in memory.
LISTING_PAGE = 128
STOP_TIMEOUT_SECONDS = 15.0
#: What the projector spends on one intent, an estimate: the drain bound and the grace below read it.
INTENT_SECONDS = 0.07
#: How long a clean service stop lets the projector work through the queue before it stops
#: (``Projector.stop``). At ``INTENT_SECONDS`` an intent that is some 70 intents. It ends inside the
#: stop timeout above and leaves room in a managed service's 30 s stop for the other workers. What is
#: still queued then stays queued, and the next start projects it.
DRAIN_ON_STOP_SECONDS = 5.0
#: How long an idle projector takes to reach a new intent: one poll wait, then one listing page of
#: intents ahead of it. A save reply says its file catches up shortly only inside this; a file that
#: waits longer waits on something other than an ordinary pass, such as a busy boundary.
PROJECTION_GRACE_SECONDS = POLL_SECONDS + LISTING_PAGE * INTENT_SECONDS
#: The most that a hold copies into the store. A held edit is one SQLite blob; a file above this
#: stays on disk, untouched, and is held by its hash alone. The hash, not the size, says whose.
HELD_BODY_LIMIT = 64 * 1024 * 1024
#: The two kinds of ``store_held`` row, which the table's own CHECK fixes: a person's changed bytes,
#: and a person's delete.
HELD_EDIT = "edit"
HELD_DELETE = "delete"

#: Runs bookkeeping where the store's writer lives: ``run(work)`` calls ``work(writer)`` there.
Runner = Callable[[Callable[["CollectionWriter"], None]], None]


#: The states of a written path's file that a save reply reports (OpenSpec land-every-valid-save,
#: decision 8). The set is this module's own: the queue and the hold table decide which one holds.
PROJECTED = "projected"
PENDING = "pending"
HELD = "held"
UNKNOWN = "unknown"


#: How long a save reply may spend reading where its files stand: the reply is on the path meant to stay
#: sub-second, and a read that runs past this is ``unknown``, which says so, never ``projected``.
PROJECTION_READ_SECONDS = 0.05


@dataclass(frozen=True, slots=True)
class Hold:
    """One held path behind a save, read from the store: the hold's kind and the choices it offers now."""

    path: str
    kind: str
    choices: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Projection:
    """Where the files of a save's paths stand against the store, read at one moment.

    ``state`` is the most pressing state among the paths: a hold, then a wait, then projected.
    ``age_seconds`` is the age of the oldest unheld intent, None when the clock reads it as future.
    ``holds`` are the holds behind a held state, at the hold's own path (a move's old path holds its intent).
    """

    state: str
    age_seconds: int | None = None
    holds: tuple[Hold, ...] = ()


def projection_of(vault_root: Path, rels: list[str]) -> Projection | None:
    """The projection state of ``rels`` in a store-mode vault; None in a file-mode vault.

    It opens its own snapshot, not the request's: the request pinned its view before its own commit.
    A path is held when the hold table holds it or its intent's old path, pending when an unheld intent
    for it waits, and projected otherwise. Each hold's choices are read in the same snapshot as the page,
    so the reply never offers a choice that the page's revision already closed. A read that fails or runs
    past ``PROJECTION_READ_SECONDS`` (or the request's own deadline, when nearer) is ``unknown``, never
    projected.
    """
    # held imports this module for its body limit and hold kinds, so the choice rule loads here at call time.
    from . import held as held_items

    budget = request_budget.current()
    seconds = PROJECTION_READ_SECONDS if budget is None else min(PROJECTION_READ_SECONDS, budget.remaining())
    deadline = time.monotonic() + seconds
    try:
        if not mode.store_mode_for_reads(vault_root):
            return None
        wanted = list(dict.fromkeys(rels))
        holding: list[str] = []
        holds: dict[str, Hold] = {}
        ages: list[int | None] = []
        with read.snapshot(vault_root, join_request=False) as view:
            view.connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
            try:
                for start in range(0, len(wanted), read.KEYS_PER_QUERY):
                    chunk = wanted[start:start + read.KEYS_PER_QUERY]
                    marks = ", ".join("?" * len(chunk))
                    holding += [path for path, in view.connection.execute(
                        f"SELECT path FROM store_held WHERE path IN ({marks})", chunk)]
                    # SQLite's own clock reads the whole-second UTC stamp, as the status age does (``mode.status``).
                    for path, from_path, age, unheld in view.connection.execute(
                        "SELECT q.path, q.from_path, CAST(strftime('%s', 'now') AS INTEGER) "
                        f"- CAST(strftime('%s', q.queued_at) AS INTEGER), {mode.UNHELD_INTENT} "
                        f"FROM store_projection_queue q WHERE q.path IN ({marks})", chunk,
                    ):
                        if unheld:
                            ages.append(age if age >= 0 else None)
                        else:
                            holding += [held for held in (path, from_path) if held is not None]
                for path in dict.fromkeys(holding):
                    row = view.connection.execute(
                        "SELECT kind, store_revision FROM store_held WHERE path = ?", (path,)).fetchone()
                    if row is not None:
                        holds[path] = Hold(path, row[0], held_items.offered(view, path, row[0], row[1]))
            finally:
                view.connection.set_progress_handler(None, 0)
    except Exception:  # noqa: BLE001 - an unreadable queue or hold table is unknown, never projected
        log.debug("the projection state of a save's paths did not read", exc_info=True)
        return Projection(UNKNOWN)
    if time.monotonic() >= deadline:
        return Projection(UNKNOWN)
    if holds:
        return Projection(HELD, holds=tuple(holds.values()))
    if ages:
        known = [age for age in ages if age is not None]
        return Projection(PENDING, age_seconds=max(known) if len(known) == len(ages) else None)
    return Projection(PROJECTED)


_Found = TypeVar("_Found")
_Done = TypeVar("_Done")


class StoreNotServed(RuntimeError):
    """No running service in this process serves the vault's store, so bookkeeping has no thread."""


class Deferred(Exception):
    """This intent cannot be judged or finished now; it stays queued and the next pass retries."""


class BoundaryBusy(Exception):
    """Another holder has the vault's mutation boundary, an interactive writer waits for it, or
    foreground requests kept the store thread for the mutation timeout, so the store thread did not
    run the bookkeeping. For background work this is ordinary contention: the caller asks again
    later or leaves its work queued, and logs no error."""


class HopUnderBoundary(RuntimeError):
    """A caller sent bookkeeping to the store thread while its own thread holds a mutation boundary.

    The store thread takes the vault boundary for the work, so it would wait for this caller, which
    waits for the store thread, until the mutation timeout. Take the boundary inside the hopped work
    instead (``media.on_store_thread`` runs a whole guarded unit there).
    """


def store_thread_runner(vault_root: Path, *, operation: str = "vault_store_bookkeeping") -> Runner:
    """The runner that sends bookkeeping to the collection store's thread, without a wake-up.

    The work runs there inside the vault mutation guard, which the store's lease check requires of
    the thread that writes (``CollectionStoreRuntime._authority``): a manifest record, an import or
    a media commit orders with every other store mutation. One call is one hold, so the caller
    bounds what one ``work`` does. ``operation`` names the hold in the boundary's holder record.
    """
    root = Path(vault_root).resolve()

    def run(work: Callable[[CollectionWriter], None]) -> None:
        if mutation_lock.current_thread_holds_boundary():
            raise HopUnderBoundary(
                f"{operation}: this thread holds a mutation boundary, which the store thread "
                "would wait for; take the boundary inside the hopped work"
            )
        # The one door to the store thread, as the collection store's own edit-back route uses it.
        server = runtime._server(root)
        if server is None:
            raise StoreNotServed("no running service serves this vault's store")

        def on_store_thread() -> None:
            writer = preview.bound_writer(root)
            if writer is None:
                raise StoreNotServed("the store thread holds no writer for this vault")
            with _holding_boundary(root, operation):
                work(writer)

        def not_taken(_completion_deadline: float) -> float | None:
            # Foreground requests go first, so under their load the store may not take this in the
            # mutation timeout. The queue drops a request it did not take: nothing of it ran.
            raise BoundaryBusy(f"{operation}: the store thread did not take it in time")

        server.call(on_store_thread, wake_maintenance=False, extend=not_taken)

    return run


#: How long one store-thread job of a batch settles units under one hold before it ends that hold,
#: so a writer that waits for the vault boundary waits for this and one unit at most. The batch's
#: other units take the next hold (``importer.Importer._in_holds``). The projector records one
#: intent per hold, so it needs no budget.
HOLD_BUDGET_SECONDS = 0.25


@contextmanager
def _holding_boundary(
    root: Path, operation: str, *, holder_kind: str = "background", request_id: str | None = None
) -> Iterator[mutation_lock.VaultMutationCoordinator]:
    """Hold the vault mutation guard on the store thread for one unit of bookkeeping, or raise
    ``BoundaryBusy`` having waited for nothing. Yields the boundary.

    Bookkeeping is background work. It never waits here, because a wait on the store thread holds
    back every store request queued behind it, and it goes after an interactive writer that waits
    (``waiter_count``). The guard re-enters the zero-wait hold, so it adds writer authority and the
    commit generation bump that every store mutation takes. A maintenance job's hold names the job
    as its holder (``holder_kind`` and ``request_id``, see ``maintenance_jobs.in_hold``).
    """
    from ..writer_lease import active_manager

    manager = active_manager()
    mutation = manager._mutation_coordinator_for(root)
    if mutation.waiter_count():
        raise BoundaryBusy(f"{operation}: a writer waits for the vault boundary")
    with mutation.try_hold(request_id=request_id, operation=operation, holder_kind=holder_kind) as held:
        if not held:
            raise BoundaryBusy(f"{operation}: another holder has the vault boundary")
        with manager.mutation_guard(
            root, request_id=request_id, operation=operation, holder_kind=holder_kind
        ) as boundary:
            yield boundary


@dataclass(frozen=True, slots=True)
class Intent:
    """One queued projection: what to do at ``path``; ``from_path`` is a move's old path."""

    path: str
    revision: int
    operation: str
    from_path: str | None
    queued_at: str
    media_allocation: bool = False


@dataclass(frozen=True, slots=True)
class Manifest:
    """What the projection manifest says the file at a path held when it was last projected."""

    sha256: str
    size: int
    mtime_ns: int
    revision: int


@dataclass(frozen=True, slots=True)
class Facts:
    """What the store records about one path, read in one snapshot and without any body."""

    path: str
    #: Moving a related page changes the rendered locator before this path's intent changes.
    snapshot_revision: int
    intent: Intent | None
    page: read.PageMeta | None
    manifest: Manifest | None
    #: The hold at this path as its row reads, or None when nothing is held. A commit that settles
    #: the path names this row in ``StoreChange.resolves_held``.
    held_row: write.HeldRow | None
    #: Hashes of the bytes that the audit trail shows Evermatter wrote or recorded here, which a kill
    #: may have put on disk before the manifest heard of them: those after the manifest's revision,
    #: or with no manifest, those of this path's current life. For a binary, whose file the store
    #: never writes, it is the last recorded hash alone.
    audited: frozenset[str]
    #: The audit trail shows Evermatter removed this path after the manifest's revision, so a missing
    #: file is the removal that a kill left unrecorded and not an outside delete.
    removed: bool = False
    #: The record of a binary at this path; None for a page, or when the store records none.
    binary: read.BinaryMeta | None = None
    #: A queued move names this path as its source. The projector still has to remove the file
    #: here, so Evermatter's link to the path lasts until that removal, as an intent's does.
    moves_away: bool = False
    #: The exact queued rendering when a crash may have lost the manifest update.
    rendered_sha256: str | None = None

    @property
    def held(self) -> bool:
        return self.held_row is not None

    @property
    def held_sha256(self) -> str | None:
        """The hash of the bytes that the hold keeps, or None when nothing is held at this path."""
        return None if self.held_row is None else self.held_row.sha256

    @property
    def held_kind(self) -> str | None:
        """``HELD_EDIT`` or ``HELD_DELETE`` for the hold at this path, or None when none is held."""
        return None if self.held_row is None else self.held_row.kind

    @property
    def stored_sha256(self) -> str | None:
        """The hash of the page or binary that the store holds at this path, or None."""
        if self.page is not None:
            return self.page.sha256
        return None if self.binary is None else self.binary.sha256

    @property
    def own_hashes(self) -> frozenset[str]:
        """The hashes of a file that Evermatter put at this path and that a person did not change.

        With no manifest row, no queued intent, no queued move away and nothing stored, Evermatter's
        life at this path has ended: a file with bytes of that life is a person's restore, so none
        are Evermatter's.
        """
        if (
            self.manifest is None
            and self.intent is None
            and not self.moves_away
            and self.stored_sha256 is None
        ):
            return frozenset()
        recorded = frozenset() if self.manifest is None else frozenset({self.manifest.sha256})
        if self.rendered_sha256 is not None:
            recorded |= {self.rendered_sha256}
        return recorded | self.audited


@dataclass(frozen=True, slots=True)
class OnDisk:
    """The file at a path, as one held read found it."""

    sha256: str
    size: int
    mtime_ns: int
    identity: held_fs.StableIdentity
    permissions: int | None
    #: The file's bytes, read only for a hold, which keeps them.
    body: bytes | None = None
    #: The held version (identity, size, mtime, change time) that this read saw; a later read that
    #: finds another version knows that the file changed in between.
    version: held_fs.FileVersion | None = None


@dataclass(slots=True)
class PassReport:
    """What one pass did. An intent that a refusal left queued is in ``deferred``, with why."""

    #: Files that were written, renamed, or found already in place.
    projected: int = 0
    removed: int = 0
    #: Paths newly held in this pass, whether for an edit or a deleted file.
    held: int = 0
    #: Delete intents that removed nothing, because no file of Evermatter's was at the path.
    dropped: int = 0
    deferred: dict[str, str] = field(default_factory=dict)
    #: The pass stopped at a vault boundary that stayed busy (``BoundaryBusy``); what it had not
    #: recorded stays queued, and the next pass retries it.
    busy: bool = False

    @property
    def settled(self) -> int:
        return self.projected + self.removed + self.held + self.dropped


class RelationFileProjection(Protocol):
    """Supply the filesystem effects for sidecars during an offline rollback."""

    def publish(
        self, filesystem: held_fs.HeldFilesystem, rel: str,
        artifact: relationship_files.PreparedFile, disk: OnDisk | None, check: Callable[[], None],
    ) -> OnDisk: ...

    def resume(
        self, filesystem: held_fs.HeldFilesystem, rel: str,
        artifact: relationship_files.PreparedFile, manifest_sha256: str, check: Callable[[], None],
    ) -> OnDisk | None: ...

    def remove(
        self, filesystem: held_fs.HeldFilesystem, rel: str, disk: OnDisk, check: Callable[[], None],
    ) -> None: ...


class Projector:
    """Projects a store-mode vault's queued intents onto its files.

    ``run_pass`` is the whole job and is what tests drive. ``start`` runs it on a thread, once
    after the startup sweep of unfinished temporaries and then each ``poll_seconds``.
    """

    def __init__(
        self, vault_root: Path, *, run: Runner | None = None, poll_seconds: float | None = None,
        relation_files: RelationFileProjection | None = None, destination: Managed | None = None,
    ) -> None:
        self._root = Path(vault_root)
        self._run_once = run or store_thread_runner(self._root, operation="vault_store_projection")
        self._relation_files = relation_files
        self._destination = destination
        self._poll_seconds = POLL_SECONDS if poll_seconds is None else poll_seconds
        #: A temporary older than this process belongs to a publication that died with its owner.
        self._born_ns = time.time_ns()
        self._stop = threading.Event()
        #: Wakes the thread from its poll wait: a stop, or a stop that drains first.
        self._wake = threading.Event()
        #: When a stop that drains first ends its drain (``stop``); None while no stop drains.
        self._drain_until: float | None = None
        self._pass_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_failure: str | None = None
        self._last_deferred: dict[str, str] = {}

    # -- thread ---------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._drain_until = None
        self._thread = threading.Thread(
            target=self._loop, name="exomem-vault-projector", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = STOP_TIMEOUT_SECONDS, *, drain: float = 0.0) -> None:
        """Ask the thread to stop after its current intent and wait for it, bounded.

        With ``drain`` seconds, the thread first works through the queue: it runs passes back to
        back while each settles something, and stops after the intent in hand once a pass
        settles nothing, fails or meets a boundary that stays busy, or ``drain`` seconds have passed. What is
        left stays queued, and the next start projects it. A clean service stop drains
        (``DRAIN_ON_STOP_SECONDS``), so the files match the store and an offline rollback can run.
        """
        thread = self._thread
        if drain > 0 and thread is not None and thread is not threading.current_thread():
            self._drain_until = time.monotonic() + drain
            self._wake.set()
            thread.join(drain)  # the drain ends by itself, after the intent in hand at the latest
        self._stop.set()
        self._wake.set()
        if thread is None or thread is threading.current_thread():
            return
        thread.join(timeout)
        if thread.is_alive():
            log.warning("the vault projector did not stop within %s seconds", timeout)

    def _stopping(self) -> bool:
        return self._stop.is_set() or (
            self._drain_until is not None and time.monotonic() >= self._drain_until
        )

    def _loop(self) -> None:
        while self._drain_until is None and not self._stopping():
            wait = reserved_paths.identity_projection_wait(self._root)
            if not wait:
                break
            self._wake.wait(min(wait, self._poll_seconds))
            self._wake.clear()
        if self._stopping():
            return
        self.sweep_at_start()
        self.settle_own_files_at_start()
        while not self._stopping():
            report = None
            try:
                report = self.run_pass()
                self._last_failure = None
            except Exception as error:  # noqa: BLE001 - a store that cannot answer now is asked again next pass
                failure = f"{type(error).__name__}: {error}"
                if failure != self._last_failure:
                    log.warning("a vault projection pass failed: %s", failure, exc_info=True)
                    self._last_failure = failure
            if report is not None:
                self._note_deferred(report)
            settled = report is not None and report.settled and not report.busy
            if self._drain_until is not None:
                if not settled:
                    return  # a stop drains only while a pass still settles something
                continue
            if settled:
                continue  # more may have queued while this pass ran
            self._wake.wait(self._poll_seconds)
            self._wake.clear()

    def _note_deferred(self, report: PassReport) -> None:
        if report.deferred != self._last_deferred:
            for path, reason in report.deferred.items():
                log.warning("the vault projector left %s queued: %s", path, reason)
            self._last_deferred = report.deferred

    # -- one pass ---------------------------------------------------------------------------------

    def run_pass(self) -> PassReport:
        """Project every intent that is queued now and not held, oldest first, and report it."""
        from ..cli_ops import OpError
        from ..writer_lease import TRANSIENT_WRITER_CODES

        report = PassReport()
        with self._pass_lock:
            twins = self._pending_projection_twins()
            if twins is None:
                return report
            acquired = held_fs.acquire(anchor(self._root))
            if not acquired.ok:
                raise Deferred(f"the held filesystem route is unavailable ({acquired.error.code})")
            with acquired.require() as filesystem:
                cursor = ("", "")
                while not self._stopping():
                    try:
                        if cursor == ("", ""):
                            # Before the first listing, so that a move whose hold goes is in it.
                            self._release_twin_holds(filesystem, twins)
                        batch = self._list(cursor)
                        if not batch:
                            break
                        for intent in batch:
                            if self._stopping():
                                break
                            self._project(filesystem, intent.path, report)
                    except BoundaryBusy:
                        # Every later record needs the same boundary, so the pass ends here.
                        report.busy = True
                        return report
                    except OpError as refusal:
                        if refusal.code not in TRANSIENT_WRITER_CODES:
                            raise
                        # This process may not change the disk or record now, a follower above
                        # all: the pass ends as at a busy boundary, quietly, and a pass after it
                        # takes the lease projects.
                        report.busy = True
                        return report
                    cursor = (batch[-1].queued_at, batch[-1].path)
        return report

    def _run(self, work: Callable[[CollectionWriter], None]) -> None:
        """Run ``work`` on the store thread; at a busy boundary, ask again in the next free moment.

        ``work`` may find a newer commit or file than its caller read, as it may after any wait for
        the store thread: a change to a file compares that file again, and a record settles no
        revision later than the one that it was made for. A busy answer from within ``work`` is
        raised, since part of it ran, and so is one after ``BUSY_WAIT_SECONDS`` or a stop.
        """
        began = False

        def once(writer: CollectionWriter) -> None:
            nonlocal began
            began = True
            work(writer)

        deadline: float | None = None
        while True:
            try:
                return self._run_once(once)
            except BoundaryBusy:
                now = time.monotonic()
                deadline = now + BUSY_WAIT_SECONDS if deadline is None else deadline
                if began or now >= deadline or self._stopping():
                    raise
            self._stop.wait(BUSY_POLL_SECONDS)

    def _with_authority(
        self, effect: Callable[[Callable[[], None]], _Done],
        *, after: Callable[[CollectionWriter, _Done], None] | None = None,
    ) -> _Done:
        """Run one change to the disk on the store thread, with the writer's authority checked
        before it starts and again right before each install, rename or unlink in it.

        This follows the contract of ``require_write_authority``: recheck before SQL or a
        publication filesystem effect. The effect runs on the store thread inside the hold that the
        check needs, so no cooperative hand-back can fall between them. The coordinator can still
        revoke the grant while bytes are staged, so ``effect`` gets the check and calls it before
        each of those steps, as the collection publisher checks before every one of its own. A
        boundary that stays busy or a refusal leaves the record queued and ends the pass, as a
        record's own refusal does.
        """
        done: list[_Done] = []

        def work(writer: CollectionWriter) -> None:
            check = writer.handle.require_write_authority
            check()
            result = effect(check)
            if after is not None:
                after(writer, result)
            done.append(result)

        self._run(work)
        return done[0]

    def _list(self, after: tuple[str, str]) -> list[Intent]:
        """The next intents after ``after`` in queue order, without bodies or held paths."""
        with read.snapshot(self._root) as view:
            rows = view.connection.execute(
                "SELECT path, revision, operation, from_path, queued_at "
                "FROM store_projection_queue q WHERE (queued_at, path) > (?, ?) "
                f"AND {mode.UNHELD_INTENT} ORDER BY queued_at, path LIMIT ?",
                (*after, LISTING_PAGE),
            ).fetchall()
        return [Intent(*row) for row in rows]

    def _facts(self, rel: str) -> Facts:
        return read_facts(self._root, rel)

    def _stored_body(self, expected: read.PageMeta) -> bytes | None:
        """The body of the page that ``expected`` describes, or None when a commit changed it."""
        with read.snapshot(self._root) as view:
            page = view.page(expected.path)
        if page is None or (page.meta.sha256, page.meta.revision) != (
            expected.sha256,
            expected.revision,
        ):
            return None
        if hashlib.sha256(page.body).hexdigest() != expected.sha256:
            # The manifest would record a hash that the file does not have, so nothing is projected.
            raise Deferred("the stored page does not match its recorded hash")
        return page.body

    # -- one intent -------------------------------------------------------------------------------

    def _project(self, filesystem: held_fs.HeldFilesystem, rel: str, report: PassReport) -> None:
        try:
            if write.is_folder_intent(rel):
                self._project_folder(filesystem, rel, report)
                return
            facts = self._facts(rel)
            if facts.intent is None or facts.held:
                return  # a commit or a hold settled the path after the listing
            self._dispatch(filesystem, facts, report)
        except Deferred as refusal:
            report.deferred[rel] = str(refusal)
        except held_fs.HeldFsError as refusal:
            report.deferred[rel] = refusal.code
        except OSError as refusal:
            report.deferred[rel] = f"{type(refusal).__name__}: the file system refused"

    def _dispatch(
        self, filesystem: held_fs.HeldFilesystem, facts: Facts, report: PassReport
    ) -> None:
        intent = facts.intent
        assert intent is not None
        # An offline relayout still binds the old policy and source paths while projecting destination writes.
        managed = None if intent.operation == "delete" else self._destination
        owner = ownership.classify(intent.path, managed)
        if intent.operation == "write":
            # A write is text the store holds, so only a page path fits.
            allowed = owner is ownership.Ownership.PAGE
        else:
            allowed = owner is not ownership.Ownership.NONE or (
                intent.operation == "delete" and ownership.relation_source(intent.path) is not None
            )
        if not allowed:
            raise Deferred("the store does not own this path")
        if intent.operation == "delete":
            self._project_delete(filesystem, facts, report)
        elif intent.operation == "move" and owner is ownership.Ownership.BINARY:
            self._project_binary_move(filesystem, facts, report)
        elif intent.operation == "move":
            self._project_move(filesystem, facts, report)
        else:
            self._project_write(filesystem, facts, report)

    def _project_write(
        self, filesystem: held_fs.HeldFilesystem, facts: Facts, report: PassReport
    ) -> None:
        intent, page = facts.intent, facts.page
        assert intent is not None
        if page is None:
            raise Deferred("a write intent names a path with no stored page")
        disk = observe(filesystem, intent.path)
        with ExitStack() as staged:
            body, artifact, obsolete = self._prepare_relationship_projection(page, intent, staged)
            projected = hashlib.sha256(body).hexdigest() if body is not None else None
            verdict = _judge_write(facts, None if disk is None else disk.sha256, projected=projected)
            self._apply_write(filesystem, facts, disk, verdict, report, body, artifact, obsolete)

    def _prepare_relationship_projection(
        self, page: read.PageMeta, intent: Intent, staged: ExitStack,
    ) -> tuple[bytes | None, relationship_files.PreparedFile | None, str | None]:
        if not ownership.is_markdown(page.path):
            return None, None, None
        related_path = relationship_files.path_for(page.path)
        with read.snapshot(self._root) as view:
            cursor = view.connection.execute(
                "SELECT revision, EXISTS (SELECT 1 FROM store_manifest WHERE path = ?) "
                "FROM store_projection_queue WHERE path = ?", (related_path, page.path),
            ).fetchone()
            if cursor is None or cursor[0] != intent.revision or view.page_meta(page.path) != page:
                raise Deferred("the page projection changed while it was prepared")
            blocks = relationship_files.projection_blocks(view.connection, {page.path: page.frontmatter_json})
            lines = tuple(blocks.get(page.path, ()))
            artifact = staged.enter_context(relationship_files.prepare_file(
                view.connection, page.path, intent.revision,
                canonical_sha256=page.sha256 if lines else None,
            ))
            if not lines:
                obsolete = related_path if artifact is None and cursor[1] else None
                return None, artifact, obsolete
            stored = view.page(page.path)
            return _render_block(stored.body if stored else None, page, lines), artifact, None

    def _apply_write(
        self,
        filesystem: held_fs.HeldFilesystem,
        facts: Facts,
        disk: OnDisk | None,
        verdict: Judgement,
        report: PassReport,
        body: bytes | None = None,
        artifact: relationship_files.PreparedFile | None = None,
        obsolete: str | None = None,
    ) -> None:
        page, manifest, intent = facts.page, facts.manifest, facts.intent
        assert page is not None
        assert intent is not None
        if verdict is Judgement.HOLD_DELETE:
            assert manifest is not None
            self._hold(
                report,
                facts.path,
                HELD_DELETE,
                base_revision=manifest.revision,
                store_revision=page.revision,
                sha256=manifest.sha256,
                body=None,
            )
        elif verdict is Judgement.HOLD_EDIT:
            self._hold_edit(filesystem, report, facts, store_revision=page.revision)
        else:
            # The audit covers the stored body alone. Record the exact rendered file before a busy
            # relationship pass or a later save can separate publication from its evidence.
            def remember_block(writer: CollectionWriter, installed: OnDisk) -> None:
                if installed.sha256 != page.sha256:
                    with writer.handle.transaction(collection_free=True) as tx:
                        write.record_manifest(
                            tx, page.path, installed.sha256, installed.size, installed.mtime_ns,
                            page.revision, canonical_sha256=page.sha256,
                        )

            if verdict is Judgement.IN_PLACE:
                assert disk is not None
                # A retry cannot tell which folders the interrupted install made.
                _flush_through_root(filesystem, _split(facts.path)[0])
                installed = disk
                if disk.sha256 != page.sha256 and (
                    manifest is None or manifest.sha256 != disk.sha256 or manifest.revision != page.revision
                ):
                    self._run(lambda writer: remember_block(writer, installed))
            else:
                body = body if body is not None else self._stored_body(page)
                if body is None:
                    return  # a commit changed the page meanwhile; its intent comes up next pass
                installed = self._with_authority(
                    lambda check: self._placed(facts.path, _publish(
                        filesystem, facts.path, body, disk, check,
                        allocation_root=self._root if facts.intent and facts.intent.media_allocation else None,
                    )),
                    after=remember_block,
                )
            related = self._project_relation_file(filesystem, intent, artifact, report)
            self._record_projected(page, installed, intent.revision, related, obsolete)
            report.projected += 1

    def _project_relation_file(
        self, filesystem: held_fs.HeldFilesystem, intent: Intent,
        artifact: relationship_files.PreparedFile | None, report: PassReport,
    ) -> tuple[str, OnDisk] | None:
        if artifact is None:
            return None
        rel = relationship_files.path_for(intent.path)
        facts = self._facts(rel)
        relation_files = self._relation_files
        disk = observe(filesystem, rel)
        manifest = facts.manifest
        foreign = disk is not None and disk.sha256 != artifact.sha256 and (
            manifest is None or disk.sha256 != manifest.sha256
        )
        if (foreign or facts.held_kind == HELD_EDIT) and self._is_rendering(filesystem, rel, intent.path, disk):
            foreign = False
            if facts.held_kind == HELD_EDIT and disk is not None and facts.held_sha256 == disk.sha256:
                self._run(lambda writer: release_hold(writer, facts.held_row))
                facts = replace(facts, held_row=None)
        if facts.held:
            return None
        if disk is not None and disk.sha256 == artifact.sha256:
            if relation_files is None:
                def adopt(check, remember):
                    folder, leaf = _split(rel)
                    with _parent(filesystem, folder).require() as parent:
                        with filesystem.file(parent, leaf, access="identity").require() as file:
                            if file.identity != disk.identity:
                                raise Deferred("the relation file changed before its identity was recorded")
                            check()
                            remember(file.identity)
                    _flush_through_root(filesystem, folder)
                    return disk

                self._change_relation_identity(filesystem, rel, None, adopt, changing=False)
            else:
                _flush_through_root(filesystem, _split(rel)[0])
            return rel, disk
        if manifest is not None and disk is None:
            if relation_files is not None:
                restored = self._with_authority(
                    lambda check: relation_files.resume(filesystem, rel, artifact, manifest.sha256, check),
                )
                if restored is not None:
                    return rel, restored
            self._hold(
                report, rel, HELD_DELETE, base_revision=manifest.revision,
                store_revision=intent.revision, sha256=manifest.sha256, body=None,
            )
            return None
        if foreign:
            self._hold_edit(filesystem, report, facts, store_revision=intent.revision)
            return None
        if relation_files is not None:
            installed = self._with_authority(
                lambda check: relation_files.publish(filesystem, rel, artifact, disk, check),
            )
        else:
            installed = self._change_relation_identity(
                filesystem, rel, disk,
                lambda check, remember: _publish(
                    filesystem, rel, artifact.data, disk, check,
                    sha256=artifact.sha256, after_install=remember,
                ),
                # In the job that installs the file: the watcher or a later save can come before the page's
                # own record, and would then take this file for a person's.
                after=lambda writer, installed: _record_relation_file(writer, rel, installed, intent.revision),
            )
            assert installed is not None
        return rel, installed

    def _change_relation_identity(
        self, filesystem: held_fs.HeldFilesystem, rel: str, previous: OnDisk | None,
        effect: Callable[[Callable[[], None], Callable[[held_fs.StableIdentity], None]], OnDisk | None],
        *, changing: bool = True, after: Callable[[CollectionWriter, OnDisk | None], None] | None = None,
    ) -> OnDisk | None:
        """Publish the reserved identity that results from the writer's held file operation."""
        descriptor = reserved_paths.RELATIONS_FILE_DESCRIPTOR_ID

        def remember(identity: held_fs.StableIdentity | None) -> None:
            reserved_paths._publish_owner_identity_delta(
                self._root, descriptor,
                put={} if identity is None else {rel: identity},
                remove={} if previous is None else {rel: previous.identity},
            )

        def unchanged() -> bool:
            folder, leaf = _split(rel)
            with _parent(filesystem, folder).require() as parent:
                return reserved_paths._name_holds(
                    filesystem, parent, leaf, None if previous is None else previous.identity,
                )

        def guarded(check: Callable[[], None]) -> OnDisk | None:
            with (
                reserved_paths._subsystem_authority_scope("vault_store.relationships"),
                reserved_paths._owner_name_change(
                    self._root, descriptor, unchanged, identity_may_change=changing, deadline=time.monotonic(),
                ),
            ):
                installed = effect(check, remember)
                if installed is None:
                    remember(None)
                return installed

        return self._with_authority(guarded, after=after)

    def _is_rendering(
        self, filesystem: held_fs.HeldFilesystem, rel: str, page: str, disk: OnDisk | None,
    ) -> bool:
        """Whether the relations file is Evermatter's own although no record names its bytes."""
        kept = None if disk is None else observe(filesystem, rel, keep_body=True)
        if kept is None or kept.body is None or disk is None or kept.sha256 != disk.sha256:
            return False
        with read.snapshot(self._root) as view:
            return relationship_files.rendered_revision(view.connection, page, kept.body) is not None

    def _project_delete(
        self, filesystem: held_fs.HeldFilesystem, facts: Facts, report: PassReport
    ) -> None:
        intent = facts.intent
        assert intent is not None
        if (
            facts.manifest is not None
            and facts.manifest.revision > intent.revision
            and ownership.relation_source(intent.path) is not None
        ):
            # A replacement page has projected a new relations file at this path.
            self._run(lambda writer: _drop_intent(writer, intent.path, intent.revision))
            report.dropped += 1
            return
        disk = observe(filesystem, intent.path)
        removed = report.removed
        if self._remove(filesystem, facts, disk, report, store_revision=None):
            self._record_removed(intent.path, intent.revision)
            if report.removed == removed:
                report.dropped += 1  # no file of Evermatter's was there

    def _remove(
        self,
        filesystem: held_fs.HeldFilesystem,
        facts: Facts,
        disk: OnDisk | None,
        report: PassReport,
        *,
        store_revision: int | None,
    ) -> bool:
        """Take away the file at ``facts.path`` if it is Evermatter's own, and hold it if a person's.

        A path with no manifest row was never projected, so a file there that Evermatter did not write
        is not this removal's to touch: it stays as it is, unheld and unlinked. Returns False only
        when the file was held, and True otherwise, meaning that the removal is settled.
        """
        verdict = _judge_removal(facts, None if disk is None else disk.sha256)
        if verdict is Removal.GONE:
            # A retry after a refused flush finds the file gone; its removal is made durable first.
            _flush_folder(filesystem, _split(facts.path)[0])
            return True
        if verdict is Removal.UNLINK:
            assert disk is not None
            relation_files = self._relation_files
            if ownership.relation_source(facts.path) is not None:
                if relation_files is not None:
                    self._with_authority(lambda check: relation_files.remove(filesystem, facts.path, disk, check))
                else:
                    self._change_relation_identity(filesystem, facts.path, disk, lambda check, _remember: _unlink(
                        filesystem, facts.path, disk, check,
                    ))
            else:
                self._with_authority(lambda check: _unlink(filesystem, facts.path, disk, check))
            report.removed += 1
            return True
        if verdict is Removal.LEAVE:
            return True
        self._hold_edit(filesystem, report, facts, store_revision=store_revision)
        return False

    def _placed(self, rel: str, installed: OnDisk) -> OnDisk:
        """Name a page's file as it appears, while the pass still holds the boundary, to the creates that look for it."""
        artifact_census.note_placed(self._root, [rel])
        return installed

    def _project_move(
        self, filesystem: held_fs.HeldFilesystem, facts: Facts, report: PassReport
    ) -> None:
        """Rename the old file when it is the page's projection and the new path is free.

        Any other state is the move's two halves, which are the removal of the old path and the
        write of the new one from the store, and each half then keeps its own rule about a
        person's file.

        The page's parts move before the record that completes the intent or turns it into a write,
        so the intent keeps the move's source until they have. A pass that ends at a busy boundary
        before them, or a kill, leaves the move queued; the next pass finds the page already at its
        new path, takes the move's two halves and moves the parts.
        """
        intent, page = facts.intent, facts.page
        assert intent is not None and intent.from_path is not None
        if page is None:
            raise Deferred("a move intent names a path with no stored page")
        old = self._facts(intent.from_path)
        if old.held:
            return
        # An outside rename moves the manifest with the page and queues the relationship artifacts.
        already_moved = facts.manifest is not None and facts.manifest.revision == intent.revision
        old_disk = None if already_moved else observe(filesystem, old.path)
        new_disk = observe(filesystem, intent.path)
        # A filesystem that folds case answers for the new spelling with the old file: one file, two
        # names, which the rename below settles in place.
        in_place = (
            old_disk is not None and new_disk is not None and new_disk.identity == old_disk.identity
            and vault.vault_casefolds(self._root)
        )
        if in_place:
            new_disk = None
        old_relation = relationship_files.path_for(old.path)
        if ownership.relation_source(old_relation) is not None:
            related = self._facts(old_relation)
            if related.manifest is not None and not related.held:
                related_disk = observe(filesystem, old_relation)
                if self._remove(filesystem, related, related_disk, report, store_revision=None):
                    self._record_removed(old_relation, intent.revision)
        with read.snapshot(self._root) as view:
            related_page = view.connection.execute(
                f"SELECT 1 FROM {relationships.unit_source(view.connection)} WHERE parent_path=?1"
                f" UNION ALL SELECT 1 FROM {relationships.edge_source(view.connection)} "
                "WHERE target_page_path=?1 AND retired_revision IS NULL LIMIT 1", (page.path,),
            ).fetchone()
        if (
            related_page is None
            and old_disk is not None
            and old.manifest is not None
            and old.manifest.sha256 == page.sha256 == old_disk.sha256
            and new_disk is None
        ):
            renamed = self._with_authority(
                lambda check: self._placed(
                    intent.path, _rename(filesystem, old.path, intent.path, old_disk, check, in_place=in_place))
            )
            self._with_authority(
                lambda check: _move_parts(filesystem, old.path, intent.path, check)
            )
            self._record_moved(intent, page, old.path, renamed)
            report.projected += 1
            return
        verdict = _judge_write(facts, None if new_disk is None else new_disk.sha256)
        if verdict in (Judgement.HOLD_DELETE, Judgement.HOLD_EDIT):
            # A person's file at the new path is held before the old file goes: the old one stays.
            self._apply_write(filesystem, facts, new_disk, verdict, report)
            return
        if not already_moved:
            if not self._remove(filesystem, old, old_disk, report, store_revision=None):
                return
            self._with_authority(lambda check: _move_parts(filesystem, old.path, intent.path, check))
        self._record_move_split(intent, old.path)
        self._project(filesystem, intent.path, report)

    def _project_folder(
        self, filesystem: held_fs.HeldFilesystem, rel: str, report: PassReport
    ) -> None:
        """Remove a folder that a folder trash or recovery moved away, as file mode's rename of the
        folder leaves none at its old path.

        The folder waits, quietly, while any queued intent below it is still to move or remove a
        file: its own subfolders' intents included, so the deepest folder goes first. Then the
        folder goes when it is empty. The removal only tidies, so any other state drops the
        intent and leaves the folder as it is: one that holds something no queued intent will
        move, as anything a person put there stays, and one that is a link, unreadable or refuses
        its removal, which no later pass could settle.
        """
        folder = rel[:-1]
        below, end = f"{folder}/", f"{folder}0"  # "0" sorts right after "/": the folder's range
        with read.snapshot(self._root) as view:
            queued = view.connection.execute(
                "SELECT revision FROM store_projection_queue WHERE path = ?", (rel,)
            ).fetchone()
            waiting = view.connection.execute(
                "SELECT 1 FROM store_projection_queue WHERE (path > ? AND path < ?) "
                "OR (from_path >= ? AND from_path < ?) LIMIT 1",
                (below, end, below, end),
            ).fetchone()
        if queued is None or waiting is not None:
            return

        def remove_folder(check: Callable[[], None]) -> bool:
            opened = _parent(filesystem, folder, access="mutate")
            if not opened.ok:
                return False
            with opened.require() as directory:
                check()
                return filesystem.unlink_directory(directory).ok

        removed = self._with_authority(remove_folder)
        if removed:
            _flush_folder(filesystem, _split(folder)[0])
        self._run(lambda writer: _drop_intent(writer, rel, queued[0]))
        if removed:
            report.removed += 1
        else:
            report.dropped += 1

    def _project_binary_move(
        self, filesystem: held_fs.HeldFilesystem, facts: Facts, report: PassReport
    ) -> None:
        """Finish a binary's move: rename its file when the old path still holds the recorded bytes
        and the new path is free, or find that the writer already did.

        The store holds no bytes of a binary, so the projector never unlinks or replaces one. In
        any other state a person has changed, removed or put a file at one of the paths: the intent
        is dropped, and the importer judges both paths as the outside changes that they are.
        """
        intent, binary = facts.intent, facts.binary
        assert intent is not None and intent.from_path is not None
        old_disk = observe(filesystem, intent.from_path)
        new_disk = observe(filesystem, intent.path)
        if (
            binary is not None
            and old_disk is not None
            and old_disk.sha256 == binary.sha256
            and new_disk is None
        ):
            source, seen = intent.from_path, old_disk  # names that the rename's closure keeps
            try:
                self._with_authority(
                    lambda check: _rename(filesystem, source, intent.path, seen, check)
                )
            except (Deferred, held_fs.HeldFsError, OSError):
                # The writer renames the same file right after its commit and may have won.
                old_disk = observe(filesystem, intent.from_path)
                new_disk = observe(filesystem, intent.path)
                if old_disk is not None:
                    raise
            else:
                old_disk, new_disk = None, observe(filesystem, intent.path)
        moved = (
            binary is not None
            and new_disk is not None
            and new_disk.sha256 == binary.sha256
            and old_disk is None
        )
        self._run(lambda writer: _settle_binary_move(writer, intent))
        if moved:
            report.projected += 1
        else:
            report.dropped += 1

    # -- holds ------------------------------------------------------------------------------------

    def _pending_projection_twins(self) -> dict[str, str] | None:
        """Find possible case-twin holds, or return None when there is no queued projection."""
        with read.snapshot(self._root) as view:
            if view.connection.execute("SELECT 1 FROM store_projection_queue LIMIT 1").fetchone() is None:
                return None  # An idle pass needs no filesystem handle or second snapshot.
            # Driven from the holds, which are a person's open decisions: the queue has no index on
            # `from_path`, so it is read only for a held edit whose page has gone, and the page bounds the work.
            sources = [path for (path,) in view.connection.execute(
                "SELECT h.path FROM store_held h WHERE h.kind = ? "
                "AND NOT EXISTS (SELECT 1 FROM store_pages p WHERE p.path = h.path) "
                "AND EXISTS (SELECT 1 FROM store_projection_queue q WHERE q.from_path = h.path) "
                "ORDER BY h.path LIMIT ?",
                (HELD_EDIT, LISTING_PAGE),
            )]
            return view.file_twins(sources)

    def _release_twin_holds(self, filesystem: held_fs.HeldFilesystem, twins: dict[str, str]) -> None:
        """Drop each held edit at a queued move's source whose file is a stored case twin's projection.

        Where a volume folds case, two stored spellings open one file, and the projector held the second
        spelling for the first one's bytes (D4). Once a governed move takes the held page away, the file
        holds the twin's projected bytes and none of a person's, so the hold keeps nothing. It goes, and
        the move, which ``mode.UNHELD_INTENT`` kept from the listing, is projected in this pass: its
        removal half leaves the file, which has no manifest row at the old path. The shared file is the
        test, not the volume's case rule, so a person's hard link counts the same. Any other hold stays.
        """
        for source, twin in twins.items():
            try:
                old, other = self._facts(source), self._facts(twin)
                disk, shared = observe(filesystem, source), observe(filesystem, twin)
            except (Deferred, held_fs.HeldFsError, OSError):
                continue  # the hold stays, and the next pass looks again
            hold = old.held_row
            if (
                hold is None or hold.kind != HELD_EDIT or old.page is not None
                or disk is None or shared is None or other.held or other.manifest is None
                or shared.identity != disk.identity or other.manifest.sha256 != disk.sha256
            ):
                continue

            def work(writer: CollectionWriter, hold: write.HeldRow = hold) -> None:
                # A hold is the vault store's own row: no collection's release reads it.
                with writer.handle.transaction(collection_free=True) as tx:
                    tx.execute(
                        "DELETE FROM store_held WHERE path = ? AND kind = ? AND detected_at = ? AND sha256 IS ?",
                        (hold.rel, hold.kind, hold.detected_at, hold.sha256),
                    )

            self._run(work)
            log.info("the vault projector released %s: its file is the projection of its case twin %s", source, twin)

    def settle_own_files_at_start(self) -> None:
        """``settle_own_files`` before the service's first pass. A failure leaves every hold for the next start."""
        try:
            self.settle_own_files()
        # A hold that stays costs a question; a stopped projector costs every file.
        except Exception:  # noqa: BLE001
            log.warning("the vault projector could not settle its own held files", exc_info=True)

    def settle_own_files(self) -> None:
        """Drop each held edit whose file holds only what the store has, and let a pass judge the relations files.

        A page's file is Evermatter's own when it is the stored page with an unchanged relations block, whose marker
        carries the hash of its lines. The hold must be of these very bytes, so it keeps no other version. A held
        relations file only gets its page queued: the pass releases a rendering of the store (``_project_relation_file``)
        and leaves any other held. Every other hold stays for a person, a missing file's too. The importer's sweep
        judges by recorded hashes alone (``importer.judge``), so it cannot tell a block that is out of date.
        """
        with read.snapshot(self._root) as view:
            held = [write.HeldRow(*row) for row in view.connection.execute(
                "SELECT path, kind, detected_at, sha256 FROM store_held ORDER BY path"
            )]
            sources = {hold.rel: relationship_files.source_path(hold.rel) or hold.rel for hold in held}
            pages = {page: view.page_meta(page) for page in dict.fromkeys(sources.values()) if ownership.is_markdown(page)}
        waiting = {hold.rel for hold in held}
        with held_fs.acquire(anchor(self._root)).require() as filesystem:
            for hold in held:
                page = pages.get(sources[hold.rel])
                if hold.kind != HELD_EDIT or page is None or (page.path != hold.rel and page.path in waiting):
                    continue  # no pass writes a page that is held itself
                own = None
                if page.path == hold.rel:
                    try:
                        own = self._own_file(filesystem, hold, page)
                    except (Deferred, held_fs.HeldFsError, OSError):
                        continue  # the hold stays, and the next start looks again
                    if own is None:
                        continue
                self._run(partial(_settle_own_file, hold=hold, page=page, own=own))

    def _own_file(
        self, filesystem: held_fs.HeldFilesystem, hold: write.HeldRow, page: read.PageMeta,
    ) -> OnDisk | None:
        """The held page's file, if its bytes are the held ones and are the stored page and its unchanged block."""
        from ..cli_ops import OpError

        disk = observe(filesystem, hold.rel, keep_body=True)
        if disk is None or disk.body is None or disk.sha256 != hold.sha256:
            return None
        try:
            authored = relationship_files.strip_block(disk.body)
        except OpError:
            return None  # A person edited the block.
        return disk if hashlib.sha256(authored).hexdigest() == page.sha256 else None

    def answer_holds(self) -> None:
        """Drop each hold that its file has answered, and queue each page whose file or relations file is gone.

        ``mode.UNHELD_INTENT`` keeps a held intent from every pass until a person resolves the hold through the
        service. An owner that keeps the service out calls this before it drains, because nobody can resolve one there.
        A file answers its hold when it is gone or when a pass would no longer hold it. The pass writes a missing file
        again from the store, so a person answers by moving a changed file away. Any other hold stays.
        """
        with read.snapshot(self._root) as view:
            conn = view.connection
            held = [write.HeldRow(*row) for row in conn.execute(
                "SELECT path, kind, detected_at, sha256 FROM store_held ORDER BY path"
            )]
            stored = {path for (path,) in conn.execute("SELECT path FROM store_pages")}
            projected = {path for (path,) in conn.execute("SELECT path FROM store_manifest")}
            queued = {path for (path,) in conn.execute("SELECT path FROM store_projection_queue")}

        def page_of(rel: str) -> str | None:
            """The stored page that a pass writes the file at ``rel`` with."""
            page = rel if rel in stored else relationship_files.source_path(rel)
            return page if page in stored else None

        answered: list[write.HeldRow] = []
        with held_fs.acquire(anchor(self._root)).require() as filesystem:
            for hold in held:
                try:
                    if self._is_answered(filesystem, hold.rel, page_of(hold.rel)):
                        answered.append(hold)
                except (Deferred, held_fs.HeldFsError, OSError):
                    continue  # the hold stays, and the caller names it
        gone = {
            rel: page for rel in sorted(stored | projected)
            if (page := page_of(rel)) is not None and page not in queued and not os.path.lexists(self._root / rel)
        }
        gone.update((hold.rel, page_of(hold.rel)) for hold in answered)
        if not gone:
            return

        def work(writer: CollectionWriter) -> None:
            # Holds, the manifest and the projection queue are the vault store's own tables.
            with writer.handle.transaction(collection_free=True) as tx:
                tx.executemany(
                    "DELETE FROM store_held WHERE path = ? AND kind = ? AND detected_at = ? AND sha256 IS ?",
                    [(hold.rel, hold.kind, hold.detected_at, hold.sha256) for hold in answered],
                )
                # With its manifest row, a pass would take a missing file for a person's delete.
                tx.executemany(
                    "DELETE FROM store_manifest WHERE path = ?",
                    [(rel,) for rel in gone if not os.path.lexists(self._root / rel)],
                )
                tx.executemany(
                    "INSERT OR IGNORE INTO store_projection_queue(path, revision, operation, queued_at) "
                    "SELECT ?, revision, 'write', ? FROM store_mode WHERE id = 1",
                    [(page, write.timestamp()) for page in dict.fromkeys(gone.values()) if page is not None],
                )

        self._run(work)

    def _is_answered(self, filesystem: held_fs.HeldFilesystem, rel: str, page: str | None) -> bool:
        disk = observe(filesystem, rel)
        if disk is None:
            return True
        if relationship_files.source_path(rel) is None:
            here: dict[str, str | None] = {rel: disk.sha256}
            with read.snapshot(self._root) as view:
                return not preview_holds(view, here if page else {}, {} if page else here)
        if page is not None:
            return True  # The pass that writes the page judges its relations file again.
        # The relations file of a page that has moved away: no queued intent names it.
        return self._remove(filesystem, self._facts(rel), disk, PassReport(), store_revision=None)

    def _hold_edit(
        self,
        filesystem: held_fs.HeldFilesystem,
        report: PassReport,
        facts: Facts,
        *,
        store_revision: int | None,
    ) -> None:
        """Keep a person's file and its bytes: it is neither the projection nor Evermatter's own.

        A file above ``HELD_BODY_LIMIT`` is held by its hash alone; its bytes stay in the file.
        """
        kept = observe(filesystem, facts.path, keep_body=True)
        if kept is None:
            raise Deferred("the file vanished while it was being held")
        self._hold(
            report,
            facts.path,
            HELD_EDIT,
            base_revision=None if facts.manifest is None else facts.manifest.revision,
            store_revision=store_revision,
            sha256=kept.sha256,
            body=kept.body,
        )

    def _hold(
        self,
        report: PassReport,
        rel: str,
        kind: str,
        *,
        base_revision: int | None,
        store_revision: int | None,
        sha256: str,
        body: bytes | None,
    ) -> None:
        def work(writer: CollectionWriter) -> None:
            # A hold is the vault store's own row: no collection's release reads it.
            with writer.handle.transaction(collection_free=True) as tx:
                record_held(tx, rel, kind, base_revision, store_revision, sha256, body)

        self._run(work)
        report.held += 1
        log.warning(
            "the vault projector held %s: the file on disk is not Evermatter's projection (%s)",
            rel,
            kind,
        )

    # -- bookkeeping, each one short transaction on the store thread -----------------------------

    def _record_projected(
        self, page: read.PageMeta, disk: OnDisk, revision: int,
        related: tuple[str, OnDisk] | None, obsolete: str | None,
    ) -> None:
        """The file holds ``page``'s bytes: record it, and drop the intent unless a newer waits."""

        def work(writer: CollectionWriter) -> None:
            # The projection manifest and queue are the vault store's own tables.
            with writer.handle.transaction(collection_free=True) as tx:
                if disk.sha256 == page.sha256:
                    record_file(tx, page.path, page.sha256, disk.size, disk.mtime_ns, page.revision)
                if related is not None:
                    rel, projected = related
                    write.record_manifest(tx, rel, projected.sha256, projected.size, projected.mtime_ns, revision)
                elif obsolete is not None:
                    tx.execute(
                        "INSERT OR IGNORE INTO store_projection_queue(path, revision, operation, queued_at) "
                        "SELECT path, ?, 'delete', ? FROM store_manifest WHERE path = ? AND revision <= ?",
                        (revision, write.timestamp(), obsolete, revision),
                    )
                tx.execute(
                    "DELETE FROM store_projection_queue WHERE path = ? AND revision <= ?",
                    (page.path, revision),
                )

        self._run(work)

    def _record_removed(self, rel: str, revision: int) -> None:
        def work(writer: CollectionWriter) -> None:
            # The manifest and the projection queue are the vault store's own tables, as in `_record_projected`.
            with writer.handle.transaction(collection_free=True) as tx:
                tx.execute("DELETE FROM store_manifest WHERE path = ?", (rel,))
                tx.execute(
                    "DELETE FROM store_projection_queue WHERE path = ? AND revision <= ?",
                    (rel, revision),
                )

        self._run(work)

    def _record_moved(
        self, intent: Intent, page: read.PageMeta, old_path: str, renamed: OnDisk
    ) -> None:
        """The old file now sits at the new path and holds the page's bytes."""

        def work(writer: CollectionWriter) -> None:
            # The manifest and the projection queue are the vault store's own tables, as in `_record_projected`.
            with writer.handle.transaction(collection_free=True) as tx:
                tx.execute("DELETE FROM store_manifest WHERE path = ?", (old_path,))
                record_file(
                    tx, page.path, page.sha256, renamed.size, renamed.mtime_ns, page.revision
                )
                tx.execute(
                    "DELETE FROM store_projection_queue WHERE path = ? AND revision <= ?",
                    (page.path, page.revision),
                )

        self._run(work)

    def _record_move_split(self, intent: Intent, old_path: str) -> None:
        """The old path has no file left: the rest of the move is a write of the new path."""

        def work(writer: CollectionWriter) -> None:
            # The manifest and the projection queue are the vault store's own tables, as in `_record_projected`.
            with writer.handle.transaction(collection_free=True) as tx:
                tx.execute("DELETE FROM store_manifest WHERE path = ?", (old_path,))
                _turn_into_write(tx, intent)

        self._run(work)

    # -- startup sweep ----------------------------------------------------------------------------

    def sweep_temporaries(self) -> int:
        """Remove the temporaries that a killed publication left, and return how many.

        A kill inside a publication leaves its temporary beside the target, and the target's intent
        is still queued, so the folders of the queued paths are the only places to look. A temporary
        is removed only when it is older than this process, because the name format is shared with
        every held publication and a live one is never this process's leftover.
        """
        with read.snapshot(self._root) as view:
            folders = {
                path.rpartition("/")[0]
                for row in view.connection.execute(
                    "SELECT path, from_path FROM store_projection_queue"
                )
                for path in row
                if path
            }
        removed = 0
        acquired = held_fs.acquire(anchor(self._root))
        if not acquired.ok:
            raise Deferred(f"the held filesystem route is unavailable ({acquired.error.code})")
        with acquired.require() as filesystem:
            for folder in sorted(folders):
                try:
                    removed += self._sweep_folder(filesystem, folder)
                except held_fs.HeldFsError:
                    # A folder that the held route refuses, such as a link, keeps what it holds;
                    # the pass judges the intents below it.
                    continue
        return removed

    def sweep_at_start(self) -> None:
        """The sweep that comes before the first pass. A failure leaves its temporaries for the
        next start and does not stop the passes, here or in an offline drain."""
        try:
            self.sweep_temporaries()
        # A failed sweep must not stop projection; the next start sweeps again.
        except Exception:  # noqa: BLE001
            log.warning("the vault projector's startup sweep failed", exc_info=True)

    def _sweep_folder(self, filesystem: held_fs.HeldFilesystem, folder: str) -> int:
        opened = _parent(filesystem, folder, access="mutate")
        if _missing(opened):
            return 0
        removed = 0
        with opened.require() as parent:
            leftovers = [
                name for name in filesystem.iter_names(parent) if held_fs.is_publish_temporary(name)
            ]
            for name in leftovers:
                held = filesystem.file(parent, name, access="mutate")
                if not held.ok:
                    continue
                with held.require() as leftover:
                    if leftover.version().mtime_ns >= self._born_ns:
                        continue
                    _retrying(partial(filesystem.unlink, leftover))
                    removed += 1
        return removed


def drain(
    vault_root: Path, writer: CollectionWriter, *, relation_files: RelationFileProjection | None = None,
    destination: Managed | None = None,
) -> dict[str, str]:
    """Project every queued intent under the caller's writer, as the service's projector does.

    It first removes the temporaries that a killed publication left, so a second run continues where a
    kill stopped the first. It ends when a pass settles nothing, and returns each intent left unsettled
    with the projector's reason. A rollback and every export drain through here before they read the files.
    """
    loop = Projector(vault_root, run=lambda work: work(writer), relation_files=relation_files, destination=destination)
    loop.sweep_at_start()
    try:
        while (report := loop.run_pass()).settled:
            pass
    except Deferred as refusal:
        return {"*": str(refusal)}
    return report.deferred


def answer_holds(vault_root: Path, writer: CollectionWriter) -> None:
    """``Projector.answer_holds`` under the caller's writer, for an owner that keeps the service out."""
    Projector(vault_root, run=lambda work: work(writer)).answer_holds()


class Judgement(enum.Enum):
    """What a write intent does with the file at its path: the closed set it acts on."""

    IN_PLACE = enum.auto()
    PUBLISH = enum.auto()
    HOLD_EDIT = enum.auto()
    HOLD_DELETE = enum.auto()


def _judge_write(facts: Facts, sha256: str | None, *, projected: str | None = None) -> Judgement:
    """Whether the file with ``sha256`` at a path (None: no file) may be left, replaced or
    written, or is a person's, held."""
    page, manifest = facts.page, facts.manifest
    assert page is not None
    if sha256 is None:
        # A projected file that is gone is an outside delete, unless Evermatter removed it and a kill
        # came before the manifest heard of it. A person's delete while a store delete or move-away
        # is queued, followed by a store put, is therefore not held; no bytes are lost, because the
        # store holds the page and the removal was already queued.
        if manifest is not None and not facts.removed:
            return Judgement.HOLD_DELETE
        return Judgement.PUBLISH
    if sha256 == (projected or page.sha256):
        return Judgement.IN_PLACE
    if sha256 != page.sha256 and sha256 not in facts.own_hashes:
        return Judgement.HOLD_EDIT
    return Judgement.PUBLISH


class Removal(enum.Enum):
    """What a removal, or a move's old path, does with the file there: the closed set it acts on."""

    GONE = enum.auto()
    UNLINK = enum.auto()
    #: A file that Evermatter never projected here is not the removal's to touch: unheld and unlinked.
    LEAVE = enum.auto()
    HOLD = enum.auto()


def _judge_removal(facts: Facts, sha256: str | None) -> Removal:
    """Whether the file with ``sha256`` at a path (None: no file) that a removal takes away goes,
    stays, or is a person's, held. Only a file of Evermatter's goes."""
    if sha256 is None:
        return Removal.GONE
    if sha256 in facts.own_hashes:
        return Removal.UNLINK
    if facts.manifest is None:
        return Removal.LEAVE
    return Removal.HOLD


def preview_holds(
    view: read.StoreSnapshot, written: dict[str, str | None], removed: dict[str, str | None]
) -> set[str]:
    """The paths whose file a pass would hold as a person's: a preview that writes nothing.

    ``written`` maps each path that a queued intent writes, or a move's new path, and ``removed``
    each path that one removes, or a move's old path, to its file's hash (None: no file). The facts
    are read in batches, and each path is judged as ``_project_write`` and ``_remove`` judge it.
    """
    # Every path here has a queued intent, or is a queued move's old path, which is all that
    # ``moves_away`` stands for in a judgement; no listing of the queue's move sources is needed.
    facts = _facts_for(view, [*written, *removed], moving=set(removed))
    observed = {**removed, **written}
    _recognise_renderings(view, facts, observed)
    held = set()
    for rel, sha256 in observed.items():
        if facts[rel].page is not None:  # a page stored again here is written, as a pass writes it
            if _judge_write(facts[rel], sha256) in (Judgement.HOLD_EDIT, Judgement.HOLD_DELETE):
                held.add(rel)
        elif rel in removed and _judge_removal(facts[rel], sha256) is Removal.HOLD:
            held.add(rel)
    return held


# -- store reads ----------------------------------------------------------------------------------


def _render_block(body: bytes | None, page: read.PageMeta, lines: tuple[str, ...]) -> bytes:
    if body is None or hashlib.sha256(body).hexdigest() != page.sha256:
        raise Deferred("the stored page does not match its recorded hash")
    return relationship_files.splice_block(body, lines)


def _recognise_renderings(
    view: read.StoreSnapshot, facts: dict[str, Facts], observed: dict[str, str | None],
) -> None:
    """A watcher or rollback preview can beat the projector to a file flushed just before a crash."""
    from ..cli_ops import OpError

    candidates = {}
    for rel, digest in observed.items():
        known = facts[rel]
        page = known.page
        if (
            digest is not None and page is not None and not known.held and known.intent is not None
            and known.intent.operation == "write" and digest != page.sha256 and digest not in known.own_hashes
            and ownership.is_markdown(rel)
        ):
            candidates[rel] = page.frontmatter_json
    if not candidates:
        return
    blocks = relationship_files.projection_blocks(view.connection, candidates)
    for rel, body in view.iter_bodies(blocks):
        page = facts[rel].page
        assert page is not None
        try:
            rendered = _render_block(body, page, tuple(blocks[rel]))
        except (OpError, Deferred):
            continue  # No proof. Keep an unrecognised file for review.
        if hashlib.sha256(rendered).hexdigest() == observed[rel]:
            facts[rel] = replace(facts[rel], rendered_sha256=observed[rel])


def read_facts(vault_root: Path, rel: str) -> Facts:
    with read.snapshot(vault_root) as view:
        return _facts_for(view, [rel])[rel]


def observed_facts(vault_root: Path, observed: dict[str, OnDisk | None]) -> dict[str, Facts]:
    """Judge one watcher batch against the same snapshot, including queued relationship blocks."""
    with read.snapshot(vault_root) as view:
        facts = _facts_for(view, list(observed))
        candidates = {}
        for rel, disk in observed.items():
            page = facts[rel].page
            if disk is not None and page is not None and 0 < disk.size - page.size <= relationship_files.MAX_BLOCK_BYTES:
                candidates[rel] = disk.sha256
        _recognise_renderings(view, facts, candidates)
        return facts


def _facts_for(
    view: read.StoreSnapshot, rels: list[str], *, moving: set[str] | None = None
) -> dict[str, Facts]:
    """What the store records about each of ``rels``, read in batches through ``view``.

    ``moving`` names the paths that a queued move leaves, when the caller knows them; otherwise
    each batch asks the queue.
    """
    database = view.connection
    found: dict[str, Facts] = {}
    wanted = list(dict.fromkeys(rels))
    for start in range(0, len(wanted), read.KEYS_PER_QUERY):
        batch = wanted[start : start + read.KEYS_PER_QUERY]
        within = f"IN ({', '.join('?' * len(batch))})"
        queued = {
            row[0]: Intent(*row)
            for row in database.execute(
                "SELECT q.path, q.revision, q.operation, q.from_path, q.queued_at, "
                "EXISTS (SELECT 1 FROM store_audit a WHERE a.path = q.path AND a.revision = q.revision "
                "AND a.reason = ?) "
                f"FROM store_projection_queue q WHERE q.path {within}",
                (write.MEDIA_PAYLOAD_WRITE_REASON, *batch),
            )
        }
        recorded = {
            row[0]: Manifest(*row[1:])
            for row in database.execute(
                "SELECT path, sha256, size, mtime_ns, revision FROM store_manifest "
                f"WHERE path {within}",
                batch,
            )
        }
        held = {
            row[0]: write.HeldRow(*row)
            for row in database.execute(
                f"SELECT path, kind, detected_at, sha256 FROM store_held WHERE path {within}", batch
            )
        }
        binaries = {
            row[0]: read.BinaryMeta(*row)
            for row in database.execute(
                f"SELECT path, sha256, size, revision FROM store_binaries WHERE path {within}",
                batch,
            )
        }
        if moving is None:
            leaving = {
                row[0]
                for row in database.execute(
                    "SELECT DISTINCT from_path FROM store_projection_queue "
                    f"WHERE operation = 'move' AND from_path {within}",
                    batch,
                )
            }
        else:
            leaving = moving & set(batch)
        pages = view.page_metas(batch)
        audited = _audited_for(database, batch, recorded)
        removed = _removed_for(database, [rel for rel in batch if rel in recorded])
        for rel in batch:
            found[rel] = Facts(
                path=rel,
                snapshot_revision=view.revision,
                intent=queued.get(rel),
                page=pages.get(rel),
                manifest=recorded.get(rel),
                held_row=held.get(rel),
                audited=frozenset(audited.get(rel, ())),
                removed=rel in removed,
                binary=binaries.get(rel),
                moves_away=rel in leaving,
            )
    return found


def _audited_for(
    database: Connection, rels: list[str], manifests: dict[str, Manifest]
) -> dict[str, set[str]]:
    """The hashes that ``Facts.audited`` names for each of ``rels``, in three statements.

    A page with a manifest row takes the rows after the manifest's revision. A page with none has no
    file that the projector recorded, so only its latest life counts: the writes after the last
    removal that came before the latest write, and after the latest migration or rollback of the
    vault. A removal after that write may still be queued, and the file that it removes is this
    life's. The bytes of an earlier life never count, because a person may have restored them. A
    binary takes its last row.
    """
    found: dict[str, set[str]] = {}
    binaries = [rel for rel in rels if ownership.classify(rel) is not ownership.Ownership.PAGE]
    recorded = [rel for rel in rels if rel in manifests and rel not in binaries]
    lives = [rel for rel in rels if rel not in manifests and rel not in binaries]
    # Each condition is built from the closed audit rules in ``write``, never from a path.
    statements = (
        (
            binaries,
            "SELECT path, sha256 FROM store_audit WHERE seq IN (SELECT MAX(seq) FROM store_audit "
            "WHERE path IN ({}) AND sha256 IS NOT NULL GROUP BY path)",
        ),
        (
            recorded,
            "SELECT DISTINCT a.path, a.sha256 FROM store_audit a "
            "JOIN store_manifest m ON m.path = a.path "
            "WHERE a.path IN ({}) AND a.revision > m.revision AND a.sha256 IS NOT NULL",
        ),
        (
            lives,
            # Each path's bounds come from two grouped reads, computed once per path: its latest
            # write, then its last removal before that write. A correlated bound would be read
            # again for every audit row that the final join visits.
            "WITH latest AS (SELECT path, MAX(seq) AS began FROM store_audit "
            f"WHERE path IN ({{}}) AND {write.BEGINS_A_LIFE} GROUP BY path), "
            "life AS (SELECT l.path AS path, MAX(COALESCE(MAX(e.seq), 0), "
            f"(SELECT COALESCE(MAX(r.seq), 0) FROM store_audit r WHERE {write.RESETS_EVERY_LIFE})"
            ") AS starts_after FROM latest l LEFT JOIN store_audit e ON e.path = l.path "
            f"AND {write.ENDS_A_LIFE} AND e.seq < l.began GROUP BY l.path) "
            "SELECT DISTINCT a.path, a.sha256 FROM life JOIN store_audit a ON a.path = life.path "
            f"WHERE {write.BEGINS_A_LIFE} AND a.sha256 IS NOT NULL AND a.seq > life.starts_after",
        ),
    )
    for paths, statement in statements:
        if paths:
            for rel, sha256 in database.execute(
                statement.format(", ".join("?" * len(paths))), paths
            ):
                found.setdefault(rel, set()).add(sha256)
    return found


def _removed_for(database: Connection, rels: list[str]) -> set[str]:
    """Which of ``rels``, each with a manifest row, Evermatter removed or moved away after the
    manifest's revision."""
    if not rels:
        return set()
    return {
        row[0]
        for row in database.execute(
            "SELECT DISTINCT a.path FROM store_audit a JOIN store_manifest m ON m.path = a.path "
            f"WHERE a.path IN ({', '.join('?' * len(rels))}) AND a.revision > m.revision "
            f"AND {write.ENDS_A_LIFE}",
            rels,
        )
    }


def record_held(
    tx: Connection,
    rel: str,
    kind: str,
    base_revision: int | None,
    store_revision: int | None,
    sha256: str,
    body: bytes | None,
) -> None:
    """Hold ``rel`` for a person to resolve, inside the caller's transaction.

    One row for each path: a second outside change replaces the bytes and keeps the first
    detection time, so a person's repeated saves are one held item.
    """
    tx.execute(
        "INSERT INTO store_held(path, kind, base_revision, store_revision, sha256, "
        "body, detected_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET "
        "kind = excluded.kind, base_revision = excluded.base_revision, "
        "store_revision = excluded.store_revision, sha256 = excluded.sha256, "
        "body = excluded.body",
        (rel, kind, base_revision, store_revision, sha256, body, write.timestamp()),
    )


def release_hold(writer: CollectionWriter, held: write.HeldRow | None) -> None:
    """Drop the hold that ``held`` read, unless a later change replaced it."""
    assert held is not None
    # A hold is the vault store's own row: no collection's release reads it.
    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute(
            "DELETE FROM store_held WHERE path = ? AND kind = ? AND detected_at = ? AND sha256 IS ?",
            (held.rel, held.kind, held.detected_at, held.sha256),
        )


def _settle_own_file(writer: CollectionWriter, *, hold: write.HeldRow, page: read.PageMeta, own: OnDisk | None) -> None:
    """Queue ``page``, and for its ``own`` file drop the hold and record the file, unless either changed since it was read."""
    # Holds, the manifest and the projection queue are the vault store's own tables.
    with writer.handle.transaction(collection_free=True) as tx:
        if tx.execute(
            "SELECT 1 FROM store_pages WHERE path = ? AND revision = ? AND sha256 = ?",
            (page.path, page.revision, page.sha256),
        ).fetchone() is None:
            return
        if own is not None:
            if not tx.execute(
                "DELETE FROM store_held WHERE path = ? AND kind = ? AND detected_at = ? AND sha256 IS ?",
                (hold.rel, hold.kind, hold.detected_at, hold.sha256),
            ).rowcount:
                return
            write.record_manifest(
                tx, page.path, own.sha256, own.size, own.mtime_ns, page.revision,
                canonical_sha256=page.sha256 if own.sha256 != page.sha256 else None,
            )
        tx.execute(
            "INSERT OR IGNORE INTO store_projection_queue(path, revision, operation, queued_at) "
            "SELECT ?, revision, 'write', ? FROM store_mode WHERE id = 1", (page.path, write.timestamp()),
        )


def _record_relation_file(writer: CollectionWriter, rel: str, installed: OnDisk | None, revision: int) -> None:
    assert installed is not None
    with writer.handle.transaction(collection_free=True) as tx:
        write.record_manifest(tx, rel, installed.sha256, installed.size, installed.mtime_ns, revision)


def record_file(
    tx: Connection, rel: str, sha256: str, size: int, mtime_ns: int, revision: int
) -> None:
    """Record what the file at ``rel`` holds; the page's mtime then says what a stat does."""
    write.record_manifest(tx, rel, sha256, size, mtime_ns, revision)
    tx.execute(
        "UPDATE store_pages SET mtime_ns = ? WHERE path = ? AND revision = ? AND sha256 = ?",
        (mtime_ns, rel, revision, sha256),
    )


def drop_binary_move(tx: Connection, dst: str, src: str) -> None:
    """The file of a binary's move is at ``dst``, or the move was given up: drop its intent.

    The writer calls it after its own rename, and the projector after it finishes a move. An intent
    that a later commit replaced names another source, or another operation, and stays.
    """
    tx.execute(
        "DELETE FROM store_projection_queue WHERE path = ? AND operation = 'move' "
        "AND from_path = ?",
        (dst, src),
    )


def _drop_intent(writer: CollectionWriter, path: str, revision: int) -> None:
    # A later commit that queued the path again holds a later revision, and its intent stays.
    with writer.handle.transaction(collection_free=True) as tx:
        tx.execute(
            "DELETE FROM store_projection_queue WHERE path = ? AND revision = ?", (path, revision)
        )


def _settle_binary_move(writer: CollectionWriter, intent: Intent) -> None:
    assert intent.from_path is not None
    # The projection queue is the vault store's own table, as in `_drop_intent`.
    with writer.handle.transaction(collection_free=True) as tx:
        drop_binary_move(tx, intent.path, intent.from_path)


def _turn_into_write(tx: Connection, intent: Intent) -> None:
    """A move whose bytes need a rewrite is a write of its new path, unless a commit changed it."""
    tx.execute(
        "UPDATE store_projection_queue SET operation = 'write', from_path = NULL "
        "WHERE path = ? AND revision = ? AND operation = 'move'",
        (intent.path, intent.revision),
    )


# -- disk, through the held filesystem ------------------------------------------------------------


def anchor(root: Path) -> Path:
    """The vault root as the held filesystem anchors it: a symlinked root, and on Windows a root
    junction, resolves first, as the store's own routes do."""
    return root.resolve() if os.name == "nt" or root.is_symlink() else root


def _missing(result: held_fs.HeldResult) -> bool:
    return not result.ok and result.error is not None and result.error.code == "MISSING"


def _split(rel: str) -> tuple[str, str]:
    folder, _, leaf = rel.rpartition("/")
    return folder, leaf


def _parent(
    filesystem: held_fs.HeldFilesystem, folder: str, *, create: bool = False, access: str = "read"
) -> held_fs.HeldResult[held_fs.HeldDirectory]:
    """Hold ``folder``, where "" is the vault root: the held filesystem names it "." and refuses "".

    ``_split`` gives "" for a file at the vault root, so every hold of a folder goes through here.
    """
    return filesystem.parent(folder or ".", create=create, access=access)


def observe(
    filesystem: held_fs.HeldFilesystem,
    rel: str,
    *,
    keep_body: bool = False,
    trusted: tuple[held_fs.FileVersion, str] | None = None,
) -> OnDisk | None:
    """The file at ``rel`` with its hash, or None when no file is there.

    The hash is streamed, so a file of any size costs no memory. With ``keep_body`` the bytes come
    too, unless the file is above ``HELD_BODY_LIMIT``. A caller that hashed a version before passes
    it as ``trusted`` with that hash, and a file that still shows that exact version is not read
    again. A refusal other than absence raises ``HeldFsError``: a symlink, an unreadable folder or
    a name that differs only by case is not something to judge, and the intent stays queued.
    """

    def read_file(file: held_fs.HeldFile) -> OnDisk:
        version = file.version()
        body = None
        if trusted is not None and trusted[0] == version and not keep_body:
            digest = trusted[1]
        elif keep_body and version.size <= HELD_BODY_LIMIT:
            body = filesystem.read(file, max_bytes=HELD_BODY_LIMIT).require()
            digest = hashlib.sha256(body).hexdigest()
        else:
            digest = _stream_sha256(file)
        return OnDisk(
            sha256=digest,
            size=version.size,
            mtime_ns=version.mtime_ns,
            identity=file.identity,
            permissions=_permissions(file),
            body=body,
            version=version,
        )

    return _with_file(filesystem, rel, read_file)


def witness(filesystem: held_fs.HeldFilesystem, rel: str) -> held_fs.FileVersion | None:
    """The file's held version without reading its bytes, or None when no file is there."""
    return _with_file(filesystem, rel, lambda file: file.version())


def _with_file(
    filesystem: held_fs.HeldFilesystem, rel: str, use: Callable[[held_fs.HeldFile], _Found]
) -> _Found | None:
    """``use`` of the held file at ``rel``, or None when it is missing; other refusals raise."""
    folder, leaf = _split(rel)
    # A look changes nothing, so it holds the folder for reading: "read" is the only access that the
    # Windows backend grants on the vault root, where a root-level Markdown file lives.
    opened = _parent(filesystem, folder)
    if _missing(opened):
        return None
    with opened.require() as parent:
        found = filesystem.file(parent, leaf)
        if _missing(found):
            return None
        with found.require() as file:
            return use(file)


def _stream_sha256(file: held_fs.HeldFile) -> str:
    """The file's hash, read in chunks from a duplicate of the held descriptor."""
    with os.fdopen(os.dup(file.descriptor), "rb") as stream:
        stream.seek(0)
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _permissions(file: held_fs.HeldFile) -> int | None:
    descriptor = getattr(file, "descriptor", None)
    return stat.S_IMODE(os.fstat(descriptor).st_mode) if isinstance(descriptor, int) else None


def _keep_permissions(permissions: int | None) -> Callable[[held_fs.HeldFile], None] | None:
    """A replacement keeps the mode of the file it replaces; a new file takes the default mode."""
    # Windows has no mode bits to carry; its attributes stay with the held filesystem's own rules.
    if permissions is None or os.name == "nt":
        return None

    def prepare(staged: held_fs.HeldFile) -> None:
        descriptor = getattr(staged, "descriptor", None)
        if isinstance(descriptor, int):
            os.fchmod(descriptor, permissions)

    return prepare


def _retrying(operation: Callable[[], held_fs.HeldResult]) -> None:
    """Run a held operation, waiting out a transient Windows sharing refusal; other refusals raise.

    The Windows backend does not retry, and a replacement or an unlink that a scanner holds open
    fails for a moment. Only a ``PermissionError`` cause reaches the waiting wrapper.
    """

    def once() -> None:
        result = operation()
        error = result.error
        if (
            error is not None
            and error.code == "IO_REFUSED"
            and isinstance(error.cause, PermissionError)
        ):
            raise error.cause
        result.require()

    vault.replace_tolerating_transient_sharing(once)


def _publish(
    filesystem: held_fs.HeldFilesystem,
    rel: str,
    body: bytes | held_fs.Chunks,
    existing: OnDisk | None,
    check: Callable[[], None],
    *,
    allocation_root: Path | None = None,
    sha256: str | None = None,
    rename_new: bool = False,
    permissions: int | None = None,
    after_install: Callable[[held_fs.StableIdentity], None] | None = None,
) -> OnDisk:
    """Write ``body`` to a new file, or replace ``existing`` only while it is still that exact file.

    The held filesystem compares the file's identity and hash again just before the replacing
    rename and makes the temporary durable before it. A create-only install uses a hard link or,
    with ``rename_new``, a no-replace rename. This flushes the file's folder
    after the install, and the folder above each folder that it made, before it returns.
    A new file takes ``permissions``, or the held filesystem's default mode.

    ``check`` runs after the bytes are staged, at the publication's last hook before it installs
    them: ``validate_existing`` before a replacement, ``before_install`` before a create-only install.
    """
    folder, leaf = _split(rel)
    opened, created = _open_creating(filesystem, folder)
    with opened.require() as parent:
        published: list[held_fs.StableIdentity] = []

        def publish():
            from .. import media_capacity
            from ..cli_ops import OpError

            capacity = (nullcontext() if allocation_root is None else
                        media_capacity.upload_room(allocation_root, device=parent.identity.device))
            try:
                with capacity as room:
                    if room is not None:
                        assert isinstance(body, bytes)
                        room.require(len(body))
                    result = held_fs.publish_bytes(
                        filesystem,
                        parent,
                        leaf,
                        body,
                        expected_identity=None if existing is None else existing.identity,
                        expected_sha256=None if existing is None else existing.sha256,
                        rename_new=rename_new,
                        validate_existing=None if existing is None else (lambda _held: check()),
                        prepare=_keep_permissions(permissions if existing is None else existing.permissions),
                        before_install=check if existing is None else None,
                    )
            except OpError as refused:
                if refused.code == media_capacity.UPLOAD_SPACE_BUSY:
                    raise Deferred(refused.code) from refused
                raise
            if result.ok:
                published.append(result.require())
            return result

        _retrying(publish)
        if after_install is not None:
            after_install(published[-1])
        _flush(filesystem, parent)
        _flush_above(filesystem, created)
        if sha256 is None:
            assert isinstance(body, bytes)
            sha256 = hashlib.sha256(body).hexdigest()
        return _installed(filesystem, parent, leaf, published[-1], sha256)


def _open_creating(
    filesystem: held_fs.HeldFilesystem, folder: str
) -> tuple[held_fs.HeldResult[held_fs.HeldDirectory], list[str]]:
    """Open ``folder`` for a change, making it if need be, with the folders that did not exist."""
    opened = _parent(filesystem, folder, access="mutate")
    if not _missing(opened):
        return opened, []
    absent = [folder]
    above = _split(folder)[0]
    while above:
        probe = _parent(filesystem, above)
        if probe.ok:
            probe.require().close()
            break
        if not _missing(probe):
            probe.require()
        absent.append(above)
        above = _split(above)[0]
    return _parent(filesystem, folder, create=True, access="mutate"), absent


def _flush(filesystem: held_fs.HeldFilesystem, directory: held_fs.HeldDirectory) -> None:
    """Make the name changes in ``directory`` durable."""
    # Windows cannot open a directory for a flush: a rename is durable once the file's flush
    # returned.
    if os.name != "nt":
        filesystem.flush_directory(directory).require()


def _flush_above(filesystem: held_fs.HeldFilesystem, created: list[str]) -> None:
    """Make durable the entries that a ``create`` made: each new folder sits in a folder above."""
    for folder in created:
        _flush_folder(filesystem, _split(folder)[0])


def _flush_through_root(filesystem: held_fs.HeldFilesystem, folder: str) -> None:
    """Make the name changes in ``folder`` and in every folder above it, up to the root, durable."""
    while True:
        _flush_folder(filesystem, folder)
        if not folder:
            return
        folder = _split(folder)[0]


def _flush_folder(filesystem: held_fs.HeldFilesystem, folder: str) -> None:
    """Make the name changes in ``folder`` durable; a folder that does not exist has none."""
    if os.name == "nt":
        return
    opened = _parent(filesystem, folder, access="flush")
    if _missing(opened):
        return
    with opened.require() as directory:
        filesystem.flush_directory(directory).require()


def _installed(
    filesystem: held_fs.HeldFilesystem,
    parent: held_fs.HeldDirectory,
    leaf: str,
    identity: held_fs.StableIdentity,
    sha256: str,
) -> OnDisk:
    """What the installed file shows, after a check that it is still the file that was installed."""
    with filesystem.file(parent, leaf).require() as file:
        version = file.version()
        if file.identity != identity:
            raise Deferred("the file changed as soon as it was installed")
        return OnDisk(sha256, version.size, version.mtime_ns, file.identity, _permissions(file))


def _unlink(
    filesystem: held_fs.HeldFilesystem, rel: str, expected: OnDisk, check: Callable[[], None]
) -> None:
    """Remove the file only while it is still the exact file, with the bytes, that was judged, and
    only right after ``check``, on every try."""
    folder, leaf = _split(rel)
    with _parent(filesystem, folder, access="mutate").require() as parent:
        with filesystem.file(parent, leaf, access="mutate").require() as file:
            if file.identity != expected.identity or _stream_sha256(file) != expected.sha256:
                raise Deferred("the file changed before it was removed")

            def unlink() -> held_fs.HeldResult:
                check()
                return filesystem.unlink(file)

            _retrying(unlink)
        _flush(filesystem, parent)


def move_into_custody(vault_root: Path, rel: str, custody: str) -> None:
    """Move the file at ``rel`` to the free path ``custody`` by one rename, whatever its bytes are
    now, following no link and replacing nothing; a refusal raises.

    Nothing is copied and then removed, so no write is lost: a write through a descriptor that was
    open before the move lands in the moved file.
    """
    with held_fs.acquire(anchor(Path(vault_root))).require() as filesystem:
        take_into_custody(filesystem, rel, custody)


def take_into_custody(filesystem: held_fs.HeldFilesystem, rel: str, custody: str) -> None:
    """``move_into_custody`` for a caller that moves many files and holds the vault's filesystem."""
    old_folder, old_leaf = _split(rel)
    new_folder, new_leaf = _split(custody)
    with _parent(filesystem, old_folder, access="mutate").require() as old_parent:
        with filesystem.file(old_parent, old_leaf, access="mutate").require() as file:
            opened, created = _open_creating(filesystem, new_folder)
            with opened.require() as new_parent:
                _retrying(lambda: filesystem.rename(file, new_parent, new_leaf, replace=False))
                _flush_above(filesystem, created)


def _move_parts(
    filesystem: held_fs.HeldFilesystem, old_page: str, new_page: str, check: Callable[[], None]
) -> None:
    """Move a page's dot folder of parts beside the page's new path, as the page's move left it.

    The writer renames the folder right after its commit; a kill before that leaves it here. The
    store owns nothing in a dot folder, so the folder moves only to a free name, and a folder that
    a person put there stays. A raw-marked page's parts are pages and move by their own intents.
    """
    from ..extraction_parts import folder_for

    old_parts = folder_for(Path(old_page)).as_posix()
    new_parts = folder_for(Path(new_page)).as_posix()
    if ownership.owns_folder(old_parts):
        return
    new_folder, new_leaf = _split(new_parts)
    source = _parent(filesystem, old_parts, access="mutate")
    if _missing(source):
        return
    with source.require() as held:
        opened, created = _open_creating(filesystem, new_folder)
        with opened.require() as new_parent:
            # A name that is taken refuses the rename: a person's folder there stays, and so does
            # this one.
            check()
            if not filesystem.rename_directory(held, new_parent, new_leaf).ok:
                return
            _flush_above(filesystem, created)
    _flush_folder(filesystem, _split(old_parts)[0])


def _rename(
    filesystem: held_fs.HeldFilesystem,
    old: str,
    new: str,
    expected: OnDisk,
    check: Callable[[], None],
    *,
    in_place: bool = False,
) -> OnDisk:
    """Rename the old file to a free path, only while it is still the exact file that was judged,
    and only right after ``check``, on every try.

    ``in_place`` says that the new path is another spelling of the old one on a filesystem that folds
    case, so the new name is not free but names this same file; the rename then replaces it with itself.

    The source is checked before the destination folder is made, so a refused rename leaves no new
    folder. On POSIX the rename flushes both folders; this flushes the folders above any new one.
    """
    old_folder, old_leaf = _split(old)
    new_folder, new_leaf = _split(new)
    with _parent(filesystem, old_folder, access="mutate").require() as old_parent:
        with filesystem.file(old_parent, old_leaf, access="mutate").require() as file:
            if file.identity != expected.identity or _stream_sha256(file) != expected.sha256:
                raise Deferred("the file changed before it was renamed")
            opened, created = _open_creating(filesystem, new_folder)
            with opened.require() as new_parent:

                def rename() -> held_fs.HeldResult:
                    check()
                    return filesystem.rename(file, new_parent, new_leaf, replace=in_place)

                _retrying(rename)
                _flush_above(filesystem, created)
                return _installed(
                    filesystem, new_parent, new_leaf, expected.identity, expected.sha256
                )
