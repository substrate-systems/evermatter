"""The artifact broker's caption-supplier route (`transcribe-youtube-links-on-cloud`).

A verified gateway grant starts one bounded job for one cell, billing account and canonical item.
The job reads confirmed public pages from the shared cache first. Each paid call reserves its
largest charge in the durable ledger once the connection is up and before the request leaves
(`supplier_transport`). It then settles the charge that the reply's receipt confirms. A reply
without a receipt and a request whose reply is lost keep their reservation. The route never
repeats a paid call.

The platform's settings file names the enabled cells and every limit. This module holds no default
for any of them: a missing or invalid file closes the route, and the cell saves the link alone.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, fields
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from . import acquisition_policy as policy
from .supplier_adapter import AnswerState, SupplierAdapter, SupplierAnswer, bounded
from .supplier_credit_ledger import (
    CreditLedgerUnavailable,
    CreditReservation,
    CreditUsage,
    SupplierCreditLedger,
)
from .supplier_public_cache import (
    CacheKey,
    CachePage,
    NoticeFence,
    PublicCacheUnavailable,
    PublicProof,
    SupplierPublicCache,
)
from .supplier_transport import SupplierResponse, SupplierTransport, SupplierTransportError

#: The pack route whose rows this broker serves. `ingest-media-links` declares it. Until a row
#: names it with its hosted column on, the broker opens the route for no link.
SUPPLIER_ROUTE = "media-text"
_MAX_COUNT = (1 << 63) - 1


class SupplierSettingsError(ValueError):
    """The settings document is incomplete or malformed, so the route stays closed."""


def _count(value: object, *, minimum: int = 1) -> int:
    if type(value) is not int or not minimum <= value <= _MAX_COUNT:
        raise SupplierSettingsError(f"each limit is a whole number of at least {minimum}")
    return value


@dataclass(frozen=True, slots=True)
class PartTerms:
    #: The most that one call for this part can cost under the supplier's price list.
    credits: int
    #: The largest reply the broker reads for one call.
    max_bytes: int

    @classmethod
    def parse(cls, value: object) -> PartTerms:
        if not isinstance(value, dict) or set(value) != {field.name for field in fields(cls)}:
            raise SupplierSettingsError("each part names its credits and max_bytes")
        return cls(_count(value["credits"]), _count(value["max_bytes"]))


def _table(value: object, entry: Callable[[object], object]) -> Mapping:
    if not isinstance(value, dict) or not all(isinstance(key, str) and key for key in value):
        raise SupplierSettingsError("a settings table maps names to entries")
    return MappingProxyType({key: entry(item) for key, item in value.items()})


@dataclass(frozen=True, slots=True)
class SupplierSettings:
    """The platform's eligibility, allowance and capacity settings for the supplier route."""

    #: The enabled cells. The shipped list is empty.
    cells: frozenset[str]
    #: Each billing plan's monthly credit allowance, shared by every cell of one account.
    plan_monthly_credits: Mapping[str, int]
    fleet_monthly_credits: int
    #: The supplier balance that paid calls may not cross.
    balance_floor_credits: int
    #: The most that the paid calls of one job may reserve together.
    request_ceiling_credits: int
    #: The price and reply bound of each part the adapter reads.
    parts: Mapping[str, PartTerms]
    balance_max_bytes: int
    #: The bound on a supplier cursor, receipt or reason token.
    max_token_bytes: int
    #: Supplier jobs that run at once, jobs that may wait for one, and one cell's share of both.
    workers: int
    waiters: int
    per_cell: int

    @classmethod
    def parse(cls, document: object) -> SupplierSettings:
        if not isinstance(document, dict) or set(document) != {field.name for field in fields(cls)}:
            raise SupplierSettingsError("the supplier settings name exactly their documented fields")
        cells = document["cells"]
        if not isinstance(cells, list) or not all(isinstance(cell, str) and cell for cell in cells):
            raise SupplierSettingsError("cells lists cell IDs")
        return cls(
            cells=frozenset(cells),
            plan_monthly_credits=_table(document["plan_monthly_credits"], lambda value: _count(value, minimum=0)),
            fleet_monthly_credits=_count(document["fleet_monthly_credits"], minimum=0),
            balance_floor_credits=_count(document["balance_floor_credits"], minimum=0),
            request_ceiling_credits=_count(document["request_ceiling_credits"]),
            parts=_table(document["parts"], PartTerms.parse),
            balance_max_bytes=_count(document["balance_max_bytes"]),
            max_token_bytes=_count(document["max_token_bytes"]),
            workers=_count(document["workers"]),
            waiters=_count(document["waiters"], minimum=0),
            per_cell=_count(document["per_cell"]),
        )


class SupplierSettingsFile:
    """The mounted settings document, read again whenever it changes.

    A ConfigMap update replaces the file, so removing a cell stops its paid calls without a
    restart. A missing, unreadable or invalid document closes the route. No last good copy is kept.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._seen: tuple[int, int, int] | None = None
        self._settings: SupplierSettings | None = None

    def current(self) -> SupplierSettings | None:
        try:
            stat = self._path.stat()
        except OSError:
            return None
        seen = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if seen != self._seen:
                try:
                    self._settings = SupplierSettings.parse(json.loads(self._path.read_bytes()))
                except (OSError, ValueError):
                    self._settings = None
                self._seen = seen
            return self._settings


@dataclass(frozen=True, slots=True)
class PartRead:
    """One granted part: the pages the job may read and, for a reply thread, its ID."""

    part: str
    pages: int = 1
    thread: str | None = None

    def __post_init__(self) -> None:
        if not self.part or type(self.pages) is not int or self.pages < 1 or self.thread == "":
            raise ValueError("a granted read names a part, at least one page and a nonempty thread")


@dataclass(frozen=True, slots=True)
class SupplierGrant:
    """What a verified gateway grant binds. Build it from a checked grant, never from caller fields."""

    #: The single-use grant ID. Paid operation IDs derive from it, so a replay cannot spend twice.
    grant_id: str
    cell: str
    account: str
    plan: str
    #: The canonical address of one video.
    item: str
    reads: tuple[PartRead, ...]
    #: The job's `time.monotonic()` deadline.
    deadline: float

    def __post_init__(self) -> None:
        if not all((self.grant_id, self.cell, self.account, self.plan, self.item, self.reads)):
            raise ValueError("a supplier grant binds a grant ID, cell, account, plan, item and reads")


@dataclass(frozen=True, slots=True)
class PartOutcome:
    part: str
    thread: str | None
    state: AnswerState
    #: Why the part is missing or stopped short. A limit stop reads `page_limit`.
    reason: str | None
    #: Each page keeps the time the supplier returned it, also when the cache served it.
    pages: tuple[CachePage, ...]
    #: True when the supplier reported no further page.
    complete: bool
    #: The account's usage and reset date when its allowance refused the call.
    usage: CreditUsage | None = None


@dataclass(frozen=True, slots=True)
class SupplierJob:
    supplier: str
    #: Why the route served nothing (`unconfigured`, `disabled` or `busy`). The cell keeps the link.
    closed: str | None
    outcomes: tuple[PartOutcome, ...] = ()


class _Admission:
    """Supplier jobs and their waiters, bounded for the fleet and for each cell, apart from origin fetches."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._running = 0
        self._waiting = 0
        self._cells: dict[str, int] = {}

    def enter(self, cell: str, settings: SupplierSettings, deadline: float) -> bool:
        with self._changed:
            if self._cells.get(cell, 0) >= settings.per_cell:
                return False
            if self._running >= settings.workers and self._waiting >= settings.waiters:
                return False
            self._cells[cell] = self._cells.get(cell, 0) + 1
            self._waiting += 1
            try:
                started = self._changed.wait_for(
                    lambda: self._running < settings.workers, timeout=max(0.0, deadline - time.monotonic()))
            finally:
                self._waiting -= 1
            if not started:
                self._forget(cell)
                return False
            self._running += 1
            return True

    def leave(self, cell: str) -> None:
        with self._changed:
            self._running -= 1
            self._forget(cell)
            self._changed.notify_all()

    def _forget(self, cell: str) -> None:
        left = self._cells[cell] - 1
        if left:
            self._cells[cell] = left
        else:
            del self._cells[cell]


class _Dispatch:
    """Paid calls between their reservation and their settlement, so a reconciliation can drain them.

    A caller that stops waiting for its reply leaves too. Its socket worker may still run, but no
    settlement follows, so the reservation stays and every later bound subtracts it.
    """

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._paused = False
        self._in_flight = 0

    def enter(self) -> bool:
        with self._changed:
            if self._paused:
                return False
            self._in_flight += 1
            return True

    def leave(self) -> None:
        with self._changed:
            self._in_flight -= 1
            self._changed.notify_all()

    @contextmanager
    def paused(self, deadline: float) -> Iterator[bool]:
        """Hold new paid calls and yield whether every call in flight settled before `deadline`."""
        with self._changed:
            owner = not self._paused
            self._paused = True
            drained = owner and self._changed.wait_for(
                lambda: self._in_flight == 0, timeout=max(0.0, deadline - time.monotonic()))
        try:
            yield drained
        finally:
            if owner:
                with self._changed:
                    self._paused = False


@dataclass
class _Job:
    grant: SupplierGrant
    settings: SupplierSettings
    fence: NoticeFence | None
    spent: int = 0
    calls: int = 0
    #: Set by any paid call that returned no answer. The job then makes no further paid call.
    stop: str | None = None


def _hosted_row_on(item: str) -> bool:
    """Whether the pack row for the item's host sends it to the supplier on a consumer Cloud cell."""
    try:
        host = urlsplit(item).hostname or ""
    except ValueError:
        return False
    row = policy.host_row(host)
    return row is not None and row.route == SUPPLIER_ROUTE and row.state("hosted") == "on"


class SupplierRoute:
    """The supplier half of the artifact broker. One instance owns its ledger's dispatch."""

    def __init__(
        self, *, settings: SupplierSettingsFile, ledger: SupplierCreditLedger, cache: SupplierPublicCache | None,
        transport: SupplierTransport, adapter: SupplierAdapter, supplier: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._ledger = ledger
        self._cache = cache
        self._transport = transport
        self._adapter = adapter
        self._supplier = supplier
        self._clock = clock
        self._admission = _Admission()
        self._dispatch = _Dispatch()

    def serve(self, grant: SupplierGrant) -> SupplierJob:
        settings = self._settings.current()
        if settings is None:
            return SupplierJob(self._supplier, "unconfigured")
        if grant.cell not in settings.cells or not _hosted_row_on(grant.item):
            return SupplierJob(self._supplier, "disabled")
        if grant.plan not in settings.plan_monthly_credits:
            return SupplierJob(self._supplier, "unconfigured")
        if not self._admission.enter(grant.cell, settings, grant.deadline):
            return SupplierJob(self._supplier, "busy")
        try:
            job = _Job(grant, settings, self._snapshot(grant.item))
            return SupplierJob(self._supplier, None, tuple(self._read(job, read) for read in grant.reads))
        finally:
            self._admission.leave(grant.cell)

    def reconcile_balance(self, *, deadline: float) -> bool:
        """Pause paid calls, drain those in flight and bound the balance from the supplier's own report.

        Run it before the first paid call on a new ledger and to raise the bound. Replies can only
        lower it. False means the bound stays as it was.
        """
        settings = self._settings.current()
        if settings is None:
            return False
        with self._dispatch.paused(deadline) as drained:
            if not drained:
                return False
            request = self._adapter.balance_request()
            try:
                # Assumes the supplier does not charge for a balance read; activation verifies that contract.
                response = self._transport.get(
                    request.endpoint, request.query, deadline=deadline, max_bytes=settings.balance_max_bytes,
                    before_dispatch=lambda: True)
                balance = self._adapter.balance(response)
                if type(balance) is not int or not 0 <= balance <= _MAX_COUNT:
                    return False
                self._ledger.reconcile_balance(balance)
            except (SupplierTransportError, CreditLedgerUnavailable, ValueError):
                return False
            return True

    # ----- one part

    def _read(self, job: _Job, read: PartRead) -> PartOutcome:
        part, thread = read.part, read.thread
        pages: list[CachePage] = []
        cursor: str | None = None
        for _ in range(read.pages):
            # The key carries the thread, so a cursor stored for another thread is never selected.
            key = CacheKey(self._supplier, job.grant.item, part, thread, cursor)
            page = self._cached(key)
            if page is None:
                answer, reason, usage = self._paid(job, read, cursor)
                if answer is None or answer.state != "present":
                    if pages:
                        stopped = reason if answer is None else (answer.reason or answer.state)
                        return PartOutcome(part, thread, "present", stopped, tuple(pages), False, usage)
                    if answer is not None and answer.state == "unavailable":
                        return PartOutcome(part, thread, "unavailable", None, (), True)
                    return PartOutcome(
                        part, thread, "failed", reason if answer is None else answer.reason, (), False, usage)
                page = CachePage(answer.payload, self._clock(), answer.next_cursor)
                self._publish(key, page, answer.public_until, job.fence)
            pages.append(page)
            cursor = page.next_cursor
            if cursor is None:
                return PartOutcome(part, thread, "present", None, tuple(pages), True)
        return PartOutcome(part, thread, "present", "page_limit", tuple(pages), False)

    def _paid(
        self, job: _Job, read: PartRead, cursor: str | None,
    ) -> tuple[SupplierAnswer | None, str | None, CreditUsage | None]:
        if job.stop is not None:
            return None, job.stop, None
        terms = job.settings.parts.get(read.part)
        if terms is None:
            return None, "unconfigured", None
        if job.spent + terms.credits > job.settings.request_ceiling_credits:
            return None, "request_ceiling", None
        job.spent += terms.credits
        operation_id = f"{job.grant.grant_id}/{job.calls}"
        job.calls += 1
        answer, reason, usage = self._call(job, read, cursor, terms, operation_id)
        if answer is None:
            job.stop = reason
        return answer, reason, usage

    def _call(
        self, job: _Job, read: PartRead, cursor: str | None, terms: PartTerms, operation_id: str,
    ) -> tuple[SupplierAnswer | None, str | None, CreditUsage | None]:
        grant, settings = job.grant, job.settings
        request = self._adapter.request(read.part, grant.item, thread=read.thread, cursor=cursor)
        held = False
        refusal: str | None = None
        reservation: CreditReservation | None = None

        def reserve() -> bool:
            nonlocal held, refusal, reservation
            if not self._dispatch.enter():
                refusal = "busy"
                return False
            held = True
            reservation = self._ledger.reserve(
                grant.account, operation_id, maximum_charge=terms.credits,
                account_cap=settings.plan_monthly_credits[grant.plan], fleet_cap=settings.fleet_monthly_credits,
                balance_floor=settings.balance_floor_credits, now=self._clock(),
            )
            if reservation.state != "reserved":
                refusal = reservation.state
                return False
            return True

        try:
            response = self._transport.get(
                request.endpoint, request.query, deadline=grant.deadline, max_bytes=terms.max_bytes,
                before_dispatch=reserve)
        except SupplierTransportError as error:
            if refusal is not None:
                return None, refusal, reservation.usage if reservation is not None else None
            if reservation is None:
                return None, "unreachable", None
            if not error.dispatched:
                self._release(operation_id)
                return None, "unreachable", None
            # The supplier may have charged for the request: keep the reservation until proof settles it.
            return None, "no_response", None
        except CreditLedgerUnavailable:
            return None, "ledger_unavailable", None
        except ValueError:
            # The adapter named no origin path, or a replayed operation ID names other charge terms.
            return None, "invalid_request", None
        else:
            return self._settle(operation_id, read.part, response, terms, settings), None, None
        finally:
            if held:
                self._dispatch.leave()

    def _settle(
        self, operation_id: str, part: str, response: SupplierResponse, terms: PartTerms,
        settings: SupplierSettings,
    ) -> SupplierAnswer | None:
        answer = bounded(
            self._adapter.answer(part, response), max_bytes=terms.max_bytes,
            max_token_bytes=settings.max_token_bytes)
        if answer is None:
            # Nothing in the reply proves its charge, so the reservation stays.
            return SupplierAnswer("failed", reason="invalid_response")
        try:
            if answer.charge is not None:
                try:
                    self._ledger.settle(operation_id, charged=answer.charge, receipt_id=answer.receipt)
                except ValueError:
                    # A charge above the reservation means the price list understates the call.
                    # Paid calls stop until a drained reconciliation proves the balance again.
                    self._ledger.lower_balance(None)
            if answer.balance is not None:
                self._ledger.lower_balance(answer.balance)
        except CreditLedgerUnavailable:
            pass  # An unsettled reservation overstates the spend and never understates it.
        return answer

    def _release(self, operation_id: str) -> None:
        """Release a reservation whose request never left the broker."""
        try:
            self._ledger.settle(operation_id, charged=0)
        except CreditLedgerUnavailable:
            pass

    # ----- the public cache

    def _snapshot(self, item: str) -> NoticeFence | None:
        if self._cache is None:
            return None
        try:
            return self._cache.snapshot(item)
        except PublicCacheUnavailable:
            return None

    def _cached(self, key: CacheKey) -> CachePage | None:
        if self._cache is None:
            return None
        try:
            hit = self._cache.get(key, now=self._clock())
        except PublicCacheUnavailable:
            return None
        return None if hit is None else hit.page

    def _publish(self, key: CacheKey, page: CachePage, public_until: float | None, fence: NoticeFence | None) -> None:
        """Share a page only with positive public proof and the notice fence captured at admission."""
        if self._cache is None or fence is None or public_until is None:
            return
        proof = PublicProof(key, page, page.acquired_at, public_until)
        try:
            self._cache.put(key, page, proof=proof, fence=fence, now=self._clock())
        except PublicCacheUnavailable:
            pass
