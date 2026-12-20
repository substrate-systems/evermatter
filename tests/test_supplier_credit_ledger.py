from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Barrier

import pytest

from evermatter.supplier_credit_ledger import CreditLedgerUnavailable, SupplierCreditLedger

DECEMBER = datetime(2030, 12, 31, 23, 59, tzinfo=UTC).timestamp()
JANUARY = datetime(2031, 1, 1, tzinfo=UTC).timestamp()


@pytest.mark.parametrize(
    ("accounts", "account_cap", "fleet_cap", "balance_floor", "stop"),
    [
        (("account-a", "account-a"), 1, 2, 0, "account_limit"),
        (("account-a", "account-b"), 2, 1, 0, "fleet_limit"),
        (("account-a", "account-b"), 2, 2, 1, "balance_floor"),
    ],
)
def test_concurrent_requests_cannot_reserve_the_same_last_credit(
    tmp_path: Path, accounts, account_cap, fleet_cap, balance_floor, stop,
):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    ledger._reconcile_balance(2)
    start = Barrier(2, timeout=5)

    def request(index: int) -> str:
        start.wait()
        return ledger.reserve(
            accounts[index], f"operation-{index}", maximum_charge=1, account_cap=account_cap,
            fleet_cap=fleet_cap, balance_floor=balance_floor, now=DECEMBER,
        ).state

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(request, range(2))) == sorted(("reserved", stop))


def test_lost_response_stays_reserved_across_restart_and_utc_rollover(tmp_path: Path):
    path = tmp_path / "credits.sqlite"
    ledger = SupplierCreditLedger(path)
    ledger._reconcile_balance(14)
    limits = {"account_cap": 5, "fleet_cap": 5, "balance_floor": 5}
    first = ledger.reserve("account-a", "lost", maximum_charge=5, now=DECEMBER, **limits)
    assert first.state == "reserved"
    assert (first.usage.used, first.usage.confirmed, first.usage.unresolved) == (5, 0, 5)
    assert (first.usage.month, first.usage.reset) == ("2030-12", date(2031, 1, 1))

    restarted = SupplierCreditLedger(path)
    assert restarted.usage("account-a", account_cap=5, now=DECEMBER) == first.usage
    replay = restarted.reserve("account-a", "lost", maximum_charge=5, now=JANUARY, **limits)
    assert (replay.state, replay.confirmed_charge) == ("unresolved", None)
    assert (replay.usage.used, replay.usage.month, replay.usage.reset) == (0, "2031-01", date(2031, 2, 1))
    with pytest.raises(ValueError, match="different charge terms"):
        restarted.reserve("account-b", "lost", maximum_charge=5, now=JANUARY, **limits)

    restarted._reconcile_balance(14)
    assert restarted.reserve("account-a", "new", maximum_charge=5, now=JANUARY, **limits).state == "balance_floor"

    # A late receipt releases only its surplus and changes the month of the reservation.
    restarted.settle("lost", charged=4, receipt_id="receipt-1")
    assert restarted.usage("account-a", account_cap=5, now=DECEMBER).confirmed == 4
    assert restarted.usage("account-a", account_cap=5, now=JANUARY).used == 0
    assert restarted.reserve("account-a", "new", maximum_charge=5, now=JANUARY, **limits).state == "reserved"


def test_receipt_replay_cannot_release_surplus_twice(tmp_path: Path):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    ledger._reconcile_balance(9)
    limits = {"account_cap": 4, "fleet_cap": 4, "balance_floor": 5, "now": DECEMBER}
    assert ledger.reserve("account-a", "first", maximum_charge=4, **limits).state == "reserved"
    with pytest.raises(ValueError, match="exceeds the reservation"):
        ledger.settle("first", charged=5, receipt_id="receipt-1")
    ledger.settle("first", charged=2, receipt_id="receipt-1")
    ledger.settle("first", charged=2, receipt_id="receipt-1")
    with pytest.raises(ValueError, match="conflicts"):
        ledger.settle("first", charged=1, receipt_id="receipt-1")
    with pytest.raises(ValueError, match="conflicts"):
        ledger.settle("first", charged=2, receipt_id="receipt-2")

    replay = ledger.reserve("account-a", "first", maximum_charge=4, **limits)
    assert (replay.state, replay.confirmed_charge, replay.usage.confirmed, replay.usage.unresolved) == (
        "confirmed", 2, 2, 0,
    )
    assert ledger.reserve("account-b", "second", maximum_charge=3, **limits).state == "fleet_limit"
    assert ledger.reserve("account-b", "second", maximum_charge=2, **limits).state == "reserved"
    assert ledger.reserve("account-c", "third", maximum_charge=1, **(limits | {"fleet_cap": 10})).state == "balance_floor"


def test_reordered_balance_reports_cannot_restore_capacity(tmp_path: Path):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    ledger._reconcile_balance(30)
    limits = {"account_cap": 30, "fleet_cap": 30, "balance_floor": 6, "now": DECEMBER}
    assert ledger.reserve("account-a", "first", maximum_charge=6, **limits).state == "reserved"

    # The supplier report may precede the outstanding request or already reflect it.
    ledger.lower_balance(12)
    ledger.lower_balance(30)
    assert ledger.reserve("account-b", "second", maximum_charge=1, **limits).state == "balance_floor"
    ledger.settle("first", charged=4)
    assert ledger.reserve("account-b", "second", maximum_charge=3, **limits).state == "balance_floor"
    assert ledger.reserve("account-b", "second", maximum_charge=2, **limits).state == "reserved"


def test_unknown_balance_requires_quiesced_reconciliation(tmp_path: Path):
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    limits = {"account_cap": 10, "fleet_cap": 10, "balance_floor": 1, "now": DECEMBER}
    ledger.lower_balance(10)
    assert ledger.reserve("account-a", "first", maximum_charge=1, **limits).state == "balance_unknown"
    ledger._reconcile_balance(10)
    with pytest.raises(ValueError, match="integers"):
        ledger.reserve("account-a", "first", maximum_charge=0, **limits)
    assert ledger.reserve("account-a", "first", maximum_charge=2, **limits).state == "reserved"
    ledger.lower_balance(None)
    ledger.settle("first", charged=0)
    ledger.lower_balance(10)
    assert ledger.reserve("account-a", "second", maximum_charge=1, **limits).state == "balance_unknown"
    ledger._reconcile_balance(1)
    assert ledger.reserve("account-a", "second", maximum_charge=1, **limits).state == "balance_floor"


def test_unavailable_ledger_does_not_report_zero_usage(tmp_path: Path):
    path = tmp_path / "credits.sqlite"
    ledger = SupplierCreditLedger(path)
    path.rename(tmp_path / "moved.sqlite")
    with pytest.raises(CreditLedgerUnavailable):
        ledger.usage("account-a", account_cap=10)
    assert not path.exists()
