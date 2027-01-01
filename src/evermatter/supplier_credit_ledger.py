"""Durable counts of paid reads: each account's month, each day, the supplier balance and the reads that closed.

A read reserves its price in one transaction before its request leaves, and settles the charge that the reply states.
Without a stated charge the reservation stays, so the ledger can count too much and never too little. Nothing here says
what an account read: a reservation holds the account, its day and its price, and a closed read holds no account.
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS account_month (
        month TEXT NOT NULL, account TEXT NOT NULL, used INTEGER NOT NULL CHECK (used >= 0),
        PRIMARY KEY (month, account)) WITHOUT ROWID""",
    "CREATE TABLE IF NOT EXISTS day (day TEXT PRIMARY KEY, used INTEGER NOT NULL CHECK (used >= 0))",
    """CREATE TABLE IF NOT EXISTS reservation (
        id TEXT PRIMARY KEY, account TEXT NOT NULL, day TEXT NOT NULL, credits INTEGER NOT NULL CHECK (credits >= 0),
        reserved_at REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS reservation_age ON reservation (reserved_at, credits)",
    """CREATE TABLE IF NOT EXISTS balance (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1), available INTEGER NOT NULL, taken_at REAL NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS closed_read (read TEXT PRIMARY KEY, charged INTEGER NOT NULL, month TEXT NOT NULL)",
)
#: After this time the supplier's own figure holds the charge of a read whose reply was lost, if there was one. The
#: account and the day keep the count; only the balance stops subtracting it a second time.
_REFLECTED_SECONDS = 86_400
_RETIRE_BATCH = 64
#: How long a caller waits in all: behind the other threads, then for another process that has the file, such as the
#: operator's command.
_WAIT_SECONDS = 30.0


class CreditLedgerUnavailable(RuntimeError):
    """The ledger cannot be read or written, so no paid read may start."""


@dataclass(frozen=True, slots=True)
class Reservation:
    """The credits held for one read, or the name of the limit that refused it."""

    #: `read_closed`, `allowance`, or `paused` by the balance; None when the credits are held.
    refused: str | None
    #: What the account used this month, with these credits when they are held.
    used: int
    id: str = ""
    account: str = ""
    day: str = ""
    credits: int = 0


@dataclass(frozen=True, slots=True)
class LedgerView:
    """The supplier balance and the use of the last days, for the operator."""

    #: The reported balance less each open reservation and each charge since. None before the first report.
    available: int | None
    taken_at: float | None
    #: Credits a day over the full days asked for, or since the first day that the ledger knows. None without a day.
    credits_a_day: float | None
    #: Credits of the present day so far. A rush shows here before it shows in the average.
    credits_today: int
    #: Each closed read with the charge that closed it.
    closed_reads: Mapping[str, int]


def _day(now: float) -> date:
    return datetime.fromtimestamp(now, UTC).date()


def _number(conn: sqlite3.Connection, query: str, *values: object) -> int | None:
    row = conn.execute(query, values).fetchone()
    return None if row is None else row[0]


def _add(conn: sqlite3.Connection, account: str, day: str, credits: int) -> None:
    """Count `credits`, which are negative when a read cost less than its reservation."""
    conn.execute("UPDATE account_month SET used = used + ? WHERE month = ? AND account = ?", (credits, day[:7], account))
    conn.execute("UPDATE day SET used = used + ? WHERE day = ?", (credits, day))
    conn.execute("UPDATE balance SET available = available - ?", (credits,))


def _used(conn: sqlite3.Connection, account: str, day: str) -> int:
    return _number(conn, "SELECT used FROM account_month WHERE month = ? AND account = ?", day[:7], account) or 0


class SupplierCreditLedger:
    """One file for one supplier account. Months and days are UTC. A missing file starts new counts."""

    def __init__(self, path: Path) -> None:
        self._path = path
        # The threads of this process queue here. SQLite's own wait is a poll, in which one of many can lose each time.
        self._turn = threading.Lock()

    @contextmanager
    def _connection(self, database: str | Path, **options: object) -> Iterator[sqlite3.Connection]:
        until = time.monotonic() + _WAIT_SECONDS
        if not self._turn.acquire(timeout=_WAIT_SECONDS):
            raise sqlite3.OperationalError("the ledger is busy")
        try:
            with closing(sqlite3.connect(database, timeout=max(0, until - time.monotonic()), **options)) as conn:
                yield conn
        finally:
            self._turn.release()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._connection(self._path, isolation_level=None) as conn:
                conn.execute("PRAGMA synchronous=FULL")
                conn.execute("BEGIN IMMEDIATE")
                for statement in _SCHEMA:
                    conn.execute(statement)
                yield conn
                conn.execute("COMMIT")
        except (OSError, sqlite3.Error):
            raise CreditLedgerUnavailable("the ledger of paid reads is unavailable") from None

    def reserve(
        self, account: str, read: str, credits: int, *, month_cap: int, balance_floor: int | None, now: float,
        closed_for_month: bool = False,
    ) -> Reservation:
        """Hold `credits` for one read of `account`, or name the limit that refuses it. None is no limit.

        With `closed_for_month`, a read that closed in an earlier month is open again.
        """
        if not account:
            raise ValueError("a paid read needs an account")
        today = _day(now)
        day = today.isoformat()
        with self._transaction() as conn:
            self._retire(conn, now)
            used = _used(conn, account, day)
            available = _number(conn, "SELECT available FROM balance")
            refused = None
            if _number(conn, "SELECT charged FROM closed_read WHERE read = ? AND (month = ? OR NOT ?)",
                       read, day[:7], closed_for_month) is not None:
                refused = "read_closed"
            elif used + credits > month_cap:
                refused = "allowance"
            elif balance_floor is not None and (available is None or available - credits < balance_floor):
                refused = "paused"
            if refused is not None:
                return Reservation(refused, used)
            held = Reservation(None, used + credits, uuid.uuid4().hex, account, day, credits)
            # Last month stays: a read that began in it can still settle there.
            last_month = today.replace(day=1) - timedelta(days=1)
            conn.execute(
                "DELETE FROM account_month WHERE (month, account) IN ("
                "SELECT month, account FROM account_month WHERE month < ? ORDER BY month, account LIMIT ?)",
                (last_month.isoformat()[:7], _RETIRE_BATCH))
            conn.execute("INSERT OR IGNORE INTO account_month VALUES (?, ?, 0)", (day[:7], account))
            conn.execute("INSERT OR IGNORE INTO day VALUES (?, 0)", (day,))
            conn.execute("INSERT INTO reservation VALUES (?, ?, ?, ?, ?)", (held.id, account, day, credits, now))
            _add(conn, account, day, credits)
            return held

    @staticmethod
    def _retire(conn: sqlite3.Connection, now: float) -> None:
        # Retire details only. An uncertain dispatch stays in the account, day and last known balance.
        conn.execute(
            "DELETE FROM reservation WHERE rowid IN ("
            "SELECT rowid FROM reservation WHERE reserved_at < ? ORDER BY reserved_at LIMIT ?)",
            (now - _REFLECTED_SECONDS, _RETIRE_BATCH))

    def usage(self, account: str, *, now: float) -> int:
        """What this account has used in the current UTC month."""
        try:
            if not self._path.exists():
                return 0
            with self._connection(f"{self._path.resolve().as_uri()}?mode=ro", uri=True) as conn:
                return _used(conn, account, _day(now).isoformat())
        except (OSError, sqlite3.Error):
            raise CreditLedgerUnavailable("the usage of paid reads is unavailable") from None

    def settle(self, held: Reservation, read: str, charged: int, *, now: float) -> int:
        """Replace a reservation by the stated charge and return what the account used this month.

        A charge above the reservation closes the read. The counts take the whole charge, because it was paid.
        """
        with self._transaction() as conn:
            # A ledger lost since the reservation has no row for it, and its new counts start without it.
            if conn.execute("DELETE FROM reservation WHERE id = ?", (held.id,)).rowcount:
                _add(conn, held.account, held.day, charged - held.credits)
            if charged > held.credits:
                conn.execute(
                    "INSERT INTO closed_read VALUES (?, ?, ?) ON CONFLICT (read) "
                    "DO UPDATE SET charged = max(charged, excluded.charged), month = excluded.month",
                    (read, charged, _day(now).isoformat()[:7]))
            return _used(conn, held.account, _day(now).isoformat())

    def reopen(self, read: str) -> None:
        with self._transaction() as conn:
            conn.execute("DELETE FROM closed_read WHERE read = ?", (read,))

    def take_balance(self, reported: int, *, now: float) -> None:
        """Subtract holds still too recent to be reflected in the report. No call may have left since it was asked for."""
        with self._transaction() as conn:
            self._retire(conn, now)
            lost = _number(conn, "SELECT coalesce(sum(credits), 0) FROM reservation WHERE reserved_at >= ?",
                           now - _REFLECTED_SECONDS)
            conn.execute("INSERT OR REPLACE INTO balance VALUES (1, ?, ?)", (reported - lost, now))

    def view(self, *, days: int, now: float) -> LedgerView:
        """The balance, the closed reads, today's use and the average use of the last `days` full days."""
        today = _day(now)
        with self._transaction() as conn:
            available, taken_at = conn.execute("SELECT available, taken_at FROM balance").fetchone() or (None, None)
            first = _number(conn, "SELECT min(day) FROM day")
            rate = None
            if first is not None:
                start = max(date.fromisoformat(first), today - timedelta(days=days))
                # The ledger's first day is not over, but it is all that is known then.
                end = max(today, start + timedelta(days=1))
                used = _number(
                    conn, "SELECT coalesce(sum(used), 0) FROM day WHERE day >= ? AND day < ?",
                    start.isoformat(), end.isoformat())
                rate = used / (end - start).days
            spent = _number(conn, "SELECT used FROM day WHERE day = ?", today.isoformat()) or 0
            closed = dict(conn.execute("SELECT read, charged FROM closed_read ORDER BY read"))
        return LedgerView(available, taken_at, rate, spent, closed)
