import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest

from evermatter import supplier_credit_ledger
from evermatter.supplier_credit_ledger import CreditLedgerUnavailable, SupplierCreditLedger

DAY = 86_400
DECEMBER = datetime(2030, 12, 31, 23, 59, tzinfo=UTC).timestamp()
JANUARY = datetime(2031, 1, 1, tzinfo=UTC).timestamp()
READ = "/v1/example/post"


def reserve(ledger, account="account-a", credits=1, *, month_cap=100, balance_floor=None, now=DECEMBER):
    return ledger.reserve(account, READ, credits, month_cap=month_cap, balance_floor=balance_floor, now=now)


@pytest.mark.parametrize(
    ("accounts", "limits", "stop"),
    [
        (("account-a", "account-a"), {"month_cap": 1}, "allowance"),
        (("account-a", "account-b"), {"balance_floor": 1}, "paused"),
    ],
)
def test_two_connections_cannot_both_hold_the_last_credit(tmp_path: Path, accounts, limits, stop):
    path = tmp_path / "credits.sqlite"
    SupplierCreditLedger(path).take_balance(2, now=DECEMBER)
    start = Barrier(2, timeout=20)

    def request(account: str) -> str | None:
        start.wait()
        return reserve(SupplierCreditLedger(path), account, **limits).refused

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(request, accounts)) == {None, stop}


def test_many_reads_at_once_queue_for_the_ledger_and_none_is_refused(tmp_path: Path, monkeypatch):
    """Defect: on a slow disk the reads of many accounts outlast SQLite's own wait, and each loser hears "paused"."""
    connect = sqlite3.connect
    # No wait at all in SQLite stands for a wait that ran out.
    monkeypatch.setattr(supplier_credit_ledger.sqlite3, "connect", lambda *args, **options: connect(*args, **{**options, "timeout": 0}))
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    start = Barrier(16, timeout=20)

    def person(number: int) -> int:
        start.wait()
        for _ in range(5):
            ledger.settle(reserve(ledger, f"account-{number}"), READ, 1, now=DECEMBER)
        return ledger.usage(f"account-{number}", now=DECEMBER)

    with ThreadPoolExecutor(max_workers=16) as pool:
        assert list(pool.map(person, range(16))) == [5] * 16


def test_every_caller_waits_once_when_another_process_has_the_ledger(tmp_path: Path, monkeypatch):
    """Defect: each thread waited its full time in turn, so the last of many waited for all of them."""
    monkeypatch.setattr(supplier_credit_ledger, "_WAIT_SECONDS", 0.5)
    path = tmp_path / "credits.sqlite"
    ledger = SupplierCreditLedger(path)
    reserve(ledger)
    start = Barrier(8, timeout=20)

    def person(number: int) -> float:
        start.wait()
        began = time.monotonic()
        with pytest.raises(CreditLedgerUnavailable):
            reserve(ledger, f"account-{number}")
        return time.monotonic() - began

    with closing(sqlite3.connect(path, isolation_level=None)) as other, ThreadPoolExecutor(max_workers=8) as pool:
        other.execute("BEGIN IMMEDIATE")
        waits = list(pool.map(person, range(8)))
        other.execute("ROLLBACK")
    # In turn, the last would wait 4 seconds.
    assert max(waits) < 2.5
    assert ledger.usage("account-0", now=DECEMBER) == 0


def test_a_read_settles_in_the_month_of_its_reservation(tmp_path: Path):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    held = reserve(ledger, credits=5, month_cap=5)
    assert reserve(ledger, month_cap=5).refused == "allowance"

    new = reserve(ledger, credits=5, month_cap=5, now=JANUARY)
    assert (new.refused, new.used) == (None, 5)

    assert ledger.settle(held, READ, 1, now=JANUARY) == 5
    december = reserve(ledger, credits=4, month_cap=5)
    assert (december.refused, december.used) == (None, 5)


def test_the_first_report_opens_a_ledger_with_a_floor(tmp_path: Path):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    assert reserve(ledger, balance_floor=0).refused == "paused"
    ledger.take_balance(1, now=DECEMBER)
    assert reserve(ledger, balance_floor=0).refused is None
    assert reserve(ledger, balance_floor=0).refused == "paused"


def test_a_lost_read_lowers_the_balance_for_one_day_and_the_account_for_the_month(tmp_path: Path):
    """Defect: a reply lost weeks ago is subtracted from each later report, which already holds its charge."""
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    start = JANUARY + 3600
    reserve(ledger, credits=4, now=start)

    ledger.take_balance(20, now=start + 60)
    assert ledger.view(days=7, now=start + 60).available == 16
    ledger.take_balance(16, now=start + DAY + 60)
    assert ledger.view(days=7, now=start + DAY + 60).available == 16
    assert reserve(ledger, month_cap=4, now=start + DAY + 60).refused == "allowance"


def test_ordinary_personal_reads_retire_old_reservations_in_batches(tmp_path: Path):
    """Unresolved reservations used to accumulate on personal servers that never ask for a balance."""
    path = tmp_path / "credits.sqlite"
    ledger = SupplierCreditLedger(path)
    with closing(sqlite3.connect(path)) as conn:
        for _ in range(90):
            reserve(ledger, now=JANUARY)
        next_day = JANUARY + DAY + 1
        assert reserve(ledger, month_cap=90, now=next_day).refused == "allowance"
        count = conn.execute("SELECT count(*) FROM reservation").fetchone()[0]
        assert 0 < count < 90
        assert reserve(ledger, month_cap=90, now=next_day).used == 90
        assert conn.execute("SELECT count(*) FROM reservation").fetchone()[0] == 0

def test_the_rate_is_the_average_of_the_full_days_that_the_ledger_knows(tmp_path: Path):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    assert ledger.view(days=7, now=JANUARY).credits_a_day is None

    reserve(ledger, credits=6, now=JANUARY)
    assert ledger.view(days=7, now=JANUARY).credits_a_day == 6
    # A day without a read is a day of 0, and today is not over.
    reserve(ledger, credits=50, now=JANUARY + 3 * DAY)
    assert ledger.view(days=7, now=JANUARY + 3 * DAY).credits_a_day == 2
    assert ledger.view(days=7, now=JANUARY + 10 * DAY).credits_a_day == pytest.approx(50 / 7)


def test_a_ledger_that_is_no_ledger_stops_paid_reads(tmp_path: Path):
    path = tmp_path / "credits.sqlite"
    path.write_bytes(b"not a database, and long enough to be read as one" * 100)
    with pytest.raises(CreditLedgerUnavailable):
        reserve(SupplierCreditLedger(path))
