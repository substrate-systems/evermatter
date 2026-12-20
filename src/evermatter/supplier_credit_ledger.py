"""Durable accounting for paid calls from the artifact broker."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fleet_month (
    month TEXT PRIMARY KEY,
    used INTEGER NOT NULL CHECK (used >= 0)
);
CREATE TABLE IF NOT EXISTS account_month (
    account_id TEXT NOT NULL,
    month TEXT NOT NULL,
    confirmed INTEGER NOT NULL CHECK (confirmed >= 0),
    unresolved INTEGER NOT NULL CHECK (unresolved >= 0),
    PRIMARY KEY (account_id, month)
);
CREATE TABLE IF NOT EXISTS balance (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    available INTEGER,
    unresolved INTEGER NOT NULL CHECK (unresolved >= 0)
);
INSERT OR IGNORE INTO balance VALUES (1, NULL, 0);
CREATE TABLE IF NOT EXISTS operation (
    operation_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    month TEXT NOT NULL,
    maximum_charge INTEGER NOT NULL CHECK (maximum_charge > 0),
    charged INTEGER CHECK (charged BETWEEN 0 AND maximum_charge),
    receipt_id TEXT
);
"""

ReservationState = Literal[
    "reserved", "unresolved", "confirmed", "account_limit", "fleet_limit", "balance_floor", "balance_unknown"
]


class CreditLedgerUnavailable(RuntimeError):
    """A paid call cannot proceed because the ledger is unavailable."""


@dataclass(frozen=True, slots=True)
class CreditUsage:
    month: str
    reset: date
    cap: int
    confirmed: int
    unresolved: int

    @property
    def used(self) -> int:
        return self.confirmed + self.unresolved


@dataclass(frozen=True, slots=True)
class CreditReservation:
    state: ReservationState
    usage: CreditUsage
    confirmed_charge: int | None = None


def _credits(value: int, *, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= (1 << 63) - 1:
        raise ValueError("credit amounts must be integers within the ledger's range")


def _account_usage(
    conn: sqlite3.Connection, account_id: str, account_cap: int, now: float | None,
) -> CreditUsage:
    today = datetime.fromtimestamp(time.time() if now is None else now, UTC).date()
    month = f"{today:%Y-%m}"
    reset = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
    counters = conn.execute(
        "SELECT confirmed, unresolved FROM account_month WHERE account_id = ? AND month = ?",
        (account_id, month),
    ).fetchone()
    return CreditUsage(month, reset, account_cap, *(counters or (0, 0)))


class SupplierCreditLedger:
    """One ledger per dedicated supplier account on a durable broker volume.

    Callers supply trusted billing identities and opaque operation and receipt IDs.
    Keep operation rows indefinitely until grant expiry and receipt retention can
    bound pruning. An unresolved row needs proof of its charge before pruning.
    """

    def __init__(self, path: Path):
        self._uri = path.resolve().as_uri() + "?mode=rw"
        try:
            with closing(sqlite3.connect(path)) as conn:
                conn.execute("PRAGMA synchronous=FULL")
                conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
        except sqlite3.Error as error:
            raise CreditLedgerUnavailable("supplier credit ledger is unavailable") from error

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self._uri, uri=True)) as conn, conn:
                if write:
                    conn.execute("PRAGMA synchronous=FULL")
                    conn.execute("BEGIN IMMEDIATE")
                yield conn
        except sqlite3.Error as error:
            raise CreditLedgerUnavailable("supplier credit ledger is unavailable") from error

    def usage(self, account_id: str, *, account_cap: int, now: float | None = None) -> CreditUsage:
        _credits(account_cap)
        with self._transaction(write=False) as conn:
            return _account_usage(conn, account_id, account_cap, now)

    def reserve(
        self, account_id: str, operation_id: str, *, maximum_charge: int, account_cap: int,
        fleet_cap: int, balance_floor: int, now: float | None = None,
    ) -> CreditReservation:
        """Only a newly committed reservation grants dispatch."""
        _credits(maximum_charge, minimum=1)
        _credits(account_cap)
        _credits(fleet_cap)
        _credits(balance_floor)
        if not account_id or not operation_id:
            raise ValueError("a billing account and operation ID are required")

        with self._transaction() as conn:
            usage = _account_usage(conn, account_id, account_cap, now)
            operation = conn.execute(
                "SELECT account_id, maximum_charge, charged FROM operation WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if operation is not None:
                previous_account, previous_maximum, charged = operation
                if (previous_account, previous_maximum) != (account_id, maximum_charge):
                    raise ValueError("operation ID is already bound to different charge terms")
                return CreditReservation("unresolved" if charged is None else "confirmed", usage, charged)
            if usage.used + maximum_charge > account_cap:
                return CreditReservation("account_limit", usage)
            fleet = conn.execute("SELECT used FROM fleet_month WHERE month = ?", (usage.month,)).fetchone()
            if (0 if fleet is None else fleet[0]) + maximum_charge > fleet_cap:
                return CreditReservation("fleet_limit", usage)
            available, = conn.execute("SELECT available FROM balance WHERE singleton = 1").fetchone()
            if available is None:
                return CreditReservation("balance_unknown", usage)
            if available - maximum_charge < balance_floor:
                return CreditReservation("balance_floor", usage)

            conn.execute(
                "INSERT INTO operation VALUES (?, ?, ?, ?, NULL, NULL)",
                (operation_id, account_id, usage.month, maximum_charge),
            )
            conn.execute(
                "INSERT INTO account_month VALUES (?, ?, 0, ?) ON CONFLICT (account_id, month) "
                "DO UPDATE SET unresolved = unresolved + excluded.unresolved",
                (account_id, usage.month, maximum_charge),
            )
            conn.execute(
                "INSERT INTO fleet_month VALUES (?, ?) ON CONFLICT (month) DO UPDATE SET used = used + excluded.used",
                (usage.month, maximum_charge),
            )
            conn.execute(
                "UPDATE balance SET available = available - ?, unresolved = unresolved + ? WHERE singleton = 1",
                (maximum_charge, maximum_charge),
            )
            return CreditReservation("reserved", replace(usage, unresolved=usage.unresolved + maximum_charge))

    def settle(self, operation_id: str, *, charged: int, receipt_id: str | None = None) -> None:
        """Apply a trusted, confirmed charge. Leave an unknown charge reserved."""
        _credits(charged)
        with self._transaction() as conn:
            operation = conn.execute(
                "SELECT account_id, month, maximum_charge, charged, receipt_id FROM operation WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise ValueError("no reservation for this operation")
            account_id, month, maximum_charge, previous_charge, previous_receipt = operation
            if previous_charge is not None:
                if (previous_charge, previous_receipt) != (charged, receipt_id):
                    raise ValueError("the confirmed charge conflicts with the recorded receipt")
                return
            if charged > maximum_charge:
                raise ValueError("the confirmed charge exceeds the reservation")
            conn.execute(
                "UPDATE operation SET charged = ?, receipt_id = ? WHERE operation_id = ?",
                (charged, receipt_id, operation_id),
            )
            conn.execute(
                "UPDATE account_month SET confirmed = confirmed + ?, unresolved = unresolved - ? "
                "WHERE account_id = ? AND month = ?",
                (charged, maximum_charge, account_id, month),
            )
            surplus = maximum_charge - charged
            conn.execute("UPDATE fleet_month SET used = used - ? WHERE month = ?", (surplus, month))
            conn.execute(
                "UPDATE balance SET available = available + ?, unresolved = unresolved - ? WHERE singleton = 1",
                (surplus, maximum_charge),
            )

    def lower_balance(self, reported_balance: int | None) -> None:
        """During dispatch, a balance report can only lower the bound or invalidate it."""
        if reported_balance is not None:
            _credits(reported_balance)
        # A report can predate an outstanding charge, so subtract every outstanding maximum.
        with self._transaction() as conn:
            conn.execute(
                "UPDATE balance SET available = min(available, ? - unresolved) WHERE singleton = 1",
                (reported_balance,),
            )

    def reconcile_balance(self, verified_balance: int) -> None:
        """Set a verified bound while the broker holds its dispatch pause (`SupplierRoute.reconcile_balance`).

        The broker must block new reservations and drain in-flight transport before
        reading the provider balance, and keep the pause until this write commits.
        Even then the provider may yet settle a lost response.
        """
        _credits(verified_balance)
        with self._transaction() as conn:
            conn.execute(
                "UPDATE balance SET available = ? - unresolved WHERE singleton = 1",
                (verified_balance,),
            )
