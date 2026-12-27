"""Each way in which one paid read of a public page ends, against a supplier on loopback."""

import json
import logging
import sqlite3
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest
from _loopback_supplier import loopback_supplier, reply

from evermatter import client_artifacts
from evermatter.page_read_spending import (
    REFUSALS,
    Limits,
    PageReader,
    PageReadRefused,
    Supplier,
    _Brake,
)

DAY = 86_400
#: Long enough for a busy runner. A test that ends on time never waits for it.
HOLD = 20.0
KEY = "fixture-key-of-nobody"
POST = "/v1/example/post"
PROFILE = "/v1/example/profile"
SUPPLIER = Supplier(
    origin="https://supplier.example", key_header="X-Key", charge_field="charged", balance_read="/v1/balance",
    balance_field="credits")


class Clock:
    def __init__(self, *day):
        self.now = datetime(*(day or (2031, 1, 10, 12)), tzinfo=UTC).timestamp()

    def __call__(self):
        return self.now


class Site:
    """The supplier: one stated charge for each read, a balance, and a hook that runs before a reply."""

    def __init__(self):
        self.charge = {}
        self.balance = 10_000
        self.before = lambda handler: False
        self.status = 200

    def __call__(self, handler):
        path = urlsplit(handler.path).path
        if self.before(handler):
            return
        if path == SUPPLIER.balance_read:
            document = {"credits": self.balance}
        else:
            document = {"charged": self.charge.get(path, 1), "text": "a page"}
        reply(handler, json.dumps(document).encode(), self.status)


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def requests(monkeypatch, site):
    with loopback_supplier(monkeypatch, site) as (observed, _):
        yield observed


@pytest.fixture
def reader(tmp_path, requests):
    def make(limits=None, *, clock=None, **options):
        return PageReader(
            SUPPLIER, KEY, tmp_path / "state" / "credits.sqlite", limits or Limits.personal(),
            clock=clock or Clock(), **options)

    return make


def refusal(call, *args, **options):
    with pytest.raises(PageReadRefused) as refused:
        call(*args, **options)
    return refused.value.name, str(refused.value)


def hang_up(handler):
    handler.close_connection = True
    return True


def test_a_read_returns_the_reply_and_what_the_account_used(reader, requests):
    answer = reader().read("account-a", POST, {"url": "https://example.com/1"}, 1)
    assert json.loads(answer.body) == {"charged": 1, "text": "a page"}
    assert (answer.counted, answer.used, answer.allowance) == (1, 1, 500)
    assert [path for path, _ in requests] == [POST + "?url=https%3A%2F%2Fexample.com%2F1"]


def test_parallel_reads_send_one_request_for_the_last_credit(reader, requests):
    one = reader(Limits.personal(month_credits=1))
    start = threading.Barrier(6, timeout=HOLD)

    def read(_):
        start.wait()
        try:
            return one.read("account-a", POST, {}, 1).used
        except PageReadRefused as refused:
            return str(refused)

    with ThreadPoolExecutor(6) as pool:
        ends = list(pool.map(read, range(6)))
    assert sorted(ends, key=str) == [1] + ["You have used 1 of 1 reads this month."] * 5
    assert len(requests) == 1


def test_the_count_is_on_disk_before_the_request_arrives(reader, requests, site, tmp_path):
    seen = []

    def look(_handler):
        with sqlite3.connect(tmp_path / "state" / "credits.sqlite") as conn:
            seen.extend(conn.execute("SELECT used FROM account_month"))

    site.before = look
    reader().read("account-a", POST, {}, 1)
    assert seen == [(1,)]


@pytest.mark.parametrize("ending", ["hang up", "no JSON", "too large"])
def test_a_lost_reply_stays_counted_across_a_restart(reader, site, ending):
    def lose(handler):
        if ending == "hang up":
            return hang_up(handler)
        reply(handler, b"<html>" if ending == "no JSON" else b"x" * 200)
        return True

    limits = Limits.personal(month_credits=2, reply_bytes=100)
    site.before = lose
    with pytest.raises(PageReadRefused) as refused:
        reader(limits).read("account-a", POST, {}, 1)
    assert (refused.value.name, refused.value.counted) == ("lost", 1)

    site.before = lambda handler: False
    assert reader(limits).read("account-a", POST, {}, 1).used == 2


def test_a_process_that_stops_in_a_read_leaves_its_price_counted(reader, site, monkeypatch):
    class Stopped(BaseException):
        pass

    limits = Limits.personal(month_credits=2)
    stopping = reader(limits)

    def stop(*_args, **_options):
        raise Stopped

    monkeypatch.setattr(stopping._transport, "get", stop)
    with pytest.raises(Stopped):
        stopping.read("account-a", POST, {}, 1)
    assert reader(limits).read("account-a", POST, {}, 1).used == 2


def test_a_read_that_the_supplier_does_not_charge_costs_nothing(reader, site):
    site.charge[POST] = 0
    answer = reader().read("account-a", POST, {}, 1)
    assert (answer.counted, answer.used) == (0, 0)


@pytest.mark.parametrize("stated", [None, "1", True, -1, 1.0, 1 << 80])
def test_a_reply_without_a_usable_charge_arrives_and_keeps_its_price(reader, site, stated):
    site.charge[POST] = stated
    answer = reader().read("account-a", POST, {}, 1)
    assert json.loads(answer.body)["text"] == "a page"
    assert (answer.counted, answer.used) == (1, 1)


@pytest.mark.parametrize(("body", "counted", "named"), [
    (json.dumps({"charged": 0, "message": "Pass 'handle' or user_id.\ncursor is not sorted"}).encode(), 0,
     ("handle", "user_id", "cursor")),
    (b'{"message": "Something broke"}', 1, ()),
    (b"<html>handle</html>", 1, ()),
])
def test_an_error_becomes_its_status_and_the_options_that_it_names(reader, site, body, counted, named):
    def fail(handler):
        reply(handler, body, 400)
        return True

    site.before = fail
    one = reader()
    with pytest.raises(PageReadRefused) as refused:
        one.read("account-a", POST, {}, 1, ("handle", "user_id", "url", "sort", "cursor"))
    failed = refused.value
    assert (failed.name, failed.status, failed.counted, failed.options) == ("failed", 400, counted, named)
    assert str(failed) == "The page could not be read."
    site.before = lambda handler: False
    assert one.read("account-a", POST, {}, 1).used == counted + 1


def test_a_request_that_never_left_costs_nothing(reader, monkeypatch):
    one = reader()

    def unresolved(*_args, **_options):
        raise OSError

    with monkeypatch.context() as patched:
        patched.setattr(client_artifacts, "resolve_public_addresses", unresolved)
        assert refusal(one.read, "account-a", POST, {}, 1) == ("unreachable", REFUSALS["unreachable"])
    assert refusal(one.read, "account-a", POST, {"url": "\ud800"}, 1) == ("invalid", REFUSALS["invalid"])
    assert one.read("account-a", POST, {}, 1).used == 1


def test_a_charge_above_the_price_closes_that_read_alone(reader, requests, site, caplog):
    cloud = Limits(balance_floor=None)
    site.charge[POST] = 5
    first = reader(cloud).read("account-a", POST, {}, 1)
    assert (first.counted, first.used) == (5, 5)
    assert "cost 5 credits" in caplog.text

    restarted = reader(cloud, clock=Clock(2031, 9, 1))
    assert refusal(restarted.read, "account-b", POST, {}, 1) == ("read_closed", REFUSALS["read_closed"])
    restarted = reader(cloud)
    assert restarted.read("account-a", PROFILE, {}, 1).used == 6
    assert restarted.operator_state().closed_reads == {POST: 5}
    assert len(requests) == 2

    site.charge[POST] = 1
    restarted.reopen(POST)
    assert restarted.read("account-a", POST, {}, 1).used == 7


def test_on_a_personal_server_a_closed_read_opens_with_the_next_month(reader, requests, site):
    """No operator is there to open it, so one wrong charge used to close the read for good."""
    clock = Clock(2031, 1, 31, 23, 58)
    site.charge[POST] = 5
    reader(clock=clock).read("account-a", POST, {}, 1)
    name, told = refusal(reader(clock=clock).read, "account-a", POST, {}, 1)
    assert name == "read_closed_for_month" and "until next month" in told

    clock.now += 180
    assert reader(clock=clock).read("account-a", POST, {}, 1).used == 5
    assert refusal(reader(clock=clock).read, "account-a", POST, {}, 1)[0] == "read_closed_for_month"
    assert len(requests) == 2


def test_a_price_above_the_limit_is_told_before_the_read(reader, requests):
    assert refusal(reader().read, "account-a", POST, {}, 3) == (
        "price", "This read costs 3 credits. A read that costs more than 1 is closed.")
    assert requests == []


def test_the_brake_stops_one_account_and_charges_nothing(reader, requests):
    one = reader(Limits.personal(burst_reads=2, reads_a_minute=1))
    for _ in range(2):
        one.read("account-a", POST, {}, 1)
    name, text = refusal(one.read, "account-a", POST, {}, 1)
    assert name == "brake"
    assert text.startswith("Wait ") and text.endswith(" seconds.")
    one.read("account-b", POST, {}, 1)
    assert len(requests) == 3
    assert reader().read("account-a", POST, {}, 1).used == 3


def test_the_brake_allows_thirty_reads_at_once_and_then_ten_a_minute():
    brake, limits = _Brake(), Limits()
    assert [brake.take("account-a", limits, 100.0) for _ in range(32)] == [0] * 30 + [6, 6]
    assert brake.take("account-a", limits, 104.5) == 2
    assert [brake.take("account-a", limits, 112.0) for _ in range(3)] == [0, 0, 6]
    # After three minutes the first account can burst again and the second has its own brake.
    assert brake.take("account-b", limits, 292.0) == 0
    assert [brake.take("account-a", limits, 292.0) for _ in range(31)] == [0] * 30 + [6]


def test_a_new_month_gives_a_new_allowance(reader):
    clock = Clock(2031, 1, 31, 23, 59)
    one = reader(Limits.personal(month_credits=1), clock=clock)
    assert one.read("account-a", POST, {}, 1).used == 1
    assert refusal(one.read, "account-a", POST, {}, 1)[0] == "allowance"
    clock.now += 60
    assert one.read("account-a", POST, {}, 1).used == 1


def test_accounts_that_use_up_their_allowance_leave_the_others_reading(reader):
    """Defect: a limit that all accounts share lets a few busy ones pause everybody."""
    one = reader(Limits(month_credits=2, balance_floor=None))
    for number in range(40):
        one.read(f"busy-{number}", POST, {}, 1)
        one.read(f"busy-{number}", POST, {}, 1)
        assert refusal(one.read, f"busy-{number}", POST, {}, 1)[0] == "allowance"
    assert one.read("quiet", POST, {}, 1).used == 1


def test_a_purchase_reopens_paused_reads_without_a_restart(reader, site):
    clock = Clock()
    one = reader(Limits(), clock=clock)
    assert refusal(one.read, "account-a", POST, {}, 1) == ("paused", "Reading public pages is paused.")
    assert one.operator_state().alert == "unknown"

    site.balance = 501
    assert one.check_balance()
    one.read("account-a", POST, {}, 1)
    assert refusal(one.read, "account-a", POST, {}, 1)[0] == "paused"
    assert one.operator_state().alert == "floor"

    site.balance = 25_500
    clock.now += 60
    assert not one.check_balance(), "the next report is due after an hour"
    clock.now += 3_600
    assert one.check_balance()
    one.read("account-a", POST, {}, 1)
    assert one.operator_state().balance == 25_499


def test_a_report_is_not_taken_while_a_call_is_on_its_way(reader, site):
    one = reader(Limits(balance_floor=0))
    assert one.check_balance()
    during = []

    def check(handler):
        if handler.path == POST:
            during.append(PageReader.check_balance(one))

    site.before = check
    one._balance_asked = False
    one.read("account-a", POST, {}, 1)
    assert during == [False]

    # A read that starts while the report is on its way spoils it too.
    def read(handler):
        if handler.path == SUPPLIER.balance_read:
            one.read("account-a", PROFILE, {}, 1)

    site.before = read
    assert not one.check_balance()
    assert one.operator_state().balance == 9_998
    site.before = lambda handler: False
    assert one.check_balance()


def test_the_report_leaves_out_what_a_lost_read_may_have_cost(reader, site):
    one = reader(Limits())
    assert one.check_balance()
    site.before = hang_up
    refusal(one.read, "account-a", POST, {}, 1)
    site.before = lambda handler: False

    restarted = reader(Limits())
    assert restarted.check_balance(), "a report is due at each start"
    assert restarted.operator_state().balance == 9_999


@pytest.mark.parametrize("spoil", ["error", "no number", "hang up"])
def test_a_report_without_a_balance_changes_nothing(reader, site, spoil):
    one = reader(Limits())
    if spoil == "hang up":
        site.before = hang_up
    site.status = 500 if spoil == "error" else 200
    site.balance = None if spoil == "no number" else 10_000
    assert not one.check_balance()
    assert one.operator_state().balance is None


def test_the_operator_hears_of_a_low_balance_and_how_much_to_buy(reader, site):
    clock = Clock()
    one = reader(Limits(), clock=clock)
    one.check_balance()
    for _ in range(10):
        one.read("account-a", POST, {}, 1)
    clock.now += DAY
    # 10 a day: 140 credits above the floor of 500 cover 14 days.
    for balance, alert, buy in ((640, None, 460), (639, "low", 461), (500, "floor", 600), (1_100, None, 0)):
        site.balance = balance
        clock.now += 3_600
        assert one.check_balance()
        state = one.operator_state()
        assert (state.alert, state.balance, state.credits_a_day, state.buy) == (alert, balance, 10, buy)


def test_a_rush_of_one_day_warns_before_the_floor(reader, site):
    """Defect: only full days counted, so the first word after a rush was that reading had paused."""
    clock = Clock()
    one = reader(Limits(burst_reads=100), clock=clock)
    site.balance = 1_000
    one.check_balance()
    one.read("account-a", POST, {}, 1)
    clock.now += DAY
    for _ in range(40):
        one.read("account-a", POST, {}, 1)
    state = one.operator_state()
    # 40 today against an average of 1: the 459 above the floor cover fewer than 14 such days.
    assert (state.alert, state.balance, state.credits_a_day, state.buy) == ("low", 959, 1, 101)


def test_a_lost_ledger_starts_new_counts(reader, tmp_path, site):
    one = reader()
    one.read("account-a", POST, {}, 1)

    def remove(_handler):
        (tmp_path / "state" / "credits.sqlite").unlink()

    site.before = remove
    assert one.read("account-a", POST, {}, 1).used == 0
    site.before = lambda handler: False
    assert one.read("account-a", POST, {}, 1).used == 1


def test_a_ledger_that_fails_stops_new_reads_and_keeps_a_paid_reply(reader, requests, tmp_path, site):
    one = reader()
    path = tmp_path / "state" / "credits.sqlite"

    def damage(_handler):
        path.write_bytes(b"not a database" * 1000)

    site.before = damage
    answer = one.read("account-a", POST, {}, 1)
    assert (json.loads(answer.body)["text"], answer.used) == ("a page", 1)
    assert refusal(one.read, "account-a", POST, {}, 1) == ("paused", REFUSALS["paused"])
    assert len(requests) == 1


@pytest.mark.parametrize("status", [401, 402])
def test_a_refused_account_pauses_reads_and_tells_the_operator(reader, site, caplog, status):
    site.status, site.charge[POST] = status, 0
    one = reader()
    assert refusal(one.read, "account-a", POST, {}, 1) == ("paused", "Reading public pages is paused.")
    assert f"status {status}" in caplog.text
    with pytest.raises(PageReadRefused) as refused:
        one.read("account-a", POST, {}, 1)
    assert refused.value.status == status and one.operator_state().refused == status
    site.status, site.charge[POST] = 200, 1
    assert one.read("account-a", POST, {}, 1).used == 1 and one.operator_state().refused is None


@pytest.mark.parametrize("planted", [307, 400, 401, 402, 404, 429, 500, "no JSON", "connection"])
def test_nothing_that_leaves_names_the_supplier_the_key_or_the_balance(reader, site, monkeypatch, caplog, planted):
    """Defect: the supplier's own words reach the person, with its name, our key or what is left on our account."""
    caplog.set_level(logging.DEBUG)
    site.balance = 23_817
    hidden = ("Acme Pages", "supplier.example", KEY, "23817", "23,817")
    words = f"Acme Pages (supplier.example): the key {KEY} has 23817 (23,817) credits left. Pass the url."
    one = reader(Limits())
    assert one.check_balance()

    def fail(handler):
        body = words if planted == "no JSON" else json.dumps({"charged": 0, "remaining": 23_817, "message": words})
        reply(handler, body.encode(), planted if isinstance(planted, int) else 200)
        return True

    def unresolved(*_args, **_options):
        raise OSError(words)

    site.before = fail
    if planted == "connection":
        monkeypatch.setattr(client_artifacts, "resolve_public_addresses", unresolved)
    with pytest.raises(PageReadRefused) as refused:
        one.read("account-a", POST, {"url": "https://example.com/1"}, 1, ("url",))
    told = refused.value
    assert told.__cause__ is told.__context__ is None
    left = "".join(traceback.format_exception(told)) + repr(told) + repr(vars(told)) + caplog.text
    assert [text for text in hidden if text in left] == []


def test_a_page_that_quotes_our_key_arrives_without_it(reader, site):
    def quote(handler):
        reply(handler, json.dumps({"charged": 1, "text": f"called with {KEY}"}).encode())
        return True

    site.before = quote
    assert json.loads(reader().read("account-a", POST, {}, 1).body)["text"] == "called with "


def test_no_refusal_text_speaks_of_the_supplier_the_key_or_the_balance():
    for text in REFUSALS.values():
        assert not {"supplier", "key", "balance"} & set(text.lower().replace(".", "").replace(",", "").split())


def test_neither_key_nor_query_nor_account_leaves_the_module(reader, requests, site, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    query = {"url": "https://example.com/secret-page"}
    hidden = [KEY, "secret-page"]
    one = reader(Limits(reply_bytes=100, balance_floor=None))
    told = []

    def fail(name):
        with pytest.raises(PageReadRefused) as refused:
            one.read("account-a", POST, query, 1)
        assert refused.value.name == name
        told.extend(traceback.format_exception(refused.value))

    one.check_balance()
    site.charge[POST] = 2
    one.read("account-a", POST, query, 1)
    fail("read_closed")
    one.reopen(POST)
    site.before = hang_up
    fail("lost")
    one.check_balance()

    written = b"".join(path.read_bytes() for path in (tmp_path / "state").iterdir())
    assert b"account-a" in written
    for text in hidden:
        assert text.encode() not in written
        assert text not in "".join(told) + caplog.text
    assert "account-a" not in caplog.text
    # The supplier learns the read, its options and the key, and nothing of who asks.
    assert all("account-a" not in path + str(headers) for path, headers in requests)


@pytest.mark.parametrize("wrong", [
    {"month_credits": -1}, {"month_credits": None}, {"burst_reads": 0}, {"reads_a_minute": 0}, {"balance_floor": "500"},
    {"read_credits": True}, {"reply_seconds": 0},
])
def test_a_wrong_setting_is_named(wrong):
    with pytest.raises(ValueError, match=next(iter(wrong))):
        Limits(**wrong)


def test_a_slow_reply_is_lost_at_its_own_limit(reader, site):
    release = threading.Event()
    site.before = lambda handler: release.wait(HOLD)
    try:
        started = time.monotonic()
        assert refusal(reader(Limits.personal(reply_seconds=1)).read, "account-a", POST, {}, 1)[0] == "lost"
        assert time.monotonic() - started < HOLD / 2
    finally:
        release.set()
