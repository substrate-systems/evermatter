"""One paid read of a public page, within the limits of `read-public-pages-through-one-door` (D6).

A personal server and the artifact broker use the same `PageReader`. The caller checks the read and its options against
the reviewed file, reads the supplier key from its environment, and passes an opaque key for the account.

What a read costs the account, by how it ends:

- refused before the request, or the request never left: nothing;
- the reply states its charge, of 0 or more: that charge. Above the price, the read also closes for everyone;
- the reply is lost, unreadable or states no charge, or the process stops in between: the price.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from . import public_page_reads
from .supplier_credit_ledger import CreditLedgerUnavailable, Reservation, SupplierCreditLedger
from .supplier_transport import SupplierResponse, SupplierTransport, SupplierTransportError

_log = logging.getLogger(__name__)

#: Every way in which a read ends without a page, and what the person is told. No text names the supplier, its host, the
#: key or the balance, and nothing that the supplier wrote is passed on.
REFUSALS: Mapping[str, str] = MappingProxyType({
    # Nothing was sent.
    "price": "This read costs {price} credits. A read that costs more than {most} is closed.",
    "brake": "Wait {seconds} seconds.",
    "allowance": "You have used {used} of {allowance} reads this month.",
    "day": "Reading public pages is paused until tomorrow.",
    "read_closed": "This read is closed, because it cost more than its price. Other reads still work.",
    "read_closed_for_month": "This read is closed until next month, because it cost more than its price. Other reads still work.",
    "invalid": "An option holds characters that cannot be sent. Nothing was counted.",
    "unreachable": "The page could not be asked for. Nothing was counted. Try again in a moment.",
    # The balance is at its floor or unknown, the ledger fails, or the supplier refuses the key or the account. The log
    # and `operator_state` tell the operator which.
    "paused": "Reading public pages is paused.",
    # The request left.
    "failed": "The page could not be read.",
    "lost": "The reply was lost. It counts as a read.",
    # On Cloud, the cell's connection to the broker broke before the answer, for example at a restart of the broker.
    "broken_off": "The reply was lost. It may count as a read. Try again in a moment.",
})


class PageReadRefused(Exception):
    """No page. `name` is a key of `REFUSALS`, and the message is what the person is told."""

    def __init__(
        self, name: str, *, counted: int = 0, status: int | None = None, options: tuple[str, ...] = (),
        no_page: bool = False, **facts: int,
    ) -> None:
        super().__init__(REFUSALS[name].format(**facts))
        self.name = name
        #: The credits that the account pays for it.
        self.counted = counted
        #: The HTTP status of `failed`, and of a `paused` that the supplier caused: it refused the key or the account.
        self.status = status
        #: For `failed`: the options of the read that the supplier's message mentions, and whether that message says that
        #: the page is private, removed or missing.
        self.options = options
        self.no_page = no_page


@dataclass(frozen=True, slots=True)
class Supplier:
    """What the reviewed file says about the supplier itself. No code names one."""

    origin: str
    key_header: str
    #: The top-level field of each reply that states its charge.
    charge_field: str
    #: The path of the free read of the balance, and the top-level field of its reply.
    balance_read: str
    balance_field: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """The settings of D6, for Cloud. `Limits.personal` changes the three that need an operator."""

    #: The allowance of one account for a UTC month.
    month_credits: int = 500
    burst_reads: int = 30
    reads_a_minute: int = 10
    #: The most that one read may cost.
    read_credits: int = 1
    #: The ceiling of all accounts for a UTC day: the larger of `day_credits` and `day_credits_an_account` for each of
    #: `accounts`, the number of accounts that have the tool. None is no ceiling.
    day_credits: int | None = 2_000
    day_credits_an_account: int = 50
    accounts: int = 0
    #: Reads stop before the supplier's balance falls below this. None is no floor, and no balance is needed.
    balance_floor: int | None = 500
    balance_seconds: int = 3_600
    #: A read that cost more than its price opens again with the next UTC month. Without it, only an operator opens it.
    closed_for_month: bool = False
    #: The operator is warned when the balance above the floor covers less than `warn_days` at the rate of the last
    #: `rate_days`, and told what to buy for the next `buy_days`.
    rate_days: int = 7
    warn_days: int = 14
    buy_days: int = 60
    #: The time to reach the supplier, then the time for its reply, and the largest reply.
    send_seconds: int = 10
    reply_seconds: int = 45
    reply_bytes: int = 8 * 1024 * 1024

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name == "closed_for_month":
                continue
            if value is None and field.name in ("day_credits", "balance_floor"):
                continue
            if type(value) is not int or value < 0:
                raise ValueError(f"{field.name} must be a whole number of at least 0")
        for name in ("burst_reads", "reads_a_minute", "rate_days", "send_seconds", "reply_seconds", "reply_bytes"):
            if getattr(self, name) == 0:
                raise ValueError(f"{name} must be at least 1")

    @classmethod
    def personal(cls, **changes: int) -> Limits:
        return cls(day_credits=None, balance_floor=None, closed_for_month=True, **changes)

    @property
    def day_ceiling(self) -> int | None:
        return None if self.day_credits is None else max(self.day_credits, self.day_credits_an_account * self.accounts)


@dataclass(frozen=True, slots=True)
class PageReply:
    """The supplier's JSON object as it came, with the fields of its envelope. Those are not for the person."""

    body: bytes
    #: The credits that the account pays for it: the stated charge, or the price when the reply states none.
    counted: int
    #: What the account used this month, of its allowance.
    used: int
    allowance: int


@dataclass(frozen=True, slots=True)
class OperatorState:
    """For the operator alone, never for the person. The balance is a lower bound, and None before the first report."""

    #: `low` when the balance covers too few days, `floor` when reads are paused by it, `unknown` when they are paused
    #: because no report has arrived.
    alert: Literal["low", "floor", "unknown"] | None
    balance: int | None
    #: When the supplier last reported the balance, in seconds since the epoch.
    balance_taken_at: float | None
    credits_a_day: float | None
    #: The credits to buy so that the next `buy_days` pass above the floor.
    buy: int | None
    #: Each read that closed because a reply stated more than its price, with that charge.
    closed_reads: Mapping[str, int]
    #: The status with which the supplier refuses the key (401) or the account (402), until it answers again.
    refused: int | None = None


class _Brake:
    """`burst_reads` at once for each account, then `reads_a_minute`. A restart starts it anew."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: When each account may again do a whole burst. An account that rested that long is dropped.
        self._rested_at: dict[str, float] = {}

    def take(self, account: str, limits: Limits, now: float) -> int:
        """Count one read and return 0, or count nothing and return the seconds to wait."""
        step = 60 / limits.reads_a_minute
        with self._lock:
            self._rested_at = {key: at for key, at in self._rested_at.items() if at > now}
            rested_at = self._rested_at.get(account, now)
            wait = rested_at - now - (limits.burst_reads - 1) * step
            if wait > 0:
                return math.ceil(wait)
            self._rested_at[account] = rested_at + step
            return 0


def _document(body: bytes) -> dict | None:
    """The JSON object of a reply, or None when it holds none."""
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _stated(document: dict | None, field: str) -> int | None:
    """A count of credits that a reply states, or None when it states none."""
    value = (document or {}).get(field)
    # A larger number is no count, and the ledger could not add it.
    return value if type(value) is int and 0 <= value < 1 << 53 else None


class PageReader:
    """Reads public pages through one supplier account. One instance for each ledger, called from many threads."""

    def __init__(
        self, supplier: Supplier, key: str, ledger: Path, limits: Limits, *, reads_at_once: int = 8,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._supplier = supplier
        self._key = key.encode()
        self._transport = SupplierTransport(
            supplier.origin, auth_header=(supplier.key_header, key), io_slots=threading.BoundedSemaphore(reads_at_once))
        self._ledger = SupplierCreditLedger(ledger)
        #: Replace it when the settings change. A read keeps the limits that it started with.
        self.limits = limits
        #: For `OperatorState.refused`.
        self.refused: int | None = None
        self._clock = clock
        self._brake = _Brake()
        self._lock = threading.Lock()
        self._on_way = 0
        self._started = 0
        self._balance_asked = False

    def read(
        self, account: str, read: str, query: Mapping[str, str], price: int, options: Collection[str] = (),
    ) -> PageReply:
        """Do the read once for `account`, or raise `PageReadRefused`.

        `read` is its name and its path at the supplier. `options` are the names of all its options in the reviewed
        file, so that a refusal can say which of them the supplier complained about.
        """
        limits = self.limits
        if price > limits.read_credits:
            raise PageReadRefused("price", price=price, most=limits.read_credits)
        seconds = self._brake.take(account, limits, time.monotonic())
        if seconds:
            raise PageReadRefused("brake", seconds=seconds)
        try:
            held = self._ledger.reserve(
                account, read, price, month_cap=limits.month_credits, day_cap=limits.day_ceiling,
                balance_floor=limits.balance_floor, now=self._clock(), closed_for_month=limits.closed_for_month)
        except CreditLedgerUnavailable:
            held = None
        if held is None:
            _log.error("public page reads are paused, because the ledger of paid reads is unavailable")
            raise PageReadRefused("paused")
        if held.refused is not None:
            name = "read_closed_for_month" if held.refused == "read_closed" and limits.closed_for_month else held.refused
            raise PageReadRefused(name, used=held.used, allowance=limits.month_credits)
        with self._call():
            return self._send(held, read, query, options, limits)

    def _send(
        self, held: Reservation, read: str, query: Mapping[str, str], options: Collection[str], limits: Limits,
    ) -> PageReply:
        """Send the read whose price is held. Only a stated charge, or a request that never left, ends the hold."""
        try:
            response = self._get(read, query, limits)
        except SupplierTransportError as error:
            failure = error
        else:
            return self._answered(held, read, response, options, limits)
        # Raised outside the handler, so that no refusal carries an error of the connection. One can name the host.
        if failure.dispatched:
            _log.warning("the reply of a public page read was lost (%s); its price stays counted", failure.cause)
            raise PageReadRefused("lost", counted=held.credits)
        _, counted = self._settle(held, read, 0)
        if counted:
            raise PageReadRefused("paused", counted=counted)
        raise PageReadRefused("invalid" if failure.cause == "invalid_request" else "unreachable")

    def _answered(
        self, held: Reservation, read: str, response: SupplierResponse, options: Collection[str], limits: Limits,
    ) -> PageReply:
        document = _document(response.body)
        problem = public_page_reads.failure(response.status, document or {}, tuple(options))
        no_account = problem is not None and problem.status in (401, 402)
        stated = _stated(document, self._supplier.charge_field)
        # A refused key or an empty account cannot be charged.
        used, counted = self._settle(held, read, 0 if stated is None and no_account else stated)
        if no_account:
            self.refused = problem.status
            _log.error("public page reads are refused with status %d until the operator acts", problem.status)
            raise PageReadRefused("paused", counted=counted, status=problem.status)
        if problem:
            _log.warning("a public page read failed with status %d", problem.status)
            raise PageReadRefused(
                "failed", counted=counted, status=problem.status, options=problem.options,
                no_page=problem.no_page)
        if document is None:
            _log.warning("the reply of a public page read holds no JSON object; its price stays counted")
            raise PageReadRefused("lost", counted=counted)
        return PageReply(response.body, counted, used, limits.month_credits)

    def usage(self, account: str) -> tuple[int, int]:
        """Current UTC month's usage and allowance, including unresolved reservations."""
        return self._ledger.usage(account, now=self._clock()), self.limits.month_credits

    def _settle(self, held: Reservation, read: str, charged: int | None) -> tuple[int, int]:
        """Record a stated charge. Return what the account used this month, and what this read counts."""
        if charged is not None:
            if charged > held.credits:
                _log.error("the read %s cost %d credits and its price is %d, so it closes", read, charged, held.credits)
            try:
                return self._ledger.settle(held, read, charged, now=self._clock()), charged
            except CreditLedgerUnavailable:
                # The hold stays, and the next report of the balance corrects a charge above it. The read then closes
                # at its next charge above its price.
                _log.error("a charge of %d credits was not recorded; %d stay counted", charged, held.credits)
        return held.used, held.credits

    def _get(self, path: str, query: Mapping[str, str], limits: Limits) -> SupplierResponse:
        """Every request to the supplier. No reply that quotes the key gets further with it."""
        response = self._transport.get(
            path, query, send_by=time.monotonic() + limits.send_seconds, reply_seconds=limits.reply_seconds,
            max_bytes=limits.reply_bytes)
        if response.status in (401, 402):
            self.refused = response.status
        elif response.status == 200:
            self.refused = None
        return replace(response, body=response.body.replace(self._key, b""))

    @contextmanager
    def _call(self) -> Iterator[None]:
        """Mark a call as on its way, from before its request until after its settlement."""
        with self._lock:
            self._on_way += 1
            self._started += 1
        try:
            yield
        finally:
            with self._lock:
                self._on_way -= 1

    def check_balance(self) -> bool:
        """Take the supplier's balance when it is due and no call is on its way. True when a report was taken.

        The broker calls this at start and each minute. A report is due at start, each `balance_seconds`, and while the
        ledger holds none, so a busy minute or a failed report is tried again in the next.
        """
        with self._lock:
            if self._on_way:
                return False
            started = self._started
        limits, now = self.limits, self._clock()
        try:
            taken_at = self._ledger.view(days=limits.rate_days, now=now).taken_at
            if self._balance_asked and taken_at is not None and 0 <= now - taken_at < limits.balance_seconds:
                return False
            response = self._get(self._supplier.balance_read, {}, limits)
            reported = _stated(_document(response.body), self._supplier.balance_field)
            if response.status != 200 or reported is None:
                _log.warning("no balance was reported for public page reads (status %d)", response.status)
                return False
            with self._lock:
                # The report may or may not hold the charge of a call that left meanwhile.
                if self._started != started:
                    return False
                self._ledger.take_balance(reported, now=now)
                self._balance_asked = True
            return True
        except (SupplierTransportError, CreditLedgerUnavailable) as error:
            _log.warning("the balance for public page reads is not known (%s)", type(error).__name__)
            return False

    def operator_state(self) -> OperatorState:
        """The alerts of the balance and the closed reads. Raises `CreditLedgerUnavailable` when it cannot be known."""
        limits = self.limits
        view = self._ledger.view(days=limits.rate_days, now=self._clock())
        alert, buy = None, None
        if view.available is None:
            alert = "unknown" if limits.balance_floor is not None else None
        else:
            usable = view.available - (limits.balance_floor or 0)
            rate = view.credits_a_day or 0
            buy = max(0, math.ceil(rate * limits.buy_days) - usable)
            if usable < limits.read_credits:
                alert = "floor"
            elif usable < rate * limits.warn_days:
                alert = "low"
        return OperatorState(alert, view.available, view.taken_at, view.credits_a_day, buy, view.closed_reads, self.refused)

    def reopen(self, read: str) -> None:
        """Open a read that closed because of its charge, once its entry in the reviewed file is right."""
        self._ledger.reopen(read)
