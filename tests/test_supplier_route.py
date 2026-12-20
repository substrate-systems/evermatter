import json
import os
import socket
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from _loopback_supplier import loopback_supplier, supplier_transport

from evermatter import acquisition_policy, client_artifacts, link_providers
from evermatter.supplier_adapter import SupplierAnswer, SupplierRequest
from evermatter.supplier_credit_ledger import SupplierCreditLedger
from evermatter.supplier_public_cache import SupplierPublicCache
from evermatter.supplier_route import (
    PartRead,
    SupplierGrant,
    SupplierRoute,
    SupplierSettingsFile,
)

ITEM = "https://www.youtube.com/watch?v=abcdefghijk"
DECEMBER = datetime(2030, 12, 31, 23, 0, tzinfo=UTC).timestamp()
JANUARY = datetime(2031, 1, 1, 1, 0, tzinfo=UTC).timestamp()


class JsonSupplier:
    """A fixture wire format: one JSON document per page, with fields named after `SupplierAnswer`."""

    def request(self, part, item, *, thread, cursor):
        query = {"item": item} | ({"thread": thread} if thread else {}) | ({"cursor": cursor} if cursor else {})
        return SupplierRequest(f"/parts/{part}", query)

    def answer(self, part, response):
        try:
            reply = json.loads(response.body)
        except ValueError:
            return SupplierAnswer("failed", reason="unreadable")
        return SupplierAnswer(
            reply["state"], reply.get("reason"), reply.get("text", "").encode(), reply.get("next"),
            reply.get("charge"), reply.get("receipt"), reply.get("balance"), reply.get("public_until"),
        )

    def balance_request(self):
        return SupplierRequest("/balance", {})

    def balance(self, response):
        return json.loads(response.body)["balance"]


def _send(handler, document):
    body = json.dumps(document).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _split(target):
    parts = urlsplit(target)
    return parts.path, {key: values[0] for key, values in parse_qs(parts.query).items()}


def _settings(**changes):
    # The ruled allowance, fleet cap and floor; every value is the platform's to configure.
    return {
        "cells": ["cell-a", "cell-b"],
        "plan_monthly_credits": {"free": 500, "spent": 0},
        "fleet_monthly_credits": 10_000,
        "balance_floor_credits": 2_000,
        "request_ceiling_credits": 20,
        "parts": {"captions": {"credits": 5, "max_bytes": 512}, "comments": {"credits": 2, "max_bytes": 512}},
        "balance_max_bytes": 128,
        "max_token_bytes": 64,
        "workers": 4,
        "waiters": 4,
        "per_cell": 2,
    } | changes


def _write(path: Path, document) -> None:
    # Replace the file the way a mounted ConfigMap update does.
    staged = path.with_suffix(".next")
    staged.write_text(json.dumps(document))
    os.replace(staged, path)


def _route(tmp_path: Path, *, cache=None, clock=lambda: DECEMBER, **settings):
    path = tmp_path / "supplier.json"
    _write(path, _settings(**settings))
    ledger = SupplierCreditLedger(tmp_path / "credits.sqlite")
    route = SupplierRoute(
        settings=SupplierSettingsFile(path), ledger=ledger, cache=cache, transport=supplier_transport(8),
        adapter=JsonSupplier(), supplier="fixture", clock=clock,
    )
    return route, ledger, path


def _grant(grant_id, *reads, cell="cell-a", account="account-a", plan="free", item=ITEM, seconds=5.0):
    return SupplierGrant(
        grant_id, cell, account, plan, item, reads or (PartRead("captions"),), time.monotonic() + seconds,
    )


def _cache(tmp_path: Path, **limits):
    bounds = {"max_bytes": 1 << 20, "max_rows": 64, "max_page_bytes": 4096, "max_pages_per_part": 8,
              "retention_seconds": 86_400.0, "eviction_batch": 64} | limits
    return SupplierPublicCache(tmp_path / "public.sqlite", **bounds)


@pytest.fixture
def hosted_on(monkeypatch):
    """The `media-text` video row with its hosted column switched on, which the shipped pack does not do."""
    row = link_providers.ProviderRow(
        extractor=None, keeps=None, fallback=False, key="video-text", hosts=("youtube.com",), route="media-text",
        deployments=(("personal", "on"), ("hosted", "on"), ("business", "link-only")),
    )
    monkeypatch.setattr(acquisition_policy, "host_row", lambda host: row if host.endswith("youtube.com") else None)


def _captions(handler):
    _send(handler, {"state": "present", "text": "caption words", "charge": 5, "receipt": "r-" + str(time.time_ns())})


# ----- 1.2: off until a listed cell and the hosted row both enable it


@pytest.mark.parametrize(
    ("case", "settings", "row_on", "closed"),
    [
        ("an empty cell list", {"cells": []}, True, "disabled"),
        ("the shipped video row", {}, False, "disabled"),
        ("no settings file", None, True, "unconfigured"),
        ("an unknown billing plan", {"plan_monthly_credits": {"paid": 500}}, True, "unconfigured"),
    ],
)
def test_disabled_route_keeps_the_link_and_calls_no_supplier(
    tmp_path, monkeypatch, request, case, settings, row_on, closed,
):
    if row_on:
        request.getfixturevalue("hosted_on")
    route, ledger, path = _route(tmp_path, **(settings or {}))
    if settings is None:
        path.unlink()
    with loopback_supplier(monkeypatch, _captions) as (requests, pinned):
        job = route.serve(_grant("grant-1"))
    assert (job.closed, job.outcomes) == (closed, ())
    assert (requests, pinned) == ([], [])
    assert ledger.usage("account-a", account_cap=500, now=DECEMBER).used == 0


def test_removing_a_cell_from_the_mounted_settings_stops_its_paid_calls(tmp_path, monkeypatch, hosted_on):
    route, ledger, path = _route(tmp_path)
    ledger.reconcile_balance(5_000)
    with loopback_supplier(monkeypatch, _captions) as (requests, _):
        assert route.serve(_grant("grant-1")).outcomes[0].state == "present"
        _write(path, _settings(cells=["cell-b"]))
        assert route.serve(_grant("grant-2")).closed == "disabled"
    assert len(requests) == 1


# ----- 1.3: every answer bounded and mapped to the part states


@pytest.mark.parametrize(
    ("reply", "state", "reason", "confirmed", "unresolved"),
    [
        ({"state": "unavailable", "charge": 1, "receipt": "r-1"}, "unavailable", None, 1, 0),
        ({"state": "failed", "reason": "restricted", "charge": 0, "receipt": "r-1"}, "failed", "restricted", 0, 0),
        # The supplier cannot tell why the part is missing and proves no charge.
        ({"state": "failed", "reason": "unknown"}, "failed", "unknown", 0, 5),
        # An absence that carries words is no answer, and its charge proves nothing.
        ({"state": "unavailable", "text": "stray words", "charge": 1}, "failed", "invalid_response", 0, 5),
        ({"state": "present", "text": "x" * 600, "charge": 1}, "failed", "no_response", 0, 5),
    ],
)
def test_supplier_answers_never_turn_an_unknown_into_a_confirmed_absence(
    tmp_path, monkeypatch, hosted_on, reply, state, reason, confirmed, unresolved,
):
    route, ledger, _ = _route(tmp_path)
    ledger.reconcile_balance(5_000)
    with loopback_supplier(monkeypatch, lambda handler: _send(handler, reply)) as (requests, _):
        job = route.serve(_grant("grant-1"))
    [outcome] = job.outcomes
    assert (outcome.state, outcome.reason, outcome.pages) == (state, reason, ())
    usage = ledger.usage("account-a", account_cap=500, now=DECEMBER)
    assert (usage.confirmed, usage.unresolved) == (confirmed, unresolved)
    assert len(requests) == 1


def test_partial_discussion_states_its_coverage_and_extends_from_the_saved_cursor(
    tmp_path, monkeypatch, hosted_on,
):
    pages = {None: "k2", "k2": "k3", "k3": None}
    now = DECEMBER

    def comments(handler):
        cursor = _split(handler.path)[1].get("cursor")
        _send(handler, {"state": "present", "text": f"page after {cursor}", "next": pages[cursor], "charge": 2,
                        "receipt": f"r-{cursor}", "public_until": DECEMBER + 3_600})

    route, ledger, _ = _route(tmp_path, cache=_cache(tmp_path), clock=lambda: now)
    ledger.reconcile_balance(5_000)
    with loopback_supplier(monkeypatch, comments) as (requests, _):
        [first] = route.serve(_grant("grant-1", PartRead("comments", pages=2))).outcomes
        now = DECEMBER + 60
        [extended] = route.serve(
            _grant("grant-2", PartRead("comments", pages=3), cell="cell-b", account="account-b")).outcomes

    assert (first.state, first.complete, first.reason, len(first.pages)) == ("present", False, "page_limit", 2)
    assert (extended.state, extended.complete, extended.reason) == ("present", True, None)
    assert [page.payload for page in extended.pages] == [b"page after None", b"page after k2", b"page after k3"]
    # Reused pages keep the time the supplier returned them.
    assert [page.acquired_at for page in extended.pages] == [DECEMBER, DECEMBER, DECEMBER + 60]
    assert [_split(target) for target, _ in requests] == [
        ("/parts/comments", {"item": ITEM}),
        ("/parts/comments", {"item": ITEM, "cursor": "k2"}),
        ("/parts/comments", {"item": ITEM, "cursor": "k3"}),
    ]
    assert ledger.usage("account-b", account_cap=500, now=DECEMBER).confirmed == 2


# ----- 2.1: one transaction reserves the account, fleet and floor


def test_two_cells_cannot_both_spend_the_accounts_last_credits(tmp_path, monkeypatch, hosted_on):
    route, ledger, _ = _route(tmp_path, plan_monthly_credits={"free": 5})
    ledger.reconcile_balance(5_000)
    start = threading.Barrier(2, timeout=5)

    def save(cell):
        start.wait()
        return route.serve(_grant(f"grant-{cell}", cell=cell)).outcomes[0]

    with loopback_supplier(monkeypatch, _captions) as (requests, _):
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(save, ("cell-a", "cell-b")), key=lambda outcome: outcome.state)

    assert len(requests) == 1
    stopped, saved = outcomes
    assert (saved.state, stopped.state, stopped.reason) == ("present", "failed", "account_limit")
    assert (stopped.usage.cap, stopped.usage.used, stopped.usage.reset) == (5, 5, date(2031, 1, 1))
    assert ledger.usage("account-a", account_cap=5, now=DECEMBER).confirmed == 5


# ----- 2.2: reconciliation drains dispatch and never forgets an unresolved charge


def test_reconciliation_waits_for_the_paid_call_in_flight_and_holds_new_ones(tmp_path, monkeypatch, hosted_on):
    release = threading.Event()
    held = threading.Event()
    balance_while_held = []

    def respond(handler):
        path, _ = _split(handler.path)
        if path == "/balance":
            balance_while_held.append(not release.is_set())
            _send(handler, {"balance": 4_000})
            return
        held.set()
        release.wait(5)
        _captions(handler)

    route, ledger, _ = _route(tmp_path)
    ledger.reconcile_balance(2_100)
    with loopback_supplier(monkeypatch, respond) as (requests, _), ThreadPoolExecutor(max_workers=2) as pool:
        in_flight = pool.submit(route.serve, _grant("grant-1"))
        assert held.wait(5)
        reconcile = pool.submit(route.reconcile_balance, deadline=time.monotonic() + 5)
        # An account without allowance is refused by the ledger until the pause holds every paid call.
        while (probe := route.serve(_grant("probe", cell="cell-b", plan="spent")).outcomes[0].reason) != "busy":
            assert probe == "account_limit"
        refused = route.serve(_grant("grant-2", cell="cell-b"))
        # Unless reconciliation drains, it reads the balance before the held call settles.
        with pytest.raises(TimeoutError):
            reconcile.result(timeout=0.2)
        release.set()
        assert in_flight.result(timeout=5).outcomes[0].state == "present"
        assert reconcile.result(timeout=5) is True

    assert (refused.outcomes[0].state, refused.outcomes[0].reason) == ("failed", "busy")
    assert [urlsplit(path).path for path, _ in requests] == ["/parts/captions", "/balance"]
    assert balance_while_held == [False]
    # 4,000 verified with nothing unresolved: exactly 2,000 credits sit above the floor.
    assert ledger.reserve("account-z", "probe-1", maximum_charge=2_000, account_cap=10_000, fleet_cap=10_000,
                          balance_floor=2_000, now=DECEMBER).state == "reserved"


def test_lost_response_stays_reserved_through_restart_month_rollover_and_later_reports(
    tmp_path, monkeypatch, hosted_on,
):
    def respond(handler):
        path, query = _split(handler.path)
        if path == "/balance":
            # The supplier's own figure need not include the lost call yet.
            _send(handler, {"balance": 2_010})
        elif query["item"].endswith("lost0000000"):
            handler.close_connection = True
        else:
            # A late or reordered report from before any charge cannot raise the bound.
            _send(handler, {"state": "present", "text": "words", "charge": 5, "receipt": f"r-{query['item']}",
                            "balance": 999_999})

    def item(name):
        return f"https://www.youtube.com/watch?v={name:0<11}"

    route, ledger, _ = _route(tmp_path)
    with loopback_supplier(monkeypatch, respond) as (requests, _):
        assert route.reconcile_balance(deadline=time.monotonic() + 5)
        assert route.serve(_grant("grant-1", item=item("paid"))).outcomes[0].state == "present"
        lost = route.serve(_grant("grant-2", item=item("lost"))).outcomes[0]
        replayed = route.serve(_grant("grant-2", item=item("lost"))).outcomes[0]
        floor = route.serve(_grant("grant-3", item=item("next"))).outcomes[0]

        restarted, ledger, _ = _route(tmp_path, clock=lambda: JANUARY)
        assert restarted.reconcile_balance(deadline=time.monotonic() + 5)
        after = [restarted.serve(_grant(f"grant-{n}", item=item(f"new{n}"))).outcomes[0] for n in (4, 5)]

    assert (lost.state, lost.reason) == ("failed", "no_response")
    assert (replayed.reason, floor.reason) == ("unresolved", "balance_floor")
    december = ledger.usage("account-a", account_cap=500, now=DECEMBER)
    assert (december.confirmed, december.unresolved) == (5, 5)
    # 2,010 reported less the lost 5 leaves room above the 2,000 floor for exactly one more call.
    assert [(outcome.state, outcome.reason) for outcome in after] == [("present", None), ("failed", "balance_floor")]
    assert ledger.usage("account-a", account_cap=500, now=JANUARY).used == 5
    assert [urlsplit(path).path for path, _ in requests].count("/parts/captions") == 3


# ----- 2.5: fleet-sized settings, a same-item burst, origin capacity and cache bounds


def test_fleet_cap_stops_a_burst_from_ten_thousand_listed_cells(tmp_path, monkeypatch, hosted_on):
    cells = [f"cell-{n:05}" for n in range(10_000)]
    cache = _cache(tmp_path, max_rows=8, max_bytes=2_048)
    route, ledger, _ = _route(
        tmp_path, cache=cache, cells=cells, parts={"captions": {"credits": 500, "max_bytes": 512}},
        # Ledger writes serialize, so a slow disk under more workers trades credits for `ledger_unavailable`.
        request_ceiling_credits=500, workers=4, waiters=32, per_cell=1,
    )
    ledger.reconcile_balance(1_000_000)

    def respond(handler):
        _, query = _split(handler.path)
        _send(handler, {"state": "present", "text": "w" * 100, "charge": 500, "receipt": f"r-{query['item']}",
                        "public_until": DECEMBER + 3_600})

    def save(n):
        grant = _grant(f"grant-{n}", cell=cells[n * 397], account=f"account-{n}",
                       item=f"https://www.youtube.com/watch?v={n:011}", seconds=20)
        return route.serve(grant).outcomes[0]

    with loopback_supplier(monkeypatch, respond) as (requests, _), ThreadPoolExecutor(max_workers=25) as pool:
        outcomes = list(pool.map(save, range(25)))

    states = sorted((outcome.state, outcome.reason) for outcome in outcomes)
    assert states == [("failed", "fleet_limit")] * 5 + [("present", None)] * 20
    assert len(requests) == 20
    with sqlite3.connect(tmp_path / "public.sqlite") as conn:
        rows, stored = conn.execute("SELECT pages, bytes FROM capacity").fetchone()
        assert conn.execute("SELECT count(*), sum(size) FROM page").fetchone() == (rows, stored)
    assert rows <= 8 and stored <= 2_048


def test_same_item_burst_answers_busy_past_the_waiters_and_reuses_the_public_page(
    tmp_path, monkeypatch, hosted_on,
):
    release = threading.Event()
    arrived = threading.Semaphore(0)

    def respond(handler):
        arrived.release()
        release.wait(5)
        _send(handler, {"state": "present", "text": "caption words", "charge": 5, "receipt": f"r-{time.time_ns()}",
                        "public_until": DECEMBER + 3_600})

    cells = [f"cell-{n}" for n in range(8)]
    route, ledger, _ = _route(tmp_path, cache=_cache(tmp_path), cells=cells, workers=2, waiters=2, per_cell=1)
    ledger.reconcile_balance(5_000)

    def save(cell):
        return route.serve(_grant(f"grant-{cell}", cell=cell, account=f"account-{cell}"))

    with loopback_supplier(monkeypatch, respond) as (requests, _), ThreadPoolExecutor(max_workers=8) as pool:
        running = [pool.submit(save, cell) for cell in cells[:2]]
        assert arrived.acquire(timeout=5) and arrived.acquire(timeout=5)
        # The cell already at its share is busy at once, whatever room the fleet has.
        assert save("cell-0").closed == "busy"
        burst = [pool.submit(save, cell) for cell in cells[2:]]
        early = [future.result() for _, future in zip(range(4), as_completed(burst, timeout=5), strict=False)]
        release.set()
        done = [future.result(timeout=5) for future in running + burst]

    assert [job.closed for job in early] == ["busy"] * 4
    saved = [job for job in done if job.closed is None]
    assert len(saved) == 4 and all(job.outcomes[0].state == "present" for job in saved)
    assert len(requests) == 2


def test_a_stalled_supplier_lookup_leaves_origin_resolution_free(tmp_path, monkeypatch, hosted_on):
    stalled = threading.Event()
    entered = threading.Semaphore(0)
    real_lookup = socket.getaddrinfo

    def lookup(host, port, *args, **kwargs):
        if host == "supplier.example":
            entered.release()
            stalled.wait(10)
            raise socket.gaierror("supplier lookup stalled")
        if host == "origin.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", port))]
        return real_lookup(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    cells = [f"cell-{n}" for n in range(4)]
    route, ledger, _ = _route(tmp_path, cells=cells, workers=4, per_cell=1)
    ledger.reconcile_balance(5_000)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = [pool.submit(route.serve, _grant(f"grant-{cell}", cell=cell, seconds=2)) for cell in cells]
            assert all(entered.acquire(timeout=5) for _ in cells)
            # A documentation address is not public, so a lookup that ran ends with `not_public`, one that waited for
            # a resolver worker with `timeout`.
            with pytest.raises(client_artifacts.SafeFetchError) as origin:
                client_artifacts.resolve_public_addresses("origin.example", 443, deadline=time.monotonic() + 1)
            outcomes = [job.result(timeout=5).outcomes[0] for job in jobs]
    finally:
        stalled.set()
    assert origin.value.cause == "not_public"
    assert {(outcome.state, outcome.reason) for outcome in outcomes} == {("failed", "unreachable")}
    assert ledger.usage("account-a", account_cap=500, now=DECEMBER).used == 0
