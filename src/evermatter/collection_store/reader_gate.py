"""One reader gate per store: the slots that every snapshot reader of the store passes (design D6, D7).

A read of the store's last commit opens a WAL snapshot and may hold up to the Records temporary allowance in
memory, so the store admits a bounded number at once. Store reads (an owner's Records query) wait for a slot in
FIFO order and never hold more than half of them for one client. The short internal readers (recall, page
citations, field admission, reference reports) draw on the same slots plus a reserve that store reads never
take, so a burst of store reads cannot refuse a recall. Title lookup is a store read: it runs inside one.

A read holds exactly one slot from admission to release. Every reader it opens inside, and every internal reader
that runs inside it, reuses that slot (``current``), so an outer read never waits for a slot that only another
outer read can free.

The gate closes only while the store thread attempts the truncating WAL copy, or while a writer
takeover's settlement installs the vault replica over the store file (``closed_for_copy``): an open
snapshot keeps the WAL from resetting and the file from being replaced. The two can overlap, so the
gate counts its closures and reopens when the last one ends. A store read that meets the
closed gate waits for it to reopen, up to the read's own deadline. A short internal reader waits for
it too (``take_reserve(until=...)``), up to the drain bound plus ``COPY_WAIT_SECONDS``, because the
closure is short and refusing it would turn every closing into a burst of refusals; it still never
waits for a slot. An installation can outlast that wait: the reader then gets no slot.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .. import read_gate
from . import connection

_GATES_GUARD = threading.Lock()
_GATES: dict[Path, ReaderGate] = {}
_HELD: ContextVar[ReadSlot | None] = ContextVar("collection_store_read_slot", default=None)


def default_lifetime() -> float:
    """Seconds that a store read may hold its slot, the Records deadline's wall bound (design D6)."""
    from ..query_engine import runtime

    return runtime.wall_backstop_ms() / 1000


#: Seconds past the drain bound that a closed gate is expected to stay closed for the copy itself. A reader that
#: waits for the gate stops waiting here at the latest, so a copy that overruns refuses it as busy, not holds it.
COPY_WAIT_SECONDS = 1.0
#: How often a closure looks again for the door's windows, which end without notifying the gate.
DOOR_POLL_SECONDS = 0.05


def request_client() -> tuple:
    """Who a request counts as, for the limits that one client cannot exceed on a store's workers and readers."""
    from ..governance.principal import effective_principal

    who = effective_principal()
    return (who.issuer_family, who.audience_id, who.client_binding)


class ReadSlot:
    """One admitted reader of a store. Release it once; a second release does nothing."""

    __slots__ = ("gate", "client", "store_read", "released")

    def __init__(self, gate: ReaderGate, client: tuple | None, store_read: bool) -> None:
        self.gate, self.client, self.store_read, self.released = gate, client, store_read, False

    def release(self) -> None:
        self.gate._release(self)

    def __enter__(self) -> ReadSlot:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.release()


class _Waiter:
    __slots__ = ("client",)

    def __init__(self, client: tuple | None) -> None:
        self.client = client


class ReaderGate:
    def __init__(self, slots: int, reserve: int) -> None:
        self.slots, self.reserve = max(1, slots), max(0, reserve)
        self._condition = threading.Condition()
        self._copies = 0
        self._truncating = False
        self._held: list[ReadSlot] = []
        self._waiting: deque[_Waiter] = deque()
        # The closures in force, oldest first: each one's refusal, what a store read raises when its wait ends at
        # the gate, and its bound, the instant past which a waiting internal reader gives up. The gate reopens
        # when the last one ends, and the oldest one still open answers for it.
        self._closures: list[tuple[object, float]] = []
        # The read door's leases. Its windows run in its own process, under its own slot accounting, so they take
        # no slot here; a closure waits for them through the gate's lock file (``read_gate``).
        self._leases: set[DoorLease] = set()

    @property
    def _closed(self) -> bool:
        return bool(self._closures)

    @property
    def _refusal(self):
        return self._closures[0][0] if self._closures else None

    @property
    def _reopen_by(self) -> float:
        return self._closures[0][1] if self._closures else 0.0

    @property
    def per_client(self) -> int:
        """Store-read slots one client may hold at once: half of them, and at least one."""
        return max(1, self.slots // 2)

    def _store_reads(self, client=None, *, everyone=True) -> int:
        return sum(1 for slot in self._held if slot.store_read and (everyone or slot.client == client))

    def _eligible(self, waiter: _Waiter) -> bool:
        return (not self._closed and len(self._held) < self.slots + self.reserve
                and self._store_reads() < self.slots
                and self._store_reads(waiter.client, everyone=False) < self.per_client)

    def take_store_read(self, *, client: tuple | None, until: float) -> ReadSlot | None:
        """A slot for a store read, waiting in FIFO order until ``until`` (a ``time.monotonic`` instant).

        None when none was free by then, or the gate stayed closed: the caller answers busy, never queues.
        A gate closed with a ``refusal`` raises it instead, so the read names what closed the gate.
        A waiter whose own client already holds its share does not hold up the ones behind it.
        """
        waiter = _Waiter(client)
        with self._condition:
            self._waiting.append(waiter)
            try:
                while True:
                    next_in_line = self._eligible(waiter) and next(w for w in self._waiting if self._eligible(w)) is waiter
                    if (left := until - time.monotonic()) <= 0:
                        if self._closed and self._refusal is not None:
                            raise self._refusal()
                        return None
                    if next_in_line:
                        slot = ReadSlot(self, client, True)
                        self._held.append(slot)
                        return slot
                    self._condition.wait(left)
            finally:
                self._waiting.remove(waiter)
                self._condition.notify_all()

    def take_reserve(self, *, leave_free: int = 0, until: float | None = None) -> ReadSlot | None:
        """A slot for a short internal reader, or None: it never waits for a slot.

        It may take any free slot while ``leave_free`` slots remain after it, the reserve included: the whole of
        ``slots + reserve`` for a caller that leaves none free, less ``leave_free`` for one that does. A
        closed gate is the one wait: with ``until`` (a ``time.monotonic`` instant, the caller's deadline) the
        reader waits for the gate to reopen, up to the copy's own bound, then takes a free slot at once or None.
        """
        with self._condition:
            if until is not None:
                while self._closed and (left := min(until, self._reopen_by) - time.monotonic()) > 0:
                    self._condition.wait(left)
                if time.monotonic() >= until:
                    return None
            if self._closed or len(self._held) >= self.slots + self.reserve - leave_free:
                return None
            slot = ReadSlot(self, None, False)
            self._held.append(slot)
            return slot

    def _release(self, slot: ReadSlot) -> None:
        with self._condition:
            if slot.released:
                return
            slot.released = True
            self._held.remove(slot)
            self._condition.notify_all()

    @contextmanager
    def collection_copy(self, check) -> Iterator[None]:
        """Register before pinning the WAL. Only a truncation that already won the turn can delay a copy."""
        while True:
            with self._condition:
                if not self._truncating:
                    self._copies += 1
                    break
                self._condition.wait(COPY_WAIT_SECONDS)
            check()
        try:
            yield
        finally:
            with self._condition:
                self._copies -= 1

    @contextmanager
    def checkpoint(self, *, due: bool, refusal, door: read_gate.Transition = read_gate.NO_DOOR) -> Iterator[bool]:
        """Decide whether to truncate atomically with copy entry. A passive checkpoint leaves the gate open."""
        with self._condition:
            truncate = due and not self._copies and not self._truncating
            if truncate:
                self._truncating = True
        if not truncate:
            yield False
            return
        try:
            with self.closed_for_copy(default_lifetime(), refusal=refusal, door=door):
                yield True
        finally:
            with self._condition:
                self._truncating = False
                self._condition.notify_all()

    @contextmanager
    def closed_for_copy(
        self, max_wait: float, *, refusal=None, door: read_gate.Transition = read_gate.NO_DOOR
    ) -> Iterator[bool]:
        """Close the gate to new snapshots and wait for the open ones, for one truncating copy of
        the WAL or one installation of the vault replica.

        Yields whether every snapshot ended within ``max_wait`` seconds. The copy runs either way, as it
        would have, and leaves the frames that a snapshot still holds. ``refusal`` makes the error that a
        store read raises when its deadline ends at the gate.

        Closures can overlap: an adoption can settle on a request thread while the store thread copies the
        WAL. The gate keeps each one's refusal and bound, and reopens when the last one ends. The oldest
        closure still open answers for the gate, so a reader at it never hears of a closure that has ended.

        ``door`` is the closure's transition on the read door's gate, which waits for the door's windows within
        this same bound and never changes the result: whether this process's own snapshots ended.
        """
        until = time.monotonic() + max_wait
        closure = (refusal, until + COPY_WAIT_SECONDS)
        try:
            door.begin(until)
            with self._condition:
                self._closures.append(closure)
                while (self._held or not door.ready()) and (left := until - time.monotonic()) > 0:
                    self._condition.wait(min(DOOR_POLL_SECONDS, left))
                drained = not self._held
            try:
                door.bump()
                yield drained
            finally:
                with self._condition:
                    self._closures.remove(closure)
                    self._condition.notify_all()
        finally:
            door.end()

    def lease(self, lease: read_gate.Lease, store_path: Path) -> DoorLease:
        """Record the read door's lease of ``lease.slots`` readers of this store, until its holder ends it."""
        granted = DoorLease(self, lease, store_path)
        with self._condition:
            self._leases.add(granted)
        return granted

    def leased_slots(self) -> int:
        """The slots that the read door's live leases hold; they take none of this gate's own."""
        with self._condition:
            return sum(granted.lease.slots for granted in self._leases if granted.lease.live())

    def open_slots(self) -> int:
        with self._condition:
            return len(self._held)


class DoorLease:
    """The worker's side of a door's lease. The socket handler reports the door's oldest window and ends it."""

    def __init__(self, gate: ReaderGate, lease: read_gate.Lease, store_path: Path) -> None:
        self.gate, self.lease, self._path = gate, lease, Path(store_path)

    def report(self, oldest_window: float | None) -> None:
        """Show the door's oldest open window, a ``time.monotonic`` start, among the store's read pins."""
        connection.report_pin(self, self._path, oldest_window, "read door")

    def end(self) -> None:
        """The door's socket ended: its lease and its pin go with it."""
        with self.gate._condition:
            self.gate._leases.discard(self)
        self.report(None)


def gate_for(store_path: Path | str) -> ReaderGate:
    """The one gate of the store at ``store_path``, sized by the runtime resource policy when first asked."""
    from .. import runtime_resources

    target = Path(store_path).resolve()
    with _GATES_GUARD:
        gate = _GATES.get(target)
        if gate is None:
            policy = runtime_resources.resolve_policy()
            gate = _GATES[target] = ReaderGate(policy.store_read_slots, policy.store_read_reserve)
        return gate


def current() -> ReadSlot | None:
    """The slot of the store read that this context runs inside, while it still holds it."""
    slot = _HELD.get()
    return None if slot is None or slot.released else slot


@contextmanager
def holding(slot: ReadSlot) -> Iterator[ReadSlot]:
    """Make ``slot`` the one that every reader opened inside the block reuses."""
    token = _HELD.set(slot)
    try:
        yield slot
    finally:
        _HELD.reset(token)
