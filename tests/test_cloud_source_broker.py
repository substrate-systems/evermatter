"""connected-sources on Cloud, the broker's half: one page for one live connection, in turn.

The cases drive the real ASGI app against the local TLS provider of `test_connected_sources` and a local stand-in for
Substrate. Only DNS is stubbed. Every account, identifier and listen is invented.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import threading
import time
from pathlib import Path

import httpx
import pytest
from _connection_origin import LIVE_ID, OTHER_ID, live, substrate_server
from test_cloud_list_delivery import (  # noqa: F401 - the signing gateway and one list
    CELL,
    OTHER,
    gateway,
    post,
)
from test_connected_sources import (  # noqa: F401 - the local provider
    ACCOUNT,
    T0,
    listen,
    origin,
)

from evermatter import (
    artifact_broker,
    connected_sources,
    provider_broker,
    provider_request,
    source_broker,
)
from evermatter.cloud_source_transport import SOURCE_PATH

CONTRACT = Path(__file__).resolve().parents[1] / "infra/contracts/cloud-source-connection-v1.json"
EVERY_CELL = {"listenbrainz": {"cellIds": [], "allCells": True}, "soundiiz": {"cellIds": [], "allCells": True}}


@pytest.fixture
def substrate(origin, tmp_path):
    with substrate_server(tmp_path / "origin.crt", tmp_path / "origin.key") as served:
        served.connections[LIVE_ID] = live(ACCOUNT, CELL)
        yield served


@pytest.fixture
def start(substrate, gateway, monkeypatch):
    started = []

    def broker(switch=EVERY_CELL, *, address: str | None = None, own: dict[str, str] | None = None):
        monkeypatch.setenv(provider_broker.SWITCH_ENV, json.dumps(
            {"providers": switch, "column": "", "cellColumns": own or {}}))
        monkeypatch.setenv(source_broker.ORIGIN_ENV, f"https://localhost:{substrate.port}" if address is None else address)
        app = artifact_broker.ArtifactBroker(gateway.public_pem)
        started.append(app)
        return app

    yield broker
    for app in started:
        for pool in (app.sources.executor, app.sources.lookups, app.providers.executor, app.acquisition.executor):
            pool.shutdown(wait=False, cancel_futures=True)


class Clock:
    """The broker's clock and its sleep. Time moves only when the test moves it, or to the next sleeper in `drive`."""

    def __init__(self, app) -> None:
        self.now, self.slept = 1000.0, 0
        self.sleepers: list[tuple[float, int, asyncio.Future]] = []
        app.sources.clock, app.sources.sleep = (lambda: self.now), self.sleep

    async def sleep(self, seconds: float) -> None:
        done = asyncio.get_running_loop().create_future()
        self.slept += 1
        self.sleepers.append((self.now + seconds, self.slept, done))
        await done

    async def drive(self) -> None:
        while True:
            await asyncio.sleep(0.05)  # what the last moment started has ended: the stubbed fetches take no time
            if self.sleepers:
                self.sleepers.sort()
                self.now, _, done = self.sleepers.pop(0)
                done.set_result(None)


def request(connection: str = LIVE_ID, ask: str = "page", **changes) -> dict:
    return {"provider": "listenbrainz", "connection": connection, "ask": ask, "after": None, "seconds": 30, **changes}


async def _send(app, body: dict, peer: str = "10.0.0.1") -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer, 1)), base_url="http://broker") as client:
        return await client.post(SOURCE_PATH, content=json.dumps(body).encode())


def head(response: httpx.Response) -> dict:
    assert response.status_code == 200, response.text
    return json.loads(response.content.split(b"\n", 1)[0])


def ask(app, body: dict | None = None) -> httpx.Response:
    return asyncio.run(_send(app, body or request()))


def test_the_broker_reads_the_contract_that_substrate_shares():
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    lookup = contract["lookup"]
    answer = provider_request.Answer(lookup["live"]["status"], json.dumps(lookup["live"]["body"]).encode(), None)
    known = source_broker.Live.read(answer, 0.0)

    assert lookup["path"] == source_broker.LOOKUP_PATH and known.account == lookup["live"]["body"]["account"]
    no = provider_request.Answer(lookup["not_live"]["status"], json.dumps(lookup["not_live"]["body"]).encode(), None)
    assert source_broker.Live.read(no, 0.0) is None


# --- What a request may ask -----------------------------------------------------------------------------------------


def test_a_page_comes_from_the_account_of_the_live_connection(start, origin, substrate):
    origin.listens = [listen(T0 + n, f"r{n}") for n in range(5)]

    response = ask(start(), request(after=T0))

    assert head(response) == {"result": "answered", "status": 200, "wait_seconds": None}
    page = json.loads(response.content.split(b"\n", 1)[1])
    assert [item["listened_at"] for item in page["payload"]["listens"]] == [T0 + 3, T0 + 2, T0 + 1]
    assert origin.requests == [f"/1/user/{ACCOUNT}/listens?count=3&min_ts={T0}"]
    assert substrate.asked == [{"connection": LIVE_ID}]
    assert substrate.paths == ["/api/exomem/cloud/source-connections/lookup"]


def test_the_count_and_the_newest_page_have_no_lower_bound(start, origin):
    app = start()

    assert head(ask(app, request(ask="count")))["status"] == head(ask(app))["status"] == 200
    assert origin.counts == [f"/1/user/{ACCOUNT}/listen-count"]
    assert origin.requests == [f"/1/user/{ACCOUNT}/listens?count=3"]


@pytest.mark.parametrize("reads", [True, False])
def test_a_long_page_goes_out_in_blocks_and_a_reader_that_stops_ends_it(start, monkeypatch, reads):
    monkeypatch.setattr(source_broker, "_SEND_SECONDS", 30.0 if reads else 0.05)
    sources, page, sent = start().sources, bytes(range(256)) * 1024, []

    async def send(event: dict) -> None:
        sent.append(event)
        if not reads and len(sent) == 4:  # the head, its line and one block went out
            await asyncio.Event().wait()

    asyncio.run(sources._answer(send, source_broker.Ask.read(request()), {"result": "answered"}, page))

    bodies = [event["body"] for event in sent[2:]]
    assert max(map(len, bodies)) == source_broker._BLOCK_BYTES
    if reads:
        assert b"".join(bodies) == page and [event["more_body"] for event in sent[1:]] == [True] * 4 + [False]
    else:
        assert len(bodies) == 2 and sources.counts["listenbrainz", "unread"] == 1


def test_the_connection_itself_is_told_without_a_request_to_the_provider(start, origin, substrate):
    substrate.connections[LIVE_ID] = known = live(ACCOUNT, CELL, earlier_account="stream-listener")

    assert head(ask(start(), request(ask="connection"))) == {
        "result": "live", "account": ACCOUNT, "earlier_account": "stream-listener", "cell": CELL,
        "expires_at": known["expires_at"]}
    assert origin.requests == origin.counts == []


@pytest.mark.parametrize("change", [
    {"account": "another-listener"}, {"cell": OTHER}, {"url": "https://elsewhere.example"},  # unknown fields
    {"provider": "soundiiz"}, {"provider": "unheard-of"}, {"provider": 7}, {"ask": "everything"}, {"ask": ["page"]},
    {"connection": "A" * 42}, {"connection": "A" * 43 + "\n"}, {"connection": None},
    {"after": -1}, {"after": "1"}, {"after": True}, {"ask": "count", "after": 1},
    {"seconds": 0}, {"seconds": 61}, {"seconds": True}, {"seconds": 1.5},
])
def test_a_request_with_an_account_a_cell_or_a_wrong_value_is_refused_unasked(start, origin, substrate, change):
    response = ask(start(), request(**change))

    assert response.status_code == 403
    assert substrate.asked == origin.requests == origin.counts == []


def test_a_request_that_lacks_a_field_is_refused(start, substrate):
    body = request()
    del body["seconds"]

    assert ask(start(), body).status_code == 403 and substrate.asked == []


# --- Whether the connection is live ---------------------------------------------------------------------------------


def test_an_ended_replaced_or_unknown_connection_fetches_nothing(start, origin, substrate):
    # Substrate answers the same for all three; OTHER_ID has no row that is live.
    assert head(ask(start(), request(OTHER_ID))) == {"result": "not_live"}
    assert len(substrate.asked) == 1 and origin.requests == []


@pytest.mark.parametrize("change", [{"expires_at": "2020-01-01T00:00:00Z"}, {"provider": "another"}])
def test_an_expired_connection_or_one_for_another_provider_fetches_nothing(start, origin, substrate, change):
    substrate.connections[LIVE_ID] = live(ACCOUNT, CELL, **change)

    assert head(ask(start())) == {"result": "not_live"} and origin.requests == []


@pytest.mark.parametrize("broken", [
    # 503 also means that no cell serves the person right now, as during a move: the connection has not ended.
    (503, b"{}"),
    (500, b"{}"), (404, b'{"live": false}'), (302, b""), (200, b"no json"), (200, b"[]"), (200, b"{}"),
    (200, b'{"live": 0}'), (200, b'{"live": false, "reason": "ended"}'), (200, b'{"live": true}'),
    (200, json.dumps(live(ACCOUNT, None)).encode()),
    (200, json.dumps(live("two\nlines", CELL)).encode()),
    (200, json.dumps(live(ACCOUNT, CELL, earlier_account=7)).encode()),
    (200, json.dumps(live(ACCOUNT, CELL, expires_at="2099-01-01T00:00:00")).encode()),
    (200, json.dumps(live(ACCOUNT, CELL, expires_at=4_000_000_000)).encode()),
    (200, b" " * 5000),
])
def test_any_other_answer_of_substrate_says_could_not_tell(start, origin, substrate, broken):
    substrate.broken = broken

    assert head(ask(start())) == {"result": "unknown", "wait_seconds": 60} and origin.requests == []


def test_a_substrate_that_hangs_says_could_not_tell(start, origin, substrate, monkeypatch):
    monkeypatch.setattr(source_broker, "LOOKUP_SECONDS", 0.2)
    substrate.delay = 1.0

    assert head(ask(start()))["result"] == "unknown" and origin.requests == []


def test_a_yes_counts_for_five_minutes_and_a_disconnect_ends_it_then(start, origin, substrate):
    app = start()
    clock = Clock(app)
    assert head(ask(app))["result"] == "answered"
    del substrate.connections[LIVE_ID]  # the owner disconnects

    clock.now += 200
    assert head(ask(app))["result"] == "answered" and len(substrate.asked) == 1
    clock.now += 100
    assert head(ask(app))["result"] == "not_live" and len(origin.requests) == 2


def test_a_kept_yes_carries_over_a_failure_of_substrate_but_not_for_longer(start, origin, substrate):
    app = start()
    clock = Clock(app)
    ask(app)
    substrate.broken = (503, b"")

    clock.now += 290  # it would end before the request had its time, so the broker asks, and keeps what it has
    assert head(ask(app))["result"] == "answered" and len(substrate.asked) == 2
    clock.now += 10
    assert head(ask(app))["result"] == "unknown" and len(origin.requests) == 2


def test_a_kept_yes_whose_end_has_passed_is_asked_again(start, origin, substrate):
    soon = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=1)
    substrate.connections[LIVE_ID] = live(ACCOUNT, CELL, expires_at=soon.isoformat())
    app = start()
    assert head(ask(app, request(ask="connection")))["result"] == "live"
    time.sleep(1.1)
    substrate.connections[LIVE_ID] = extended = live(ACCOUNT, CELL)  # the person extended it in Home meanwhile

    again = head(ask(app, request(ask="connection")))

    assert again["result"] == "live" and again["expires_at"] == extended["expires_at"]


def test_a_no_is_not_kept(start, substrate):
    app = start()
    ask(app, request(OTHER_ID))
    substrate.connections[OTHER_ID] = live(ACCOUNT, CELL)

    assert head(ask(app, request(OTHER_ID)))["result"] == "answered"


def test_a_no_ends_a_yes_that_was_kept(start, substrate):
    app = start()
    clock = Clock(app)
    ask(app)
    del substrate.connections[LIVE_ID]
    clock.now += 290
    assert head(ask(app))["result"] == "not_live"
    substrate.broken = (503, b"")

    assert head(ask(app))["result"] == "unknown" and app.sources.kept == {}


def test_the_broker_holds_nothing_about_a_connection_after_its_time(start, monkeypatch):
    monkeypatch.setattr(source_broker, "KEEP_SECONDS", 1.0)
    app = start()

    async def fetch_then_wait() -> int:
        await _send(app, request(ask="connection", seconds=1))
        held = len(app.sources.kept)
        await asyncio.sleep(1.3)
        return held

    assert asyncio.run(fetch_then_wait()) == 1
    sources = app.sources
    assert not sources.kept and not sources.asking and not +sources.held and not any(
        turns.cells for turns in sources.turns.values())


def test_requests_for_one_connection_at_one_time_ask_substrate_once(start, substrate):
    app = start()
    substrate.delay = 0.2

    async def three():
        return await asyncio.gather(*(_send(app, request(ask="connection")) for _ in range(3)))

    assert [head(response)["result"] for response in asyncio.run(three())] == ["live"] * 3
    assert len(substrate.asked) == 1


# --- The platform's switch ------------------------------------------------------------------------------------------


def test_the_switch_applies_to_the_cell_that_substrate_names(start, origin, substrate):
    listed = {"listenbrainz": {"cellIds": [OTHER], "allCells": False}}
    app = start(listed)
    substrate.connections[OTHER_ID] = live(ACCOUNT, OTHER)

    assert head(ask(app)) == {"result": "off"} and origin.requests == []
    assert head(ask(app, request(OTHER_ID)))["result"] == "answered"


def test_a_cell_whose_column_has_the_source_off_is_refused_under_all_cells(start, origin):
    assert head(ask(start(own={CELL: "business"}))) == {"result": "off"} and origin.requests == []


@pytest.mark.parametrize("setting", [{"address": ""}, {"switch": {"soundiiz": {"cellIds": [], "allCells": True}}}])
def test_a_source_without_an_address_or_a_cell_is_off_and_nothing_is_asked(start, origin, substrate, setting):
    assert head(ask(start(**setting))) == {"result": "off"}
    assert substrate.asked == origin.requests == []


def test_an_unset_address_leaves_lists_on(start, gateway, origin):
    assert post(start(address=""), gateway.grant()).json()["result"] == "answered"


@pytest.mark.parametrize("address", ["http://localhost", "https://localhost/path", "localhost", "https://u:p@localhost"])
def test_a_malformed_address_refuses_to_start(start, address):
    with pytest.raises(ValueError, match=source_broker.ORIGIN_ENV):
        start(address=address)


# --- The queue ------------------------------------------------------------------------------------------------------


def test_each_cell_has_one_turn_at_a_time_so_ten_pages_hold_another_cell_up_by_one():
    turns = source_broker.Turns(1000)
    now = 1000.0
    assert turns.take("one", now, 30) == now  # its first of ten pages
    assert turns.take("one", now, 30) == {"result": "limited", "scope": "cell", "wait_seconds": 1}

    assert turns.take("two", now, 30) == now + 1
    turns.cells.discard("one")
    assert turns.take("one", now + 0.5, 30) == now + 2  # its second page goes behind the other cell


def test_a_request_that_cannot_go_out_in_its_time_gets_the_seconds_to_wait():
    turns = source_broker.Turns(1000)
    for n in range(10):
        assert turns.take(f"cell{n}", 1000.0, 30) == 1000.0 + n

    assert turns.take("late", 1000.0, 5) == {"result": "limited", "scope": "provider", "wait_seconds": 10}
    assert "late" not in turns.cells and turns.free == 1010.0  # it took no turn


def test_cells_that_are_turned_away_are_told_different_times_and_each_keeps_its_own():
    turns = source_broker.Turns(1000)
    for n in range(10):
        turns.take(f"cell{n}", 1000.0, 30)

    waits = [turns.take(f"late{n}", 1000.0, 5)["wait_seconds"] for n in range(3)]

    assert waits == [10, 12, 14]
    assert turns.take("late1", 1002.0, 5)["wait_seconds"] == 10  # two seconds later, the same moment
    assert turns.take("late0", 1010.0, 5) == 1010.0


def test_a_named_wait_is_never_longer_than_an_hour():
    turns = source_broker.Turns(1000)
    turns.hold(10_000.0)

    assert turns.take("one", 1000.0, 30)["wait_seconds"] == 3600


def test_the_requests_of_many_cells_go_out_one_interval_apart(start, substrate, monkeypatch):
    rows = tuple(dataclasses.replace(row, interval_ms=1000) for row in connected_sources.rows())
    monkeypatch.setattr(connected_sources, "rows", lambda: rows)
    app = start()
    clock = Clock(app)
    sent: list[float] = []

    def fetched(_row, _url, _seconds):
        sent.append(clock.now)
        return {"result": "answered", "status": 200, "wait_seconds": None}, b"{}"

    monkeypatch.setattr(source_broker, "_fetch", fetched)
    identifiers = [f"{n:043d}" for n in range(6)]
    substrate.connections.update({name: live(ACCOUNT, f"cell-{name}") for name in identifiers})

    async def together():
        for name in identifiers:
            await _send(app, request(name, ask="connection"), peer=name)
        driver = asyncio.create_task(clock.drive())
        try:
            return await asyncio.gather(*(_send(app, request(name, seconds=5), peer=name) for name in identifiers))
        finally:
            driver.cancel()

    results = [head(response) for response in asyncio.run(together())]

    # Five seconds hold the turns 0 to 4; the sixth cell could only go out at 5 and is told so.
    assert [result["result"] for result in results] == ["answered"] * 5 + ["limited"]
    assert results[5]["wait_seconds"] == 5
    assert sent == [1000.0, 1001.0, 1002.0, 1003.0, 1004.0]


def test_a_request_that_waits_when_the_provider_says_busy_does_not_go_out(start, origin, substrate, monkeypatch):
    rows = tuple(dataclasses.replace(row, interval_ms=1000) for row in connected_sources.rows())
    monkeypatch.setattr(connected_sources, "rows", lambda: rows)
    app = start()
    clock = Clock(app)
    origin.stall = threading.Event()
    origin.next = [(429, {"X-RateLimit-Reset-In": "30"}, b"{}")]
    substrate.connections[OTHER_ID] = live(ACCOUNT, OTHER)

    async def both():
        for name in (LIVE_ID, OTHER_ID):
            await _send(app, request(name, ask="connection"), peer=name)
        first, second = (asyncio.create_task(_send(app, request(name), peer=name)) for name in (LIVE_ID, OTHER_ID))
        async with asyncio.timeout(10):
            while not clock.sleepers:  # the second request stands in the queue before the first has its answer
                await asyncio.sleep(0.01)
        origin.stall.set()
        busy = await first
        clock.now, _, done = clock.sleepers.pop()
        done.set_result(None)
        return busy, await second

    busy, waiting = asyncio.run(both())

    assert head(busy) == {"result": "answered", "status": 429, "wait_seconds": 30}
    assert head(waiting) == {"result": "limited", "scope": "provider", "wait_seconds": 29}
    assert len(origin.requests) == 1


def test_one_address_holds_a_few_requests_and_leaves_room_for_the_others(start, substrate, monkeypatch):
    monkeypatch.setattr(source_broker, "LOOKUP_SECONDS", 2.0)
    app = start()
    substrate.delay = 0.3

    async def crowd():
        own = [_send(app, request(f"{n:043d}", ask="connection"), peer="10.0.0.9") for n in range(6)]
        return await asyncio.gather(*own, _send(app, request(ask="connection"), peer="10.0.0.2"))

    *own, other = [head(response) for response in asyncio.run(crowd())]

    assert [answer["result"] for answer in own] == ["not_live"] * 4 + ["limited"] * 2
    assert other["result"] == "live"


# --- Isolation and privacy ------------------------------------------------------------------------------------------


def _taken(*pools):
    return [pool for pool in pools for _ in range(64) if pool.acquire(blocking=False)]


def test_sources_and_lists_share_no_worker(start, gateway, origin):
    app = start()
    taken = _taken(source_broker._WORKERS, source_broker._LOOKUPS, source_broker._ASK_WORKERS)
    try:
        assert post(app, gateway.grant()).json()["result"] == "answered"
    finally:
        for pool in taken:
            pool.release()
    taken = _taken(provider_request.WORKERS, provider_request.LOOKUPS)
    try:
        assert head(ask(app))["result"] == "answered"
    finally:
        for pool in taken:
            pool.release()


def test_no_log_and_no_metric_names_an_account_an_identifier_or_a_cell(start, origin, substrate, caplog):
    caplog.set_level(logging.DEBUG)
    app = start()
    ask(app)
    ask(app, request(OTHER_ID))
    origin.next = [(500, {}, f"no user {ACCOUNT}".encode())]
    failed = ask(app)
    substrate.connections[OTHER_ID] = live("..", CELL)  # an account that leaves the row's path
    assert head(ask(app, request(OTHER_ID))) == {
        "result": "failed", "cause": "not_expected", "status": None, "request_sent": False}

    metrics = app.sources.metrics().decode()
    assert 'source_requests_total{provider="listenbrainz",outcome="answered"} 2' in metrics
    assert 'source_queue_length{provider="listenbrainz"} 0' in metrics
    said = caplog.text + metrics + failed.text
    assert not [word for word in (ACCOUNT, LIVE_ID, OTHER_ID, CELL) if word in said]


def test_the_platform_names_itself_to_the_provider_and_to_substrate(start, substrate, monkeypatch):
    agents, direct = [], provider_request.send

    def send(*args, **kwargs):
        agents.append(kwargs["user_agent"])
        return direct(*args, **kwargs)

    monkeypatch.setattr(provider_request, "send", send)
    ask(start())

    assert agents == [source_broker.USER_AGENT] * 2 and substrate.headers[0]["User-Agent"] == source_broker.USER_AGENT
    assert source_broker.USER_AGENT.startswith("Evermatter/")
    assert "founder@substratesystems.io" in source_broker.USER_AGENT  # the contact address of the public pages
