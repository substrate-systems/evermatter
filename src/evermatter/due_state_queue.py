"""The S1 arm's projection queue: due-state deltas apply off the store thread (design D8).

On the S1 arm (``EVERMATTER_STORE_WRITE_WORKER``) a served store-mode vault has one ``_Projection``.
The store thread appends each due-state delta to its queue, inside the unit that commits it and
with that commit's point pair, and never waits for projection work. One drainer thread applies
the queue in commit order. Each round reads one owner-local served snapshot, and its payload is
then what in-process readers read. One saver thread writes the newest payload, at most once per
interval, and after it the covered points beside it.

A lost update starts the due-state rebuild: an item that fails to apply, an item before the
covered points, a process that stopped before a save held its item (the start check finds it),
or a projection file that another process replaced, such as a command-line write while this
service held no lease (the saver finds it). The rebuild reads its point pair, builds, and hands
the build to the drainer. The build reads in slices, at or after that pair, and holds no borrow
and no snapshot of the store between two of them (``_Projection._build_served``). The drainer
replays onto the build every item that it kept since the rebuild started and that is not before
that pair, then publishes the build.

Everything here is advisory. A failure costs a rebuild, never a save.
"""

from __future__ import annotations

import atexit
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: Where the covered points live, beside the projection. The saver writes them after the
#: projection file lands, so they are never ahead of it.
COVERED_FILENAME = ".due-state-covered.json"

#: A round's bounds, so it holds its snapshot, and the WAL frames that it pins, briefly. Allowances.
ROUND_ITEMS = 64
ROUND_SECONDS = 0.05
#: The longest wait before a refused round, or a refused rebuild, tries again.
RETRY_SECONDS = 1.0
#: The least time between the end of one rebuild that failed applies asked for and the start of
#: the next. Until it passes, readers are told that the projection may be stale. An allowance.
#: Counting from the end keeps the bound when a rebuild itself takes longer than this.
FAILED_APPLY_REBUILD_SECONDS = 60.0
#: The least time between the end of one save and the start of the next. An allowance.
SAVE_INTERVAL_SECONDS = 10.0
#: How long a request worker waits for its own items before it marks its due block. An allowance.
REPLY_WAIT_SECONDS = 0.1
#: How long a recall's question waits for a save's items (`published`), of the 150 ms that the read engine allows.
SETTLE_SECONDS = 0.05
#: The longest pause between two looks at a store that shows a commit whose items are still to come.
LONGEST_PAUSE_SECONDS = 0.01
#: How long a clean stop waits for the queue to drain.
STOP_SECONDS = 5.0

#: Why a save's due block is left out: its items missed the wait, its projection is missing or its
#: own item failed, or a lost update waits for its rebuild.
BEHIND = "projection_behind"
UNAVAILABLE = "projection_unavailable"

#: What ``payload`` returns for a vault that no queue serves.
NOT_HELD = object()

_RUNTIMES: dict[str, _Projection] = {}
_RUNTIMES_LOCK = threading.Lock()


@dataclass(frozen=True)
class Points:
    """A commit's audit point and Records transaction point, in the store they belong to."""

    store: str
    audit: int
    txn: int

    def before(self, other: Points) -> bool:
        """Whether this pair is before ``other``: no point greater, and one smaller."""
        return (
            self.store == other.store
            and self.audit <= other.audit
            and self.txn <= other.txn
            and (self.audit, self.txn) != (other.audit, other.txn)
        )


@dataclass(eq=False)
class _Item:
    seq: int
    apply: Callable[[], Any]
    points: Points | None
    #: A background job's merge, not a commit: the order check skips it and it moves no points.
    merge: bool
    applied: bool = False


class _Draining:
    """The drainer's apply step: what ``due_state`` reads and writes while one item applies."""

    __slots__ = ("root", "payload", "counts", "read_past")

    def __init__(
        self, root: str, payload: dict[str, Any] | None, counts: bool, read_past: bool = False
    ) -> None:
        self.root = root
        self.payload = payload
        #: Whether this apply bumps the emission ledger: only an item's first apply does.
        self.counts = counts
        #: Whether the payload comes from a build that may have read the store after this item's commit,
        #: so a row in it may already be newer than the item.
        self.read_past = read_past


_DRAINING: ContextVar[_Draining | None] = ContextVar("exomem_due_state_draining", default=None)


def _key(vault_root: Path | str) -> str | None:
    """The runtime key of a vault, or None when no queue serves it. Free when none runs."""
    if not _RUNTIMES:
        return None
    key = str(vault_root)
    if key in _RUNTIMES:
        return key
    resolved = str(Path(vault_root).resolve())
    return resolved if resolved in _RUNTIMES else None


def _held(vault_root: Path | str) -> _Projection | None:
    key = _key(vault_root)
    return _RUNTIMES.get(key) if key is not None else None


def serves(vault_root: Path | str) -> bool:
    """Whether a projection queue serves this vault, so its due-state deltas apply on the drainer."""
    return _held(vault_root) is not None


def draining(vault_root: Path | str) -> _Draining | None:
    """The drainer's apply step for this vault, when the caller runs inside it."""
    scope = _DRAINING.get()
    if scope is None or (scope.root != str(vault_root) and _key(vault_root) != scope.root):
        return None
    return scope


def read_past(vault_root: Path | str) -> bool:
    """Whether the item that applies now may be older than a row of the payload it applies to."""
    scope = draining(vault_root)
    return scope is not None and scope.read_past


def payload(vault_root: Path | str) -> Any:
    """``(token, payload)`` that in-process readers read, or ``NOT_HELD``.

    Inside the drainer's apply step it is the step's own payload. Before the drainer has read the
    file, it is ``NOT_HELD`` too, so a reader reads the file.
    """
    if (scope := draining(vault_root)) is not None:
        return (("due-state-apply", id(scope)), scope.payload)
    projection = _held(vault_root)
    if projection is None:
        return NOT_HELD
    projection.notice_replacement()
    with projection.lock:
        if not projection.loaded:
            return NOT_HELD
        return (("due-state-queue", id(projection), projection.version), projection.published)


def published_points(vault_root: Path | str) -> tuple[Points | None, bool] | None:
    """The point pair that the payload readers see covers, and whether queued items follow it.

    None where no queue serves the vault, as each delta is then in the projection when its write
    returns. The pair is None while the payload can miss an earlier commit: before the drainer has
    read the file, with no projection, and until the rebuild of a lost update publishes.
    """
    projection = _held(vault_root)
    if projection is None:
        return None
    projection.notice_replacement()
    with projection.lock:
        current = projection.loaded and projection.published is not None and not projection.lost
        return projection.reaches if current else None, bool(projection.items) or projection.done < projection.taken


def refresh(vault_root: Path | str) -> None:
    """Rebuild the projection in the background, so that its covered points reach the newest commit."""
    projection = _held(vault_root)
    if projection is not None:
        projection.request_rebuild()


def published(vault_root: Path | str) -> tuple[dict[str, Any], Points] | None:
    """The payload that in-process readers read, with the points that it covers.

    None when no queue holds one, or when it may miss a commit. It waits up to ``SETTLE_SECONDS`` for a commit
    whose items are not in the payload yet. A vault that has no payload yet, such as a new one, gets it from a
    rebuild in the background that this starts: a read door serves no recall of a page before one exists.
    """
    projection = _held(vault_root)
    if projection is None:
        return None
    projection.notice_replacement()
    settled = projection.settled(time.monotonic() + SETTLE_SECONDS)
    with projection.lock:
        covered = settled or projection.reaches
        if not projection.lost and projection.published is not None and covered is not None:
            return projection.published, covered
        # A lost one has its rebuild already. One that the drainer has not read from its file yet needs none.
        missing = projection.loaded and projection.published is None and not projection.lost
    if missing:
        projection.request_rebuild(inline=False)
    return None


def lost(vault_root: Path | str) -> bool:
    """Whether a lost update waits for its rebuild, so due-state reads may miss a commit."""
    projection = _held(vault_root)
    return projection is not None and projection.lost


class Batch:
    """All deltas from one snapshot. A round may end after any item, so only the whole batch can cover its points."""

    def __init__(self, points: Points) -> None:
        self.points = points
        self.steps: list[Callable[[], Any]] = []

    def submit(self, root: Path) -> None:
        if self.steps:
            offer(root, self.apply, points=self.points)

    def apply(self) -> None:
        for step in self.steps:
            step()


def offer(
    vault_root: Path | str,
    apply: Callable[[], Any],
    *,
    points: Points | None | object = None,
    merge: bool = False,
) -> bool:
    """Append ``apply`` to the vault's queue; False where no queue serves it or inside the drainer.

    A commit's item reads its point pair here, on the store thread, from the unit's own writer,
    unless the caller read the pair with the commits that it follows. A merge item carries the pair
    its job read before it began.
    """
    projection = _held(vault_root)
    if projection is None or draining(vault_root) is not None:
        return False
    if isinstance(points, Batch):
        points.steps.append(apply)
        return True
    from . import write_advice

    if not merge and points is None:
        points = _store_thread_points(projection.root)
    item = projection.append(apply, points=points if isinstance(points, Points) else None, merge=merge)
    write_advice.note_projection_item(projection.root, item.seq)
    return True


def wait(vault_root: Path | str, seqs: Iterable[int], *, owed: bool) -> str | None:
    """Wait until the drainer has taken ``seqs``; None when they applied to a current projection.

    Otherwise the reason that the save's due block is left out (``BEHIND``, ``UNAVAILABLE``, or
    ``due_state.REBUILDING``). It holds no lock and no snapshot while it waits. A reply that owes
    no due block does not wait, except in the suite, which runs background work inline.
    """
    projection = _held(vault_root)
    if projection is None or not (owed or _sync()):
        return None
    return projection.wait(tuple(seqs), _reply_wait())


def store_points(vault_root: Path | str) -> Points | None:
    """The store's point pair now, for a job that reads before it computes; None without a queue."""
    projection = _held(vault_root)
    if projection is None or draining(vault_root) is not None:
        # Inside the drainer a job's merge applies at once, so it needs no points.
        return None
    return _store_thread_points(projection.root) or _snapshot_points(projection.root)


def rebuild(vault_root: Path | str, build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one due-state rebuild on this thread, publish it through the drainer, and return it."""
    projection = _held(vault_root)
    if projection is None:
        return build()
    # The store thread and the drainer never wait for the drainer: they hand the build on.
    return projection.rebuild_now(build)


def request_rebuild(vault_root: Path | str) -> None:
    """Rebuild a missing projection in the background, once per vault at a time."""
    projection = _held(vault_root)
    if projection is None:
        return
    with projection.lock:
        if projection.loaded and projection.published is not None:
            return
    projection.request_rebuild()


def start(vault_root: Path) -> None:
    """Serve a vault's projection queue. The store calls it when it opens on the S1 arm.

    It reads the store's point pair and checks the covered points before the store serves a write.
    """
    root = Path(vault_root).resolve()
    key = str(root)
    with _RUNTIMES_LOCK:
        if key in _RUNTIMES:
            return
        projection = _Projection(root)
        projection.check = _start_check(root)
        _RUNTIMES[key] = projection
    projection.run()


def stop(vault_root: Path) -> None:
    """Drain the queue, then save the last payload at once. The store calls it when it closes."""
    with _RUNTIMES_LOCK:
        projection = _RUNTIMES.pop(str(Path(vault_root).resolve()), None)
    if projection is not None:
        projection.stop(_snapshot_points(projection.root, offered=True))


def _stop_all() -> None:
    # The interpreter's exit: a one-shot process keeps its last delta.
    with _RUNTIMES_LOCK:
        projections = list(_RUNTIMES.values())
        _RUNTIMES.clear()
    for projection in projections:
        projection.stop(None)


atexit.register(_stop_all)


def _sync() -> bool:
    from . import due_state

    return due_state._sync_due_state_warm()


def _reply_wait() -> float:
    # The suite runs background work inline; there a reply waits for its items and their save.
    return 60.0 if _sync() else REPLY_WAIT_SECONDS


def _save_interval() -> float:
    return 0.0 if _sync() else SAVE_INTERVAL_SECONDS


def points_at(conn: Any) -> Points:
    """The point pair that ``conn``'s transaction reads."""
    from .collection_store.connection import pin_commit
    from .collection_store.views import store_identity
    from .vault_store.read import audit_point

    identity = store_identity(conn)
    return Points(
        f"{identity.get('store_id', '')}:{identity.get('instance_id', '')}",
        int(audit_point(conn)),
        int(pin_commit(conn)),
    )


def _offered_points(root: Path, conn: Any) -> Points | None:
    from .vault_store import foreign_commits

    return None if foreign_commits.unoffered(root, conn) else points_at(conn)


def _store_thread_points(root: Path) -> Points | None:
    """The point pair that the store thread's own writer sees, after the unit's commit, or None where that pair
    also covers a commit of the save core whose item is not in the queue yet."""
    from .collection_store import runtime
    from .collection_store.preview import bound_writer

    if not runtime.on_store_thread(root):
        return None
    writer = bound_writer(root)
    if writer is None:
        return None
    try:
        return _offered_points(root, writer.connection)
    except Exception:  # noqa: BLE001 -- an item without points is checked by the start check
        log.debug("due-state queue could not read the commit's points", exc_info=True)
        return None


def _served_points(root: Path) -> Points | None:
    """The point pair of the snapshot that the caller reads in, or of a fresh one."""
    from .collection_store.preview import bound_writer

    writer = bound_writer(root)
    if writer is not None:
        try:
            return points_at(writer.connection)
        except Exception:  # noqa: BLE001 -- a fresh snapshot reads the points instead
            log.debug("due-state queue could not read the snapshot's points", exc_info=True)
    return _snapshot_points(root)


def _creating(root: Path) -> dict[str, dict[str, Any]]:
    """The claims row of each Records collection that a pending create names, by its manifest's path.

    The create has committed, and until the marker names its collection a sweep of the vault does not find it.
    Its item is before the caller's points, so no replay adds the row either.
    """
    from .collection_store import authority
    from .collection_store.preview import bound_writer
    from .due_state import _claim_projection_row

    writer = bound_writer(root)
    if writer is None:
        return {}
    rows: dict[str, dict[str, Any]] = {}
    try:
        intent = authority.pending_create(writer.connection)
        if intent is None or intent["kind"] != authority.CREATE:
            return {}
        for entry in intent["collections"]:
            manifest = writer._projection_manifest(entry["collection_id"])
            if manifest.semantic_profile == "records":
                rows[str(manifest.path)] = _claim_projection_row(
                    manifest, writer._projection_snapshot(entry["collection_id"])
                )
    except Exception:  # noqa: BLE001 -- advisory: that collection claims nothing until its next write
        log.warning("due-state queue could not read the store's pending create", exc_info=True)
    return rows


def _stored_collections(root: Path) -> frozenset[tuple[Any, ...]]:
    """Each collection that the store holds, with its paths and whether an import brought it in."""
    from .collection_store.preview import bound_writer

    writer = bound_writer(root)
    if writer is None:
        return frozenset()
    return frozenset(writer.connection.execute(
        "SELECT collection_id, manifest_path, source_path, legacy_audit_status IS NOT NULL FROM collections"
    ).fetchall())


def _snapshot_points(root: Path, *, offered: bool = False) -> Points | None:
    """The point pair of a fresh snapshot; with ``offered``, only where the queue took an item for all of it."""
    from .vault_store import read

    try:
        with read.snapshot(root, join_request=False, holder="due_state_queue") as view:
            return _offered_points(root, view.connection) if offered else points_at(view.connection)
    except Exception:  # noqa: BLE001 -- unknown points read as a gap, never as covered
        log.debug("due-state queue could not read the store's points", exc_info=True)
        return None


def _covered_path(root: Path) -> Path:
    from . import due_state

    return due_state.state_path(root).with_name(COVERED_FILENAME)


def _read_covered(root: Path) -> dict[str, Any] | None:
    try:
        stamp = json.loads(_covered_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return stamp if isinstance(stamp, dict) else None


def _write_covered(root: Path, points: Points | None, lost: bool) -> bool:
    """Write the stamp. The caller holds the projection's ``stamp_lock``, so a stale decision never lands last."""
    from . import due_state

    stamp: dict[str, Any] = {"lost": lost}
    if points is not None:
        stamp.update({"store": points.store, "audit": points.audit, "txn": points.txn})
    try:
        due_state._replace_json(_covered_path(root), stamp)
    except OSError:
        log.debug("due-state queue could not write the covered points", exc_info=True)
        return False
    return True


def _start_check(root: Path) -> tuple[Points | None, bool]:
    """The covered points to keep, and whether a lost update waits, read before the store serves a write.

    A missing projection needs no check: readers rebuild it, as before the change.
    """
    from . import due_state
    from .vault_store import read

    if not due_state.state_path(root).exists():
        return None, False
    stamp = _read_covered(root)
    pin = None
    try:
        if stamp is not None and not stamp.get("lost") and isinstance(stamp.get("audit"), int):
            pin = Points(str(stamp.get("store") or ""), int(stamp["audit"]), int(stamp.get("txn") or 0))
        with read.snapshot(root, join_request=False, holder="due_state_queue") as view:
            now = points_at(view.connection)
            if pin is None or pin.store != now.store or pin.txn != now.txn:
                # The store's own points, not the stamp's: a stamp ahead of a restored store would
                # read every later commit as out of order, and each would start a rebuild.
                return now, True
            changed = view.pages_changed_since(pin.audit)
    except Exception:  # noqa: BLE001 -- a check that cannot run reads as a gap
        log.debug("due-state start check could not run", exc_info=True)
        return pin, True
    # A row without a path, too many rows or a point past the log: None. A changed page: a gap.
    return now, changed is None or bool(changed[1])


class _Refused(Exception):
    """The store refused a read of a rebuild, or changed what it owns under it: the rebuild starts again."""


class _Projection:
    """One vault's queue, drainer, saver and rebuild."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = threading.Condition()
        self.items: deque[_Item] = deque()
        self.next_seq = 0
        #: Every item up to this sequence number has been taken.
        self.taken = 0
        #: Every item up to this sequence number is in the published payload, or marked lost.
        self.done = 0
        self.failed: deque[int] = deque(maxlen=1024)
        self.loaded = False
        self.published: dict[str, Any] | None = None
        #: The points that the published payload covers, None while it misses an update.
        self.reaches: Points | None = None
        self.version = 0
        #: Set by `start`: the covered points to keep and whether a lost update waits.
        self.check: tuple[Points | None, bool] = (None, False)
        # Owned by the drainer.
        self.current: dict[str, Any] | None = None
        self.covered: Points | None = None
        self.keeping: list[_Item] | None = None
        self.build: tuple[dict[str, Any], Points | None, int, int] | None = None
        self.replayed = 0
        #: The last item that the build in ``current`` may have read past (``_Draining.read_past``).
        self.read_to = 0
        #: The projection file's identity when this process last read or wrote it (``_replaced``).
        self.file_token: Any = None
        # Shared under `lock`.
        self.lost = False
        #: The covered points before the first lost item, which saves keep until a rebuild publishes.
        self.pin: Points | None = None
        self.lost_count = 0
        self.keep = False
        #: A finished build: its payload, its point pair, the lost updates it began with, and the last item that was
        #: queued when it ended.
        self.handed: tuple[dict[str, Any], Points | None, int, int] | None = None
        #: Whether a rebuild that `request_rebuild` started runs. Only that rebuild ends it (``_rebuild_requested``).
        self.rebuilding = False
        #: A refused repair left its work to the rebuild that runs, until a build of it starts.
        self.repair_owed = False
        #: Set when an item failed to apply, until a build starts that reads its commit.
        self.failed_apply = False
        #: When the last build that answered a failed apply ended, or infinity while one runs
        #: (``_hold_off``).
        self.failed_rebuild_at: float | None = None
        #: Builds that run and have not been handed to the drainer: items are kept while any runs.
        self.building = 0
        #: Kept items up to this sequence number committed before a build's snapshot opened.
        self.trim_to = 0
        #: Set by a reader that found the projection file changed; the saver checks it.
        self.recheck = False
        self.publishes = 0
        self.to_save: tuple[dict[str, Any], Points | None, bool, int] | None = None
        self.saved = 0
        #: The last item that the start check cannot see, which a save must hold before the stamp is clean.
        self.unstamped = 0
        #: Held while a thread decides a stamp and writes it, so the drainer's lost stamp and the
        #: saver's clean one never cross. Taken before ``lock``, never inside it.
        self.stamp_lock = threading.Lock()
        #: The payload that the last save wrote, so a save that changes nothing writes only the stamp.
        self.saved_payload: dict[str, Any] | None = None
        self.save_after = 0.0
        self.stopping = False
        self.threads: list[threading.Thread] = []

    # -- the store thread --------------------------------------------------------------

    def append(self, apply: Callable[[], Any], *, points: Points | None, merge: bool) -> _Item:
        with self.lock:
            self.next_seq += 1
            item = _Item(self.next_seq, apply, points, merge)
            self.items.append(item)
            self.lock.notify_all()
        return item

    # -- request workers ---------------------------------------------------------------

    def wait(self, seqs: tuple[int, ...], seconds: float) -> str | None:
        from . import due_state

        if not seqs:
            return None
        target = max(seqs)
        deadline = time.monotonic() + seconds
        sync = _sync()
        with self.lock:
            while self.done < target or (sync and self.saved < target and self.published is not None):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.stopping:
                    break
                self.lock.wait(remaining)
            if self.done < target:
                return BEHIND
            if self.published is None or any(seq in self.failed for seq in seqs):
                return UNAVAILABLE
            if self.lost:
                return due_state.REBUILDING
        return None

    # -- readers -----------------------------------------------------------------------

    def settled(self, until: float) -> Points | None:
        """The store's points now, once every item of the commits up to them is in the published payload.

        A save that changes nothing due appends no item, a row of a collection for one, so the points of the last
        item stay behind it. `stop` moves the covered points to the store's own by the same rule. None when a turn
        of the store thread or an item outlasts ``until``. An item that a request worker appends after its commit's
        turn can still be missing, as it is for every reader in the worker.
        """
        from .collection_store import runtime

        # The items of a save core's commit come from the store thread, which the snapshot that shows it wakes.
        # A store that cannot be read gives none either, so the looks get rarer.
        pause = 0.001
        while (points := _snapshot_points(self.root, offered=True)) is None:
            if time.monotonic() >= until:
                return None
            time.sleep(pause)
            pause = min(2 * pause, LONGEST_PAUSE_SECONDS)
        with self.lock:
            if self.reaches == points and self.done == self.next_seq:
                return points
        # On the store thread a commit appends its items within its own turn.
        while not runtime.between_turns(self.root):
            if time.monotonic() >= until:
                return None
            time.sleep(0.001)
        with self.lock:
            target = self.next_seq
            while self.done < target:
                remaining = until - time.monotonic()
                if remaining <= 0 or self.stopping:
                    return None
                self.lock.wait(remaining)
        return points

    def notice_replacement(self) -> None:
        """Wake the saver when the projection file is not the one this process last read or wrote.

        One stat, as each read on the off arm takes. The saver decides, because it is the only
        thread here that writes the file.
        """
        from . import due_state

        if not self.loaded or self.recheck:
            return
        if due_state._file_token(due_state.state_path(self.root)) != self.file_token:
            with self.lock:
                self.recheck = True
                self.lock.notify_all()

    # -- the drainer -------------------------------------------------------------------

    def run(self) -> None:
        for target, name in ((self._drain, "drain"), (self._save, "save")):
            thread = threading.Thread(target=target, name=f"exomem-due-state-{name}", daemon=True)
            self.threads.append(thread)
            thread.start()

    def _drain(self) -> None:
        from . import due_state
        from .foreground_activity import background_scope
        from .governance.principal import library_scope

        with background_scope(self.root), library_scope():
            # Before the load: a file replaced in between reads as replaced, which costs a rebuild.
            self.file_token = due_state._file_token(due_state.state_path(self.root))
            payload = due_state.load(self.root)
            covered, gap = self.check
            with self.lock:
                self.current = self.published = payload
                self.covered = self.reaches = covered
                self.loaded = True
                self.version += 1
                self.lock.notify_all()
            if gap:
                self._mark_lost()
            delay = 0.05
            while True:
                with self.lock:
                    self._let_go()
                    while not self.items and not self._replay_due() and not self.stopping:
                        self.lock.wait()
                        self._let_go()
                    if self.stopping and not self.items and not self._replay_due():
                        return
                try:
                    self._round_served()
                    delay = 0.05
                except Exception:  # noqa: BLE001 -- the snapshot did not open: the items wait
                    log.debug("due-state drainer round did not run", exc_info=True)
                    with self.lock:
                        if self.stopping:
                            return
                        # An append, a stop or the backoff ends the wait.
                        self.lock.wait(delay)
                    # A refusal is cheap and the store hands off in about a second.
                    delay = min(delay * 2, RETRY_SECONDS)

    def _let_go(self) -> None:
        """Drop the kept items once no build needs them. On the drainer, under ``lock``."""
        if not self.keep:
            self.keeping = None

    def _replay_due(self) -> bool:
        return self.handed is not None or self.build is not None

    def _round_served(self) -> None:
        from .collection_store import runtime
        from .governance.principal import owner_local_producer

        def work() -> None:
            with owner_local_producer(self.root, "due_state_projection"):
                self._round()

        # These items are this process's own commits, so a round does not wait for a request to open
        # a writer. With no writer admitted, as after the store released its lease when idle,
        # `queue` lets the read send one empty admission unit to the store thread. The round then
        # reads beside the writer that unit opens, on this thread.
        runtime.read_served(self.root, work, queue=True)

    def _round(self) -> None:
        started = time.monotonic()
        applied = 0
        with self.lock:
            trim = self.trim_to if self.handed is None and self.build is None else 0
            if trim:
                self.trim_to = 0
        if trim and self.keeping:
            # A build that started after these items were taken reads them all, so no replay needs them.
            self.keeping = [item for item in self.keeping if item.seq > trim]

        def open_round() -> bool:
            return applied < ROUND_ITEMS and time.monotonic() - started < ROUND_SECONDS

        while open_round():
            with self.lock:
                if not self.items:
                    break
                item = self.items.popleft()
                if self.keep and self.keeping is None:
                    self.keeping = []
            self._take(item)
            applied += 1
        with self.lock:
            if self.handed is not None:
                self.build, self.handed, self.replayed = self.handed, None, 0
        if self.build is not None:
            payload, points, lost_count, read_to = self.build
            kept = self.keeping or []
            while self.replayed < len(kept) and open_round():
                item = kept[self.replayed]
                self.replayed += 1
                if item.points is not None and points is not None and item.points.before(points):
                    continue
                if item.seq in self.failed:
                    # Its failure marked a lost update after this build began, which rebuilds again.
                    continue
                payload, ok = self._apply(item, payload, read_to)
                applied += 1
                if not ok:
                    self._mark_lost()
            self.build = (payload, points, lost_count, read_to)
            if self.replayed == len(kept):
                self._publish_build(payload, points, lost_count, read_to)
        self._publish()

    def _take(self, item: _Item) -> None:
        if (
            not item.merge
            and item.points is not None
            and self.covered is not None
            and item.points.before(self.covered)
        ):
            # Out of commit order: the payload may hold a later state. A rebuild decides.
            self._mark_lost()
        elif self.current is not None:
            self.current, ok = self._apply(item, self.current, self.read_to)
            if not ok:
                self._mark_lost(failed=item.seq)
        if self.keeping is not None:
            self.keeping.append(item)
        if item.merge or item.points is None:
            # The start check reads the audit log, which shows neither a background job's merge nor
            # an item appended off the store thread. Until a save holds it, the file reads as a lost
            # update, and the next start rebuilds, which recomputes every family a merge refreshes.
            with self.stamp_lock:
                if self.unstamped <= self.saved:
                    _write_covered(self.root, self.pin if self.lost else self.covered, True)
                self.unstamped = item.seq
        if not item.merge and item.points is not None and (
            self.covered is None or self.covered.before(item.points)
        ):
            self.covered = item.points
        with self.lock:
            self.taken = item.seq

    def _apply(self, item: _Item, payload: dict[str, Any], read_to: int) -> tuple[dict[str, Any], bool]:
        scope = _Draining(str(self.root), payload, counts=not item.applied, read_past=item.seq <= read_to)
        token = _DRAINING.set(scope)
        try:
            item.apply()
        except Exception:  # noqa: BLE001 -- a failed apply is a lost update, which a rebuild repairs
            log.warning("due-state delta failed to apply for %s", self.root, exc_info=True)
            with self.lock:
                self.failed_apply = True
            return payload, False
        finally:
            _DRAINING.reset(token)
        item.applied = True
        return (scope.payload if scope.payload is not None else payload), True

    def _mark_lost(self, *, failed: int | None = None, inline: bool = True) -> None:
        with self.lock:
            if failed is not None:
                self.failed.append(failed)
            if not self.lost:
                self.lost, self.pin = True, self.covered
            self.lost_count += 1
        self.request_rebuild(inline=inline)

    def _publish(self) -> None:
        with self.lock:
            if self.current is not self.published:
                self.published = self.current
                self.version += 1
            # A payload that misses an update covers no point until its rebuild publishes.
            self.reaches = None if self.lost else self.covered
            # A reply reads the published payload, so it waits for this point, not for the take.
            self.done = self.taken
            if self.published is not None:
                self.to_save = (self.published, self.pin if self.lost else self.covered, self.lost, self.taken)
            self.lock.notify_all()

    def _publish_build(
        self, payload: dict[str, Any], points: Points | None, lost_count: int, read_to: int
    ) -> None:
        self.current, self.read_to = payload, read_to
        if points is not None and (self.covered is None or self.covered.before(points)):
            self.covered = points
        with self.lock:
            self.build, self.replayed = None, 0
            # Another build that runs still needs every item that it may not hold.
            self.keep = self.building > 0 or self.handed is not None
            if not self.keep:
                self.keeping = None
            self.publishes += 1
            again = self.lost_count != lost_count
            if not again:
                # With the mark goes the payload that lacked the lost update: no reader finds one without the other.
                self.published, self.version = payload, self.version + 1
                self.lost, self.pin = False, None
            elif not self.lost:
                # A newer build cleared the mark. This build may lack any commit after its own points, also one that
                # ``covered`` is already past.
                self.lost, self.pin = True, points
            self.lock.notify_all()
        if again:
            self.request_rebuild()

    # -- the rebuild -------------------------------------------------------------------

    def request_rebuild(self, *, inline: bool = True) -> None:
        """Start the rebuild, unless it runs: then it builds again for a loss that its build does not answer.

        A caller that never waits for it, whatever the mode, says ``inline=False``.
        """
        from . import due_state
        from .request_budget import ReadBudgetExhausted

        with self.lock:
            if self.rebuilding or self.stopping:
                return
            self.rebuilding = self.keep = True
        with due_state._SCHEDULE_LOCK:
            due_state._WARMING.add(str(self.root))
        if inline and _sync() and self._may_wait():
            # The suite asks for background work inline (`due_state._schedule_reconcile`).
            answered = True
            try:
                answered = self._rebuild_requested(wait=60.0)
            except (Exception, ReadBudgetExhausted):  # noqa: BLE001 -- the mark stays; a later read starts it again
                log.warning("due-state rebuild failed for %s", self.root, exc_info=True)
                with self.lock:
                    self.rebuilding = False
            finally:
                if answered:
                    with due_state._SCHEDULE_LOCK:
                        due_state._WARMING.discard(str(self.root))
            if answered:
                return

        def run() -> None:
            from . import foreground_priority
            from .foreground_activity import background_scope
            from .governance.principal import library_scope

            delay = 1.0
            try:
                self._hold_off()
                while not self.stopping:
                    try:
                        # The audit inside gives way to requests between its units only in a bulk pass.
                        with background_scope(self.root), library_scope(), foreground_priority.bulk():
                            answered = self._rebuild_requested(wait=None)
                        if answered:
                            return
                        self._hold_off()
                        delay = 1.0
                        continue
                    except _Refused:
                        # The store's own state, so no fault to report.
                        log.debug("due-state rebuild starts again", exc_info=True)
                    except (Exception, ReadBudgetExhausted):  # noqa: BLE001 -- the mark stays; the rebuild starts again
                        log.warning("due-state rebuild failed for %s", self.root, exc_info=True)
                    # Nothing was handed on. The next try can cost a whole pass, so the wait before it grows.
                    with self.lock:
                        self.lock.wait_for(lambda: self.stopping, delay)
                    delay = min(delay * 2, 60.0)
            except BaseException:
                with self.lock:
                    self.rebuilding = False
                raise
            finally:
                with due_state._SCHEDULE_LOCK:
                    due_state._WARMING.discard(str(self.root))

        try:
            threading.Thread(target=run, name="exomem-due-state-rebuild", daemon=True).start()
        except RuntimeError:
            log.warning("could not start the due-state rebuild for %s", self.root, exc_info=True)
            with due_state._SCHEDULE_LOCK:
                due_state._WARMING.discard(str(self.root))
            with self.lock:
                self.rebuilding = False
                self.keep = self.building > 0 or self._replay_due()
                self.lock.notify_all()

    def _rebuild_requested(self, *, wait: float | None) -> bool:
        """Run one build of the requested rebuild. True ends the rebuild; False when a loss still needs a build."""
        from . import due_state

        with self.lock:
            self.repair_owed = False
        self._rebuild(lambda: due_state._rebuilt(self.root), wait=wait)
        with self.lock:
            # The publish that ended the wait can be another build's, and this one's decides whether a loss is left.
            self.lock.wait_for(lambda: self.stopping or not self._replay_due(), wait)
            self.rebuilding = not self.stopping and (self.lost or self.repair_owed)
            return not self.rebuilding

    def _hold_off(self) -> None:
        """Start a rebuild that a failed apply asked for no sooner than ``FAILED_APPLY_REBUILD_SECONDS``
        after the last such rebuild ended.

        A delta that fails on every apply would otherwise keep rebuilds of the whole projection
        running back to back while saves land. The lost update stays marked while the rebuild
        waits, and the rebuild then reads every commit up to P_r, its point pair, so the wait costs
        staleness that readers are told of, not an update.
        """
        with self.lock:
            while not self.stopping and self.failed_apply and self.failed_rebuild_at is not None:
                remaining = self.failed_rebuild_at + FAILED_APPLY_REBUILD_SECONDS - time.monotonic()
                if remaining <= 0:
                    break
                self.lock.wait(min(remaining, 1.0))

    def _may_wait(self) -> bool:
        """Whether this thread may wait for the drainer: the store thread and the drainer never do."""
        from .collection_store import runtime

        return threading.current_thread() not in self.threads and not runtime.on_store_thread(self.root)

    def rebuild_now(self, build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return self._rebuild(build, wait=60.0 if self._may_wait() else 0.0)
        except _Refused:
            # The caller reports its repair without this one, so the background one takes over.
            with self.lock:
                self.repair_owed = True
            self.request_rebuild()
            raise

    def _build_served(self, build: Callable[[], dict[str, Any]]) -> tuple[Points | None, dict[str, Any]]:
        """Build from slices of the store, so that no borrow and no snapshot of it lasts for the whole build.

        A create, a publication and a takeover wait for every borrow, and an open snapshot keeps the WAL from
        being copied back. So one short read takes P_r, its point pair, and the rows of a pending create. The build
        then reads at or after P_r, each collection in a slice of its own (``runtime.read_slice``), and what it
        read later than P_r is replayed onto the same result. A slice that the store refuses for good makes the
        build incomplete, and an import, an export or a moved collection makes it read a collection where it no
        longer is: both end it as ``_Refused``. A caller that the store already binds builds in that one snapshot.
        """
        from .cli_ops import OpError
        from .collection_store import ownership, runtime
        from .collection_store.connection import CollectionStoreError
        from .collection_store.preview import bound_writer
        from .governance.principal import owner_local_producer

        bound = bound_writer(self.root) is not None
        began: list[bool] = []

        def begin() -> tuple[Points | None, dict[str, dict[str, Any]], frozenset[tuple[Any, ...]]]:
            began.append(True)
            with owner_local_producer(self.root, "due_state_projection"):
                stored = frozenset() if bound else _stored_collections(self.root)
                return _served_points(self.root), _creating(self.root), stored

        try:
            points, creating, before = runtime.read_served(self.root, begin)
        except (CollectionStoreError, OpError) as error:
            if began:
                raise  # the read ran and failed, which the store did not refuse
            raise _Refused from error
        if bound:
            payload = build()
        else:
            whole = runtime.WholePass(lambda: self.stopping)
            try:
                with whole.reading():
                    # One proof of what the store owns, for every slice. It is not proved again at the end: a create
                    # or a changed manifest is in a kept item, and the comparison below finds every other change.
                    with ownership.read_scope(self.root):
                        payload = build()
                    after = runtime.read_served(self.root, lambda: _stored_collections(self.root), queue=True)
            except Exception as error:
                if whole.refused:
                    raise _Refused from error
                raise
            if not before <= after or any(imported for *_paths, imported in after - before):
                raise _Refused("the store owns other collections than when the build began")
        if creating:
            payload = {**payload, "claims": {**creating, **(payload.get("claims") or {})}}
        return points, payload

    def _rebuild(self, build: Callable[[], dict[str, Any]], *, wait: float | None) -> dict[str, Any]:
        with self.lock:
            # Kept from here: an item taken later may have committed after the points below.
            self.keep = True
            if self.building == 0:
                # No other build needs the items taken so far, and this one reads them all.
                self.trim_to = self.taken
            self.building += 1
            lost_count = self.lost_count
            publishes = self.publishes
            answers_failed = self.failed_apply
            if answers_failed:
                # This build reads every commit whose apply failed, so it answers them all. The
                # next rebuild that a failure asks for waits from this one's end.
                self.failed_apply, self.failed_rebuild_at = False, float("inf")
        try:
            points, payload = self._build_served(build)
        except BaseException:
            with self.lock:
                self.building -= 1
                # No replay uses the kept items now: each is applied or marked lost, and the next build reads them all.
                self.keep = self.building > 0 or self._replay_due()
                if answers_failed:
                    # Not answered: the retry rebuilds for these failures without a wait.
                    self.failed_apply, self.failed_rebuild_at = True, None
                self.lock.notify_all()
            raise
        with self.lock:
            self.building -= 1
            if answers_failed:
                self.failed_rebuild_at = time.monotonic()
            self.handed = (payload, points, lost_count, self.next_seq)
            self.lock.notify_all()
            deadline = time.monotonic() + (wait if wait is not None else 1e9)
            while self.publishes == publishes and not self.stopping:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.lock.wait(min(remaining, 1.0))
            # The suite's inline rebuild returns once its build is in the file.
            while _sync() and self.saved < self.taken and self.published is not None and not self.stopping:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.lock.wait(min(remaining, 1.0))
        return payload

    # -- the saver ---------------------------------------------------------------------

    def _save(self) -> None:
        while True:
            with self.lock:
                while not self.stopping and not self.recheck and (
                    self.to_save is None or time.monotonic() < self.save_after
                ):
                    self.lock.wait(
                        None if self.to_save is None else max(0.0, self.save_after - time.monotonic())
                    )
                if self.stopping:
                    # The stop saves the last payload itself.
                    return
                self.recheck = False
                job = None
                if self.to_save is not None and time.monotonic() >= self.save_after:
                    job, self.to_save = self.to_save, None
            if job is not None:
                self._write(job)
            else:
                self._replaced()

    def _replaced(self) -> bool:
        """Whether another process replaced the projection file since this one last read or wrote it.

        That process committed, so its delta may be missing from this payload, and this payload's
        deltas from its file. Either is a lost update: the rebuild reads both from the store. Only
        the saver and the stop call it, so this process's own write never reads as another's. A
        write that lands while this one writes is the last-replace-wins update that ``due_state.save``
        already accepts between two writers.
        """
        from . import due_state

        on_disk = due_state._file_token(due_state.state_path(self.root))
        if on_disk == self.file_token:
            return False
        log.info("due-state projection of %s was replaced by another process; rebuilding", self.root)
        self.file_token = on_disk
        self._mark_lost()
        with self.stamp_lock:
            _write_covered(self.root, self.pin, True)
        return True

    def _write(self, job: tuple[dict[str, Any], Points | None, bool, int]) -> None:
        from . import due_state

        payload, points, is_lost, taken = job
        with self.lock:
            unchanged = payload is self.saved_payload
        if self._replaced():
            # The rebuild that it started publishes a payload, which the next save writes.
            return
        files = None if unchanged else due_state.write_projection(self.root, payload)
        if files is not None:
            self.file_token = files[0]
        with self.stamp_lock:
            # Decided after the file write: an item that the drainer took meanwhile keeps the stamp lost.
            is_lost = is_lost or self.unstamped > taken
            ok = (unchanged or files is not None) and _write_covered(self.root, points, is_lost)
            with self.lock:
                if not ok and self.to_save is None:
                    # The file keeps its covered points; the next save writes this payload.
                    self.to_save = job
                elif ok:
                    self.saved = max(self.saved, taken)
                    self.saved_payload = payload
                self.save_after = time.monotonic() + _save_interval()
                self.lock.notify_all()

    # -- the stop ----------------------------------------------------------------------

    def stop(self, points: Points | None) -> None:
        deadline = time.monotonic() + STOP_SECONDS
        with self.lock:
            while (self.items or self._replay_due()) and time.monotonic() < deadline:
                self.lock.wait(min(0.1, max(0.0, deadline - time.monotonic())))
            drained = not self.items
            self.stopping = True
            self.lock.notify_all()
        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(STOP_SECONDS)
        with self.lock:
            if self.published is None:
                return
            stamp = self.pin if self.lost else (points if drained and points is not None else self.covered)
            is_lost = self.lost or not drained or self.unstamped > self.saved
            job = (self.published, stamp, self.lost or not drained, self.taken)
            unsaved = self.to_save is not None or self.saved < self.taken
        if unsaved:
            self._write(job)
        elif not self._replaced():
            # The file holds every item: only the stamp moves, to the store's points at the stop.
            with self.stamp_lock:
                _write_covered(self.root, stamp, is_lost)
