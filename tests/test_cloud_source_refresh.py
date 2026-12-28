"""connected-sources on Cloud, the cell's half: Home's call, scheduled runs and requested refreshes for one connection.

Every call runs through the served tool path of a store vault, over real HTTP to a broker that uvicorn serves, against
the local TLS provider of `test_connected_sources` and a local stand-in for Substrate. Only DNS, the gateway's token and
its header are stubbed. Every account, identifier and listen is invented.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import dataclasses
import json
import threading
import time
from types import SimpleNamespace

import pytest
import test_connected_sources
from _connection_origin import LIVE_ID, OTHER_ID, broker_server, live
from fastmcp.server import dependencies
from test_cloud_list_delivery import CELL, OTHER, gateway  # noqa: F401 - the broker's key
from test_cloud_source_broker import (  # noqa: F401 - the broker and Substrate
    CONTRACT,
    start,
    substrate,
)
from test_collection_store_service import OWNER, service  # noqa: F401 - the served vault fixture
from test_connected_sources import (  # noqa: F401 - the provider origin and capture setting fixtures
    ACCOUNT,
    T0,
    declared,
    evidence,
    existing_plays,
    listen,
    origin,
    plays,
    refresh,
    refused,
    silent,
)
from test_source_schedule import PROVIDER, due, scheduled

from evermatter import (
    automatic_collection,
    client_artifacts,
    cloud_artifact_transport,
    cloud_source_transport,
    connected_sources,
    envelope,
    prominence,
    provider_request,
    source_broker,
    source_refresh,
    source_runs,
    source_schedule,
    vault_portability,
    write_intake,
)
from evermatter.cli_ops import OpError
from evermatter.cloud_address import HOME_URL
from evermatter.governance.principal import request_scope
from evermatter.record_memory import record_memory

NEW_NAME = "tide-listener"


@pytest.fixture
def cloud(service, start, monkeypatch):
    """A Cloud cell. `cloud.header` is what the gateway passes with the next calls, None for no header at all."""
    app = start()
    direct = provider_request.send

    def broker_only(*args, **kwargs):
        name = threading.current_thread().name
        assert name.startswith(("provider-send", "connection-lookup")), "a cell has no way out of its own"
        return direct(*args, **kwargs)

    state = SimpleNamespace(app=app, header=f"v1.{LIVE_ID}", issuer="exomem-cloud-cell")

    with broker_server(app) as port:
        class Local(cloud_artifact_transport._PrivateConnection):
            def connect(self) -> None:  # the cell's literal address is a cluster IP; the test broker listens here
                self.host, self.port = "127.0.0.1", port
                super().connect()

        monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "hosted"}))
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
        monkeypatch.setenv("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "http://10.0.0.7:8767")
        monkeypatch.setattr(cloud_artifact_transport, "_PrivateConnection", Local)
        monkeypatch.setattr(provider_request, "send", broker_only)
        monkeypatch.setattr(dependencies, "get_access_token",
                            lambda: SimpleNamespace(claims={"sub": CELL, "iss": state.issuer}))
        monkeypatch.setattr(dependencies, "get_http_headers", lambda **_kw: (
            {} if state.header is None else {cloud_source_transport.CONNECTION_HEADER: state.header}))
        yield state


def from_home(root):
    """The call that Home sends after the person connected the account."""
    call = json.loads(CONTRACT.read_text(encoding="utf-8"))["home_call"]["arguments"]["arguments"]
    assert call["connection"] == {"provider": PROVIDER}
    return scheduled(root, call["schedule"])


def saved_schedule(root):
    return source_runs.read(root, PROVIDER, source_schedule.KIND)


def connected_with(cloud, origin, root, *listens):
    """A vault whose connection holds `listens`; returns its collection."""
    origin.listens = list(listens)
    from_home(root)
    assert source_schedule.tick(root) == PROVIDER
    (kept,) = [source_runs.run_state(root, PROVIDER)["manifest_path"]]
    return kept


def msids(root, collection):
    return [msid for _at, msid, *_rest in plays(root, collection)]


def disconnect(cloud, substrate, identifier=LIVE_ID):
    """The connection ended in Home, and the five minutes that the broker keeps a yes have passed."""
    substrate.connections.pop(identifier)
    cloud.app.sources.kept.clear()


def hold(cloud, seconds):
    """Every turn at the provider is taken for `seconds`, as by the refreshes of other cells."""
    turns = cloud.app.sources.turns.setdefault(PROVIDER, source_broker.Turns(0))
    turns.held_until = cloud.app.sources.clock() + seconds


def after_page(monkeypatch, number, then):
    """Run `then` once the provider has answered page `number`."""
    fetch, pages = source_broker._fetch, []

    def fetched(row, url, seconds):
        answer = fetch(row, url, seconds)
        if "/listens?" in url:
            pages.append(url)
            if len(pages) == number:
                then()
        return answer

    monkeypatch.setattr(source_broker, "_fetch", fetched)


# --- Connecting in Home -----------------------------------------------------------------------------------------------


def test_homes_call_saves_a_schedule_and_answers_before_any_fetch(service, cloud, origin, silent):
    origin.listens = [listen(T0, "m0")]

    reply = from_home(service.root)

    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))["home_call"]["answers"]
    assert reply["outcome"] == "scheduled" == contract["schedule saved"]["outcome"], reply
    assert reply["saved_to_vault"] is False and reply["schedule"]["every"] == "6h"
    assert origin.requests == origin.counts == [] and evidence(service.root) == []
    assert LIVE_ID not in json.dumps(reply, default=str)
    record = saved_schedule(service.root)
    assert record["connection"] == LIVE_ID and record["next_due"] <= time.time()


def test_a_first_connection_makes_the_collection_and_saves_the_newest_plays(service, cloud, origin, silent):
    origin.listens = [listen(T0 + n, f"m{n}") for n in range(5)]
    from_home(service.root)
    cloud.header = None  # nobody calls: the run holds the identifier itself

    assert source_schedule.tick(service.root) == PROVIDER

    state = source_runs.run_state(service.root, PROVIDER)
    assert state["last_attempt"]["outcome"] == "refreshed", state
    assert msids(service.root, state["manifest_path"]) == ["m2", "m3", "m4"]  # the newest page, of three here
    front = declared(service.root, state["manifest_path"])[0]
    assert front["imports"][PROVIDER]["connection"] == {"provider": PROVIDER, "account": ACCOUNT}
    shown = source_schedule.status(service.root, PROVIDER)
    assert shown["state"] == "on" and shown["next_run"] > source_schedule._iso(time.time() + 5 * 3600)


def test_the_first_requested_refresh_on_cloud_needs_no_account(service, cloud, origin, silent):
    origin.listens = [listen(T0, "m0")]

    reply = refresh(service.root, provider=PROVIDER)

    assert reply["outcome"] == "refreshed" and reply["account"] == ACCOUNT, reply
    assert "runs out" not in reply["message"]


def test_a_low_engagement_level_does_not_hold_back_the_collection_that_the_person_asked_for(
        service, cloud, origin, tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    prominence.write_prominence("balanced")
    envelope.set_disposition("proactive_capture", "advisory")

    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))

    assert msids(service.root, collection) == ["m0"]


def test_a_second_call_from_home_is_safe_and_keeps_the_cadence_that_the_person_chose(service, cloud, origin, silent):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    scheduled(service.root, {"every": "2h"})
    origin.listens.append(listen(T0 + 60, "m1"))

    replies = [from_home(service.root), from_home(service.root)]

    assert [reply["schedule"]["every"] for reply in replies] == ["2h", "2h"]
    assert [source_schedule.tick(service.root), source_schedule.tick(service.root)] == [PROVIDER, None]
    assert msids(service.root, collection) == ["m0", "m1"]


def test_a_new_connection_starts_a_stopped_schedule_again_on_the_same_collection(
        service, cloud, origin, substrate, silent):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    disconnect(cloud, substrate)
    due(service.root)
    source_schedule.tick(service.root)
    assert source_schedule.status(service.root, PROVIDER)["state"] == "paused"
    origin.listens.append(listen(T0 + 60, "m1"))
    substrate.connections[OTHER_ID] = live(ACCOUNT, CELL)
    cloud.header = f"v1.{OTHER_ID}"

    from_home(service.root)
    source_schedule.tick(service.root)

    assert source_schedule.status(service.root, PROVIDER)["state"] == "on"
    assert msids(service.root, collection) == ["m0", "m1"]
    assert source_runs.run_state(service.root, PROVIDER)["manifest_path"] == collection


def test_a_requested_refresh_takes_a_newer_connection_into_a_stopped_schedule(
        service, cloud, origin, substrate, silent):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    disconnect(cloud, substrate)
    due(service.root)
    source_schedule.tick(service.root)
    substrate.connections[OTHER_ID] = live(ACCOUNT, CELL)
    cloud.header = f"v1.{OTHER_ID}"  # Home's own call did not reach the cell

    refresh(service.root, provider=PROVIDER)

    record = saved_schedule(service.root)
    assert (record["state"], record["connection"]) == ("on", OTHER_ID)


def test_a_run_for_the_older_connection_does_not_stop_the_schedule_of_the_newer_one(
        service, cloud, origin, substrate, silent, monkeypatch):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    disconnect(cloud, substrate)
    substrate.connections[OTHER_ID] = live(ACCOUNT, CELL)
    due(service.root)
    dispatch = source_schedule._dispatch

    def while_the_person_connects_again(*args, **kwargs):
        try:
            return dispatch(*args, **kwargs)
        finally:
            cloud.header = f"v1.{OTHER_ID}"
            from_home(service.root)

    monkeypatch.setattr(source_schedule, "_dispatch", while_the_person_connects_again)
    source_schedule.tick(service.root)

    record = saved_schedule(service.root)
    assert (record["state"], record["connection"]) == ("on", OTHER_ID) and record["next_due"] <= time.time()


# --- Which account ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("call", [refresh, lambda root, **named: scheduled(root, {}, **named)],
                         ids=["refresh", "schedule"])
def test_an_agent_that_names_another_account_is_refused_and_sent_to_home(service, cloud, origin, silent, call):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    sent, before = len(origin.requests), saved_schedule(service.root)

    error = refused(call, service.root, provider=PROVIDER, account=NEW_NAME) if call is refresh \
        else refused(call, service.root, account=NEW_NAME)

    assert error.code == "CONNECTED_SOURCE_ACCOUNT_CHANGED" and HOME_URL in error.remediation
    assert len(origin.requests) == sent and saved_schedule(service.root) == before


def test_a_collection_that_names_another_account_is_not_filled(service, cloud, origin, substrate, silent):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    substrate.connections[OTHER_ID] = live(NEW_NAME, CELL)
    cloud.header, sent = f"v1.{OTHER_ID}", len(origin.requests)

    errors = [refused(refresh, service.root, provider=PROVIDER), refused(from_home, service.root)]

    assert {error.code for error in errors} == {"CONNECTED_SOURCE_ACCOUNT_CHANGED"}
    assert len(origin.requests) == sent


def test_the_collection_follows_a_new_name_that_the_person_confirmed_in_home(
        service, cloud, origin, substrate, silent, monkeypatch):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    before = declared(service.root, collection)[0]
    monkeypatch.setattr(test_connected_sources, "ACCOUNT", NEW_NAME)  # the provider knows only the new name now
    substrate.connections[OTHER_ID] = live(NEW_NAME, CELL, earlier_account=ACCOUNT)
    cloud.header = f"v1.{OTHER_ID}"
    origin.listens.append(listen(T0 + 60, "m1"))

    from_home(service.root)
    source_schedule.tick(service.root)

    after = declared(service.root, collection)[0]
    assert after["imports"][PROVIDER] == {
        **before["imports"][PROVIDER], "connection": {"provider": PROVIDER, "account": NEW_NAME}}
    assert msids(service.root, collection) == ["m0", "m1"]


def test_the_same_account_in_another_letter_case_starts_and_takes_the_providers_spelling(
        service, cloud, origin, substrate, silent, monkeypatch):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    spelled = "River-Listener"
    monkeypatch.setattr(test_connected_sources, "ACCOUNT", spelled)  # only this spelling answers at the origin
    substrate.connections[OTHER_ID] = live(spelled, CELL)  # no name was confirmed: this is no new name
    cloud.header = f"v1.{OTHER_ID}"
    origin.listens.append(listen(T0 + 60, "m1"))

    assert from_home(service.root)["outcome"] == "scheduled"
    source_schedule.tick(service.root)

    front = declared(service.root, collection)[0]
    assert front["imports"][PROVIDER]["connection"] == {"provider": PROVIDER, "account": spelled}
    assert msids(service.root, collection) == ["m0", "m1"]
    assert refresh(service.root, provider=PROVIDER, account=ACCOUNT)["account"] == spelled


def test_a_schedule_that_stopped_for_an_unknown_account_waits_for_a_newer_connection(
        service, cloud, origin, substrate, silent, monkeypatch):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    monkeypatch.setattr(test_connected_sources, "ACCOUNT", NEW_NAME)
    due(service.root)
    source_schedule.tick(service.root)

    # The same connection still names the account that is gone.
    refused(refresh, service.root, provider=PROVIDER)
    assert source_schedule.status(service.root, PROVIDER)["reason"] == "account_unknown"

    substrate.connections[OTHER_ID] = live(NEW_NAME, CELL, earlier_account=ACCOUNT)
    cloud.header = f"v1.{OTHER_ID}"
    origin.listens.append(listen(T0 + 60, "m1"))
    refresh(service.root, provider=PROVIDER)

    assert (saved_schedule(service.root)["state"], saved_schedule(service.root)["connection"]) == ("on", OTHER_ID)
    assert msids(service.root, collection) == ["m0", "m1"]


def test_an_account_that_the_provider_no_longer_knows_stops_the_schedule_and_names_home(
        service, cloud, origin, silent, monkeypatch):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    monkeypatch.setattr(test_connected_sources, "ACCOUNT", NEW_NAME)
    due(service.root)

    source_schedule.tick(service.root)

    assert source_schedule.status(service.root, PROVIDER) == {
        "state": "paused", "reason": "account_unknown", "connect_at": HOME_URL}
    error = refused(refresh, service.root, provider=PROVIDER)
    assert error.code == "CONNECTED_SOURCE_ACCOUNT_NOT_FOUND" and HOME_URL in error.remediation


# --- Whether the connection is live -------------------------------------------------------------------------------------


@pytest.mark.parametrize("call", [lambda root: refresh(root, provider=PROVIDER), from_home], ids=["refresh", "home"])
def test_a_refresh_before_the_account_is_connected_refuses_and_names_home(service, cloud, origin, silent, call):
    cloud.header = "none"

    error = refused(call, service.root)

    assert error.code == "CONNECTED_SOURCE_NOT_CONNECTED" and HOME_URL in error.remediation
    assert origin.requests == origin.counts == [] and saved_schedule(service.root) is None


@pytest.mark.parametrize("header", [None, "unknown", "", "v1.", f"v1.{LIVE_ID}x", f"v2.{LIVE_ID}", LIVE_ID])
@pytest.mark.parametrize("call", [lambda root: refresh(root, provider=PROVIDER), from_home], ids=["refresh", "home"])
def test_a_connection_that_nobody_could_look_up_is_never_called_not_connected(
        service, cloud, origin, silent, header, call):
    cloud.header = header

    reply = call(service.root)

    assert reply["outcome"] == "retry_later" and reply["retry_after_seconds"] == 60, reply
    assert "could not check" in reply["message"] and "not connected" not in reply["message"]
    assert origin.requests == origin.counts == [] and saved_schedule(service.root) is None


def test_the_header_counts_only_on_a_call_from_the_gateway_of_this_cell(service, cloud, origin, silent):
    cloud.issuer = "another-issuer"

    assert refresh(service.root, provider=PROVIDER)["outcome"] == "retry_later" and origin.requests == []


@pytest.mark.parametrize("answer", [(503, b"{}"), (200, b"no json")], ids=["no serving cell", "malformed"])
def test_a_broker_that_cannot_ask_substrate_holds_the_run_and_ends_nothing(
        service, cloud, origin, substrate, silent, answer):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    cloud.app.sources.kept.clear()
    substrate.broken, sent = answer, len(origin.requests)
    due(service.root)

    source_schedule.tick(service.root)

    record = saved_schedule(service.root)
    assert (record["state"], record["failures"]) == ("on", 0) and len(origin.requests) == sent
    assert 30 < record["next_due"] - time.time() <= 60


def test_a_broker_that_is_away_holds_the_run_and_ends_nothing(service, cloud, origin, silent, monkeypatch):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))

    class Away(cloud_artifact_transport._PrivateConnection):
        def connect(self) -> None:
            raise ConnectionRefusedError("no broker listens here")

    monkeypatch.setattr(cloud_artifact_transport, "_PrivateConnection", Away)
    sent = len(origin.requests)
    due(service.root)

    source_schedule.tick(service.root)
    reply = refresh(service.root, provider=PROVIDER)

    record = saved_schedule(service.root)
    assert (record["state"], record["failures"]) == ("on", 0) and 30 < record["next_due"] - time.time() <= 60
    assert reply["outcome"] == "retry_later" and "could not check" in reply["message"], reply
    assert len(origin.requests) == sent


def test_a_disconnect_in_home_stops_the_schedule_and_keeps_the_rows(service, cloud, origin, substrate, silent):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    disconnect(cloud, substrate)
    origin.listens.append(listen(T0 + 60, "after"))
    sent = len(origin.requests)
    due(service.root)

    source_schedule.tick(service.root)

    assert source_schedule.status(service.root, PROVIDER) == {
        "state": "paused", "reason": "connection_ended", "connect_at": HOME_URL}
    assert len(origin.requests) == sent and msids(service.root, collection) == ["m0"]
    assert source_schedule.tick(service.root) is None


@pytest.mark.parametrize("asked", [False, True], ids=["scheduled", "requested"])
def test_a_restored_vault_with_the_identifier_of_an_ended_or_replaced_connection_fetches_nothing(
        service, cloud, origin, substrate, silent, asked):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    backup = saved_schedule(service.root)
    disconnect(cloud, substrate)
    source_schedule.turn_off(service.root, PROVIDER)
    source_runs.write(service.root, PROVIDER, source_schedule.KIND, backup)  # the run state returns with the vault
    due(service.root)
    cloud.header, sent = "none", len(origin.requests)

    if asked:
        assert HOME_URL in refused(refresh, service.root, provider=PROVIDER).remediation
    else:
        source_schedule.tick(service.root)
        assert source_schedule.status(service.root, PROVIDER)["reason"] == "connection_ended"

    assert len(origin.requests) == sent


def test_an_import_that_was_pending_in_the_backup_settles_and_fetches_nothing(
        service, cloud, origin, substrate, silent):
    origin.listens = [listen(T0, "m0")]
    from_home(service.root)
    first = refresh(service.root, provider=PROVIDER)
    collection = source_runs.run_state(service.root, PROVIDER)["collection_id"]
    waiting = {"continuation": first["diagnostics"]["import"]["continuation"], "collection_id": collection,
               "source_ref": first["diagnostics"]["evidence"], "lower": T0, "upper": T0}
    source_runs.update(service.root, PROVIDER, "run", lambda record: record.update(pending=[waiting]))
    disconnect(cloud, substrate)
    due(service.root)
    sent = len(origin.requests)

    source_schedule.tick(service.root)

    assert not source_runs.run_state(service.root, PROVIDER).get("pending") and len(origin.requests) == sent
    assert msids(service.root, first["collection"]) == ["m0"]


def test_a_connection_of_another_cell_fetches_nothing_here_and_a_move_does_not_end_it(
        service, cloud, origin, substrate, silent):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    substrate.connections[LIVE_ID] = live(ACCOUNT, OTHER)  # what the lookup says until a move of the person is through
    cloud.app.sources.kept.clear()
    origin.listens.append(listen(T0 + 60, "m1"))
    sent = len(origin.requests)
    due(service.root)

    source_schedule.tick(service.root)

    record = saved_schedule(service.root)
    assert (record["state"], record["failures"]) == ("on", 0) and len(origin.requests) == sent
    assert 60 < record["next_due"] - time.time() <= 5 * 60
    assert refresh(service.root, provider=PROVIDER)["outcome"] == "retry_later" and len(origin.requests) == sent

    substrate.connections[LIVE_ID] = live(ACCOUNT, CELL)
    cloud.app.sources.kept.clear()
    due(service.root)
    source_schedule.tick(service.root)
    assert msids(service.root, collection) == ["m0", "m1"]


def test_a_connection_that_ends_between_two_pages_keeps_the_pages_and_then_stops(
        service, cloud, origin, substrate, silent, monkeypatch):
    collection = connected_with(cloud, origin, service.root, listen(T0, "seed"))
    origin.listens += [listen(T0 + 10 * n, f"n{n}") for n in range(1, 9)]
    after_page(monkeypatch, 1, lambda: disconnect(cloud, substrate))
    due(service.root)

    source_schedule.tick(service.root)

    assert msids(service.root, collection) == ["seed", "n1", "n2"]
    assert 30 < saved_schedule(service.root)["next_due"] - time.time() <= 60
    due(service.root)
    source_schedule.tick(service.root)
    assert source_schedule.status(service.root, PROVIDER)["reason"] == "connection_ended"


@pytest.mark.parametrize("call", [lambda root: refresh(root, provider=PROVIDER), from_home], ids=["refresh", "home"])
def test_a_connection_that_ran_out_and_was_extended_in_home_runs_again_under_its_identifier(
        service, cloud, origin, substrate, silent, call):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    substrate.connections[LIVE_ID] = live(ACCOUNT, CELL, expires_at="2020-01-01T00:00:00Z")
    cloud.app.sources.kept.clear()
    due(service.root)
    source_schedule.tick(service.root)
    assert source_schedule.status(service.root, PROVIDER)["reason"] == "connection_ended"

    substrate.connections[LIVE_ID] = live(ACCOUNT, CELL)
    call(service.root)

    record = saved_schedule(service.root)
    assert (record["state"], record["connection"]) == ("on", LIVE_ID) and record["next_due"] <= time.time()


def test_homes_call_saves_nothing_while_nobody_can_tell_which_account_is_connected(
        service, cloud, origin, substrate, silent):
    substrate.broken = (503, b"{}")

    assert from_home(service.root)["outcome"] == "retry_later" and saved_schedule(service.root) is None


def test_replies_name_the_day_on_which_the_connection_runs_out_from_thirty_days_before(
        service, cloud, origin, substrate, silent):
    ends = time.time() + 20 * 86_400
    substrate.connections[LIVE_ID] = live(ACCOUNT, CELL, expires_at=source_schedule._iso(ends))

    message = refresh(service.root, provider=PROVIDER)["message"]

    assert f"runs out on {source_schedule._iso(ends)[:10]}" in message and HOME_URL in message


def test_neither_an_export_nor_a_reply_holds_the_identifier(service, cloud, origin, silent):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    reply = refresh(service.root, provider=PROVIDER)

    members = [member.source_path.read_bytes() for member in vault_portability.iter_archive_members(service.root)]

    assert members and not any(LIVE_ID.encode() in body for body in members)
    assert LIVE_ID not in json.dumps(reply, default=str)
    # The control: the cell does hold it, in the state that the archive leaves out.
    stored = source_runs._where(service.root)
    assert any(LIVE_ID.encode() in path.read_bytes() for path in stored.glob("*.schedule.json"))


# --- Turns ----------------------------------------------------------------------------------------------------------------


def test_a_run_whose_turn_does_not_come_runs_again_after_the_named_wait_and_counts_no_failure(
        service, cloud, origin, silent):
    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))
    origin.listens.append(listen(T0 + 60, "m1"))
    hold(cloud, 900)
    due(service.root)

    source_schedule.tick(service.root)

    record = saved_schedule(service.root)
    assert record["failures"] == 0 and 600 < record["next_due"] - time.time() <= 905
    reply = refresh(service.root, provider=PROVIDER)
    assert reply["outcome"] == "retry_later" and "turn is not here yet" in reply["message"], reply
    assert reply["retry_after_seconds"] > 600 and reply["diagnostics"]["waits_for"] == "turn"
    hold(cloud, 0)
    due(service.root)
    source_schedule.tick(service.root)
    assert msids(service.root, collection) == ["m0", "m1"]


def test_a_refresh_that_the_queue_cuts_short_saves_its_pages_and_says_when_more_follows(
        service, cloud, origin, silent, monkeypatch):
    collection = connected_with(cloud, origin, service.root, listen(T0, "seed"))
    origin.listens += [listen(T0 + 10 * n, f"n{n}") for n in range(1, 9)]
    after_page(monkeypatch, 1, lambda: hold(cloud, 600))

    reply = refresh(service.root, provider=PROVIDER)

    assert reply["outcome"] == "refreshed" and reply["more_available"] is True, reply
    assert "More are waiting" in reply["message"] and 500 < reply["retry_after_seconds"] <= 600
    assert msids(service.root, collection) == ["seed", "n1", "n2"]


def test_a_provider_that_asks_to_wait_says_so_through_the_broker(service, cloud, origin, silent):
    connected_with(cloud, origin, service.root, listen(T0, "m0"))
    origin.listens.append(listen(T0 + 60, "m1"))
    origin.next = [(429, {"X-RateLimit-Reset-In": "9"}, b"{}")]

    reply = refresh(service.root, provider=PROVIDER)

    assert (reply["outcome"], reply["retry_after_seconds"], reply["more_available"]) == ("retry_later", 9, True), reply
    assert "asked to wait 9 seconds" in reply["message"]


def test_the_providers_count_comes_through_the_broker(service, cloud, origin, silent):
    connected_with(cloud, origin, service.root, listen(T0, "seed"))
    origin.count, asked = 7, len(origin.counts)

    reply = refresh(service.root, provider=PROVIDER)

    assert len(origin.counts) == asked + 1
    assert reply["coverage"]["provider_count"] == 7, reply


def test_a_run_without_time_for_another_page_says_so_and_blames_no_queue():
    with pytest.raises(client_artifacts.SafeFetchError) as raised:
        cloud_source_transport.fetch(PROVIDER, LIVE_ID, cloud_source_transport.ASK_PAGE, None,
                                     seconds=cloud_source_transport.GRACE_SECONDS + 0.5, most=1)
    assert raised.value.cause == "timeout"


def test_a_cell_leaves_the_pace_between_pages_to_the_broker(service, cloud, origin, silent, monkeypatch):
    collection = connected_with(cloud, origin, service.root, listen(T0, "seed"))
    origin.listens += [listen(T0 + 10 * n, f"n{n}") for n in range(1, 5)]
    paced = tuple(dataclasses.replace(row, interval_ms=200) for row in connected_sources.rows())
    monkeypatch.setattr(connected_sources, "rows", lambda: paced)
    slept = []
    clock = SimpleNamespace(**{name: getattr(time, name) for name in dir(time) if not name.startswith("_")})
    clock.sleep = lambda seconds: (slept.append(seconds), time.sleep(seconds))  # of this module alone
    monkeypatch.setattr(source_refresh, "time", clock)

    refresh(service.root, provider=PROVIDER)

    assert msids(service.root, collection) == ["seed", "n1", "n2", "n3", "n4"]
    assert 0.2 not in slept  # the other waits are for the import to end


@pytest.mark.parametrize("reply, seconds, failures", [
    ({"outcome": "refreshed", "diagnostics": {"stopped": "time", "pages": 2}}, 60, 0),
    ({"outcome": "refreshed", "diagnostics": {"stopped": "cap", "pages": 5}}, 60, 0),
    # A failed import would fail again a minute later, so it is a failure whatever ended its fetch.
    ({"outcome": "import_failed", "diagnostics": {"stopped": "time", "pages": 2}}, 4 * 3600, 2),
    ({"outcome": "import_failed", "retry_after_seconds": 90, "diagnostics": {"stopped": "held", "pages": 2}}, 4 * 3600, 2),
    ({"outcome": "refreshed", "retry_after_seconds": 90, "diagnostics": {"stopped": "held", "pages": 2}}, 90, 0),
    ({"outcome": "retry_later", "retry_after_seconds": 90, "diagnostics": {"stopped": "held"}}, 90, 1),
    ({"outcome": "retry_later", "diagnostics": {"cause": "MUTATION_BUSY"}}, 600, 1),
    ({"outcome": "refreshed", "diagnostics": {"stopped": "end", "pages": 1}}, 21_600, 0),
    # The provider's own limit keeps its rule, and a provider that hangs is a failure as before.
    ({"outcome": "retry_later", "retry_after_seconds": 90, "diagnostics": {"stopped": "rate_limited"}}, 21_600, 1),
    ({"outcome": "retry_later", "diagnostics": {"stopped": "time", "pages": 0}}, 4 * 3600, 2),
])
def test_when_a_scheduled_run_on_cloud_runs_again(monkeypatch, reply, seconds, failures):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "hosted"}))
    record, now = {"provider": PROVIDER, "every_seconds": 21_600, "failures": 1}, time.time()

    following = source_schedule._next(record, now, reply, None)

    assert following["failures"] == failures and abs(following["next_due"] - now - seconds) < 5


@pytest.mark.parametrize("reply, seconds, failures", [
    ({"outcome": "refreshed", "diagnostics": {"stopped": "time", "pages": 2}}, 3600, 0),
    ({"outcome": "retry_later", "diagnostics": {"cause": "MUTATION_BUSY"}}, 3600, 1),
    ({"outcome": "retry_later", "diagnostics": {"stopped": "time", "pages": 0}}, 4 * 3600, 2),
    ({"outcome": "retry_later", "retry_after_seconds": 7200, "diagnostics": {"stopped": "rate_limited"}}, 7200, 1),
])
def test_a_personal_server_keeps_its_waits(monkeypatch, reply, seconds, failures):
    monkeypatch.delenv("EVERMATTER_LINK_ACQUISITION", raising=False)
    record, now = {"provider": PROVIDER, "every_seconds": 3600, "failures": 1}, time.time()

    assert source_schedule._next(record, now, reply, None) == {"next_due": now + seconds, "failures": failures}


def test_a_personal_server_fetches_at_once_and_keeps_its_cadences_and_texts(service, origin, silent):
    origin.listens = [listen(T0, "m0")]

    reply = scheduled(service.root, {}, account=ACCOUNT)

    assert reply["outcome"] == "refreshed" and len(origin.requests) == 1, reply
    assert "schedule" not in reply and reply["coverage"]["schedule"]["every"] == "1h"
    record = saved_schedule(service.root)
    assert "connection" not in record and record["next_due"] > time.time() + 3000
    assert scheduled(service.root, {"every": "15m"})["coverage"]["schedule"]["every"] == "15m"
    contract = json.dumps(source_refresh.contract())
    assert HOME_URL not in contract and "scheduled\":" not in contract


@pytest.mark.parametrize("every, answer", [("59m", "1h"), ("1h", None)])
def test_the_shortest_cadence_on_cloud_is_the_rows(service, cloud, origin, silent, every, answer):
    if answer is None:
        assert scheduled(service.root, {"every": every})["schedule"]["every"] == every
        return
    error = refused(scheduled, service.root, {"every": every})
    assert error.code == "CONNECTED_SOURCE_SCHEDULE_INVALID" and answer in error.message
    assert saved_schedule(service.root) is None


# --- What refuses before Home may say "connected" -----------------------------------------------------------------------


def test_a_vault_that_still_keeps_files_is_refused_in_homes_call_and_never_fails_a_schedule(
        cloud, origin, tmp_path, monkeypatch):
    root = tmp_path / "files-only"
    (root / "Knowledge Base/_Schema").mkdir(parents=True)
    (root / "Knowledge Base/_Schema/SKILL.md").write_text("# Schema\n")

    def call(schedule=None):
        with request_scope(OWNER):
            return record_memory(root, "refresh_source", connection={"provider": PROVIDER}, schedule=schedule)

    error = refused(call, {})

    answers = json.loads(CONTRACT.read_text(encoding="utf-8"))["home_call"]["answers"]
    assert error.code == "CONNECTED_SOURCE_NEEDS_STORE" == answers["the vault still keeps files"]["error"]["code"]
    assert "moved this vault" in error.message and "nothing to do" in error.remediation
    assert saved_schedule(root) is None

    source_schedule.turn_on(root, PROVIDER, 21_600, write_intake.principal_record(OWNER), None, LIVE_ID)
    monkeypatch.setattr(source_schedule, "_dispatch", lambda *_args, **_kwargs: call())
    assert source_schedule.tick(root) == PROVIDER
    record = saved_schedule(root)
    assert (record["state"], record["failures"]) == ("on", 0) and record["next_due"] > time.time() + 21_000
    assert origin.requests == []


def test_a_file_collection_with_the_title_is_refused_in_homes_call_with_a_code_of_its_own(
        service, cloud, origin, silent):
    row = connected_sources.provider(PROVIDER, "source")
    front = automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "markdown-items",
        list(row.item_schema["natural_key"]),
        {name: {k: v for k, v in spec.items() if k != "required"} for name, spec in row.item_schema["fields"].items()})
    manifest = service.root / automatic_collection.manifest_path(row.collection_title)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(automatic_collection.manifest_text(front), encoding="utf-8")

    error = refused(from_home, service.root)

    answers = json.loads(CONTRACT.read_text(encoding="utf-8"))["home_call"]["answers"]
    assert error.code == "CONNECTED_SOURCE_TITLE_TAKEN" == answers["a file collection has the title"]["error"]["code"]
    assert "Rename that collection" in error.remediation and HOME_URL in error.remediation
    assert saved_schedule(service.root) is None and origin.requests == []


def _collection(**changed):
    """The front matter of a "Music Plays" collection of the person's own, as the template's but for `changed`."""
    row = connected_sources.provider(PROVIDER, "source")
    fields = {name: {key: value for key, value in spec.items() if key != "required"}
              for name, spec in row.item_schema["fields"].items()}
    parts = {"fields": fields, "key": list(row.item_schema["natural_key"]), "imports": None, **changed}
    return automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "sqlite", parts["key"], parts["fields"],
        **({"imports": parts["imports"]} if parts["imports"] else {}))


def _own_import():
    row = connected_sources.provider(PROVIDER, "source")
    return {PROVIDER: {key: value for key, value in source_refresh._saved_import(row, ACCOUNT).items()
                       if key != "connection"}}


@pytest.mark.parametrize("changed, code", [
    (lambda: {"fields": {"listened_at": "datetime", "recording_msid": "string"}}, "CONNECTED_SOURCE_FIELDS_MISSING"),
    (lambda: {"key": ["recording_msid"]}, "CONNECTED_SOURCE_FIELDS_MISMATCH"),
    (lambda: {"imports": _own_import()}, "CONNECTED_SOURCE_IMPORT_TAKEN"),
], ids=["fields missing", "another key", "import name taken"])
def test_a_collection_that_cannot_take_the_plays_is_refused_in_homes_call(
        service, cloud, origin, silent, changed, code):
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, _collection(**changed()))
    origin.listens = [listen(T0, "m0")]

    error = refused(from_home, service.root)

    answers = json.loads(CONTRACT.read_text(encoding="utf-8"))["home_call"]["answers"]
    assert error.code == code and code in answers["the collection cannot take the items"]["error"]["codes"]
    assert saved_schedule(service.root) is None and origin.requests == []


def test_a_collection_of_the_persons_own_that_fits_is_connected(service, cloud, origin, silent):
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, _collection())

    collection = connected_with(cloud, origin, service.root, listen(T0, "m0"))

    assert collection == path and "m0" in msids(service.root, path)


@pytest.mark.parametrize("code", sorted(source_refresh.WAITS_FOR_CHANGE))
def test_a_cause_that_someone_must_change_first_counts_no_failure(monkeypatch, code):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "hosted"}))
    record = {"provider": PROVIDER, "every_seconds": 21_600, "failures": 0}

    assert source_schedule._next(record, 1000.0, None, OpError(code, "", "")) == {"next_due": 22_600.0, "failures": 0}


def test_a_cell_that_the_switch_does_not_name_is_refused_as_off_and_keeps_no_schedule(
        service, cloud, start, origin, silent):
    cloud.app.sources.switch = start({PROVIDER: {"cellIds": [OTHER], "allCells": False}}).sources.switch

    errors = [refused(from_home, service.root), refused(refresh, service.root, provider=PROVIDER)]

    assert {error.code for error in errors} == {"CONNECTED_SOURCE_OFF"}
    assert saved_schedule(service.root) is None and origin.requests == []
