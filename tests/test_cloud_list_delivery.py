"""connected-sources on Cloud: a cell hands a list to a destination through the platform's broker.

The broker cases drive the real ASGI app against the local TLS origin of `test_connected_sources`. The cell cases run
the command that the tool runs, over real HTTP to a broker that uvicorn serves. Only DNS is stubbed, and the cell's
literal broker address, which a test cannot bind. Every list is invented.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import socket
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastmcp.server import dependencies
from test_collection_store_service import service  # noqa: F401 - the served vault fixture
from test_connected_sources import (  # noqa: F401 - the local provider
    TRACKS,
    deliver,
    origin,
    refused,
)

from evermatter import (
    artifact_broker,
    client_artifacts,
    cloud_artifact_transport,
    connected_sources,
    provider_broker,
    provider_request,
)
from evermatter.cloud_list_transport import MAX_LIST_BYTES, PROVIDER_PATH, list_digest
from evermatter.vocabulary import registry

CELL, OTHER = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
LIST = {"provider": "soundiiz", "title": "Sea songs", "destination": None, "description": None, "tracks": TRACKS}
VECTORS = Path(__file__).resolve().parents[1] / "infra/contracts/cloud-list-delivery-grant-v1.json"
#: The real resolver, which the `origin` fixture replaces.
RESOLVE = client_artifacts.resolve_public_addresses


class Gateway:
    """Stands in for the Cloud gateway: signs the grant for a list with the key that the broker trusts."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.public_pem = self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def grant(self, fields=LIST, *, cell: str = CELL, drop: str = "", key=None, **changes) -> str:
        now = int(time.time() * 1000)
        claims = {"v": 1, "aud": "exomem-artifact-broker", "sub": cell, "op": "deliver_list", "jti": str(uuid.uuid4()),
                  "issued_ms": now, "exp": now // 1000 + 60, "list_sha256": list_digest(fields), **changes}
        claims.pop(drop, None)
        return jwt.encode(claims, key or self.key, algorithm="EdDSA")


@pytest.fixture
def gateway() -> Gateway:
    return Gateway()


@pytest.fixture
def start(origin, gateway, monkeypatch):
    """Start a broker under a switch; without one, the destination is on for every cell."""
    started = []

    def broker(switch: dict | None = None, *, column: str = "", own: dict[str, str] | None = None):
        providers = {"soundiiz": {"cellIds": [], "allCells": True}} if switch is None else switch
        monkeypatch.setenv(provider_broker.SWITCH_ENV, json.dumps(
            {"providers": providers, "column": column, "cellColumns": own or {}}))
        app = artifact_broker.ArtifactBroker(gateway.public_pem)
        started.append(app)
        return app

    yield broker
    for app in started:
        app.providers.executor.shutdown(wait=False, cancel_futures=True)
        app.acquisition.executor.shutdown(wait=False, cancel_futures=True)


def post(app, grant: str | None, fields=LIST, *, cell: str = CELL, route: str = PROVIDER_PATH, **extra) -> httpx.Response:
    body = json.dumps({"cell": cell, **fields, **extra}, ensure_ascii=False).encode()

    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://broker") as client:
            return await client.post(route, content=body, headers={"Authorization": f"Bearer {grant}"} if grant else {})

    return asyncio.run(call())


# --- The grant ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("vector", json.loads(VECTORS.read_text(encoding="utf-8")), ids=lambda vector: vector["name"])
def test_the_digest_matches_the_vectors_shared_with_the_gateway(vector):
    given = vector["arguments"]
    fields = {"provider": given["connection"]["provider"], "title": given["title"],
              "destination": given["connection"].get("destination"),
              "description": given["connection"].get("description"), "tracks": given["rows"]}

    assert list_digest(fields) == vector["list_sha256"]


def test_the_broker_sends_a_granted_list_once_and_returns_the_link(start, gateway, origin):
    response = post(start(), gateway.grant())

    assert response.json() == {"result": "answered", "status": 200, "wait_seconds": None, "answer": {
        "shareUrl": "https://localhost/import/abc", "expiresAt": origin.expires_at}}
    assert origin.posts == [{"title": "Sea songs", "tracklist": TRACKS}]


@pytest.mark.parametrize("change", [
    {"aud": "another-service"}, {"v": 2}, {"v": True}, {"op": "acquire"}, {"op": "save_source"}, {"op": "records.deliver_list"},
    {"extra": 1}, {"drop": "jti"}, {"drop": "list_sha256"}, {"drop": "issued_ms"}, {"jti": "one"}, {"jti": 7},
    {"jti": "{" + str(uuid.uuid4()) + "}"}, {"list_sha256": "0" * 64}, {"cell": OTHER}, {"issued_ms": "now"},
    {"key": Ed25519PrivateKey.generate()},
], ids=",".join)  # by name: a value here can be random, and parallel workers must collect the same ids
def test_the_broker_refuses_any_other_grant(start, gateway, origin, change):
    response = post(start(), gateway.grant(**change))

    assert response.status_code == 403 and origin.posts == []


@pytest.mark.parametrize(("issued", "lives"), [
    (-61_000, 60),  # expired
    (0, 62),  # longer than a grant for a list may live
    (5_000, 55),  # issued in the future
], ids=["expired", "too long", "future"])
def test_the_broker_refuses_a_grant_outside_its_minute(start, gateway, origin, issued, lives):
    app = start()
    app.started_ms = 0  # so that only the time under test refuses it
    at = int(time.time() * 1000) + issued

    response = post(app, gateway.grant(issued_ms=at, exp=at // 1000 + lives))

    assert response.status_code == 403 and origin.posts == []


def test_the_broker_refuses_a_grant_from_before_it_started(start, gateway, origin):
    app = start()
    app.started_ms = int(time.time() * 1000) + 500

    assert post(app, gateway.grant()).status_code == 403 and origin.posts == []


def test_the_broker_refuses_a_request_without_a_grant(start, origin):
    assert post(start(), None).status_code == 403 and origin.posts == []


def test_a_grant_is_taken_once(start, gateway, origin):
    app, grant = start(), gateway.grant()

    first, again = post(app, grant), post(app, grant)

    assert (first.status_code, again.status_code) == (200, 403) and len(origin.posts) == 1


def test_a_grant_is_used_up_before_the_request_goes_out(start, gateway, origin):
    """Failure caught: a grant recorded only after the send, which two requests at one time would both use."""
    app, grant = start(), gateway.grant()
    body = json.dumps({"cell": CELL, **LIST}).encode()

    async def both():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://broker") as client:
            return await asyncio.gather(*(client.post(
                PROVIDER_PATH, content=body, headers={"Authorization": f"Bearer {grant}"}) for _ in range(2)))

    responses = asyncio.run(both())

    assert sorted(response.status_code for response in responses) == [200, 403] and len(origin.posts) == 1


def test_the_grants_for_lists_have_a_table_of_their_own(start, gateway, origin):
    app = start()

    post(app, gateway.grant())

    assert (len(app.providers.grants), len(app.acquisition.grants), len(app.records)) == (1, 0, 0)


@pytest.mark.parametrize("path", [cloud_artifact_transport.FETCH_PATH, cloud_artifact_transport.ACQUIRE_PATH])
def test_a_grant_for_a_list_opens_no_file_and_no_link(start, gateway, origin, path):
    response = post(start(), gateway.grant(), route=path)

    assert response.status_code == 403 and origin.requests == [] and origin.posts == []


def test_a_real_grant_for_a_file_or_a_link_sends_no_list(start, gateway, origin):
    app, now = start(), int(time.time() * 1000)
    shared = {"v": 1, "aud": "exomem-artifact-broker", "sub": CELL, "issued_ms": now, "exp": now // 1000 + 60}
    file = {**shared, "jti": str(uuid.uuid4()), "op": "save_source", "handles": ["0" * 64], "max_files": 8,
            "max_bytes": 104857600}
    link = {**shared, "jti": str(uuid.uuid4()), "op": "acquire", "url_sha256": "0" * 64, "max_bytes": 209715200}

    for claims in (file, link):
        assert post(app, jwt.encode(claims, gateway.key, algorithm="EdDSA")).status_code == 403
    assert origin.posts == []


# --- The list -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"title": "Sea song"}, {"title": "Sea songs "}, {"destination": "qobuz"}, {"description": "x"},
    {"tracks": TRACKS[:1]}, {"tracks": [{**TRACKS[0], "title": "neap"}, TRACKS[1]]},
    {"tracks": [{**TRACKS[0], "artists": ["The Tide Table"]}, TRACKS[1]]},
], ids=str)
def test_a_list_changed_after_the_grant_is_refused(start, gateway, origin, change):
    response = post(start(), gateway.grant(), {**LIST, **change})

    assert response.status_code == 403 and origin.posts == []


@pytest.mark.parametrize("extra", [
    {"url": "https://elsewhere.example/"}, {"host": "elsewhere.example"}, {"path": "/other"}, {"method": "GET"},
    {"headers": {}}, {"why": "a field that the grant does not cover"},
], ids=str)
def test_a_request_that_names_an_address_or_an_unknown_field_is_refused(start, gateway, origin, extra):
    response = post(start(), gateway.grant(), **extra)

    assert response.status_code == 403 and origin.posts == []


def test_a_track_key_that_the_grant_does_not_cover_is_refused(start, gateway, origin):
    tracks = [{**TRACKS[0], "note": "carried out of the vault"}, TRACKS[1]]

    assert post(start(), gateway.grant(), {**LIST, "tracks": tracks}).status_code == 403 and origin.posts == []


def test_the_request_names_the_cell_of_its_grant(start, gateway, origin):
    assert post(start(), gateway.grant(cell=CELL), cell=OTHER).status_code == 403 and origin.posts == []


@pytest.mark.parametrize("fields", [
    {"provider": "listenbrainz"}, {"provider": "unheard-of"}, {"tracks": [{"title": "a" * 2001}]}, {"title": " "},
    {"tracks": [{"title": "Neap", "artists": ["a"] * 51}]}, {"tracks": [{"title": "t"}] * 201},
], ids=lambda fields: ",".join(fields))
def test_the_broker_validates_a_granted_list_again(start, gateway, origin, fields):
    """The gateway signs what the client asked; the row's limits are the broker's own check."""
    fields = {**LIST, **fields}

    assert post(start(), gateway.grant(fields), fields).status_code == 403 and origin.posts == []


def test_texts_are_trimmed_only_after_the_grant_matched(start, gateway, origin):
    fields = {**LIST, "title": " Drive ", "destination": "qobuz", "description": " For the road ",
              "tracks": [{"title": "Neap", "artists": "The Tide Tables", "album": None}]}

    assert post(start(), gateway.grant(fields), fields).status_code == 200
    assert origin.posts == [{"title": "Drive", "destination": "qobuz", "description": "For the road",
                             "tracklist": [{"title": "Neap", "artists": "The Tide Tables"}]}]


def test_only_this_route_takes_a_body_above_the_common_limit(start):
    app = start()

    def body(size, *limit):
        async def receive():
            return {"type": "http.request", "body": b'{"a":"' + b"a" * (size - 8) + b'"}', "more_body": False}

        return asyncio.run(app._body({"headers": []}, receive, *limit))

    with pytest.raises(client_artifacts.SafeFetchError):
        body(64 * 1024 + 1)
    assert body(MAX_LIST_BYTES, MAX_LIST_BYTES)
    with pytest.raises(client_artifacts.SafeFetchError):
        body(MAX_LIST_BYTES + 1, MAX_LIST_BYTES)


def test_a_body_above_the_limit_of_the_route_is_refused(start, gateway, origin):
    fields = {**LIST, "tracks": [{"title": "a" * 1900} for _ in range(150)]}

    assert post(start(), gateway.grant(fields), fields).status_code == 403 and origin.posts == []


# --- The switch -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("switch", "column", "own", "served"), [
    ({}, "", {}, False),
    ({"soundiiz": {"cellIds": [], "allCells": False}}, "", {}, False),
    ({"soundiiz": {"cellIds": [OTHER], "allCells": False}}, "", {}, False),
    ({"soundiiz": {"cellIds": [CELL], "allCells": False}}, "", {}, True),
    ({"soundiiz": {"cellIds": [], "allCells": True}}, "", {}, True),
    ({"soundiiz": {"cellIds": [CELL], "allCells": True}}, "", {CELL: "business"}, False),
    ({"soundiiz": {"cellIds": [], "allCells": True}}, "", {OTHER: "business"}, True),
    ({"soundiiz": {"cellIds": [CELL], "allCells": True}}, "business", {}, False),
    ({"soundiiz": {"cellIds": [], "allCells": True}}, "business", {CELL: "hosted"}, True),
    ({"soundiiz": {"cellIds": [CELL], "allCells": True}}, "", {CELL: "personal"}, False),
], ids=["no provider", "empty list", "another cell", "listed", "all cells", "business cell", "another business cell",
        "business default", "hosted under a business default", "no Cloud column"])
def test_the_switch_and_the_cells_column_decide_who_is_served(start, gateway, origin, switch, column, own, served):
    response = post(start(switch, column=column, own=own), gateway.grant())

    assert response.json()["result"] == ("answered" if served else "off")
    assert len(origin.posts) == int(served)


def test_a_broker_without_the_setting_serves_no_cell(gateway, origin, monkeypatch):
    monkeypatch.delenv(provider_broker.SWITCH_ENV, raising=False)

    response = post(artifact_broker.ArtifactBroker(gateway.public_pem), gateway.grant())

    assert response.json() == {"result": "off"} and origin.posts == []


@pytest.mark.parametrize("raw", [
    "on", "[]", '{"providers": {}}', '{"providers": {"soundiiz": true}, "column": "", "cellColumns": {}}',
    '{"providers": {"soundiiz": {"cellIds": [], "allCells": "yes"}}, "column": "", "cellColumns": {}}',
    '{"providers": {}, "column": "elsewhere", "cellColumns": {}}',
])
def test_a_malformed_switch_refuses_to_start(gateway, monkeypatch, raw):
    monkeypatch.setenv(provider_broker.SWITCH_ENV, raw)

    with pytest.raises(ValueError, match=provider_broker.SWITCH_ENV):
        artifact_broker.ArtifactBroker(gateway.public_pem)


def test_a_provider_that_this_image_does_not_know_stays_off_and_stops_nothing_else(start, gateway, origin):
    app = start({"later-provider": {"cellIds": [], "allCells": True},
                 "soundiiz": {"cellIds": [CELL], "allCells": False}})

    assert post(app, gateway.grant()).json()["result"] == "answered"


# --- The limits -----------------------------------------------------------------------------------------------------


def test_a_third_list_of_one_cell_within_a_minute_waits(start, gateway, origin):
    app = start()

    replies = [post(app, gateway.grant()).json() for _ in range(3)]
    other = post(app, gateway.grant(cell=OTHER), cell=OTHER).json()

    assert [reply["result"] for reply in replies] == ["answered", "answered", "limited"]
    assert replies[2]["scope"] == "cell" and 0 < replies[2]["wait_seconds"] <= 60
    assert other["result"] == "answered" and len(origin.posts) == 3


def test_many_cells_together_stay_within_the_providers_pace(start, gateway, origin):
    app = start()
    cells = [letter * 16 for letter in "cdefghijk"]

    replies = [post(app, gateway.grant(cell=cell), cell=cell).json() for cell in cells]

    assert [reply["result"] for reply in replies] == ["answered"] * 8 + ["limited"]
    assert replies[-1]["scope"] == "provider" and 0 < replies[-1]["wait_seconds"] <= 60
    assert len(origin.posts) == 8


def test_a_cell_waits_for_the_next_day_after_its_daily_lists():
    pace = provider_broker.Pace(connected_sources.CloudLimits(per_minute=8, cell_per_minute=2, cell_per_day=20))

    assert all(pace.take(CELL, 100.0 * turn) is None for turn in range(1, 21))

    assert pace.take(CELL, 2100.0) == ("cell", 86_400 + 100 - 2100)
    assert pace.take(OTHER, 2100.0) is None
    assert pace.take(CELL, 86_500.0) is None


def test_a_request_that_never_left_does_not_count():
    pace = provider_broker.Pace(connected_sources.CloudLimits(per_minute=1, cell_per_minute=1, cell_per_day=1))
    assert pace.take(CELL, 10.0) is None

    pace.give_back(CELL, 10.0)

    assert pace.take(CELL, 11.0) is None


def test_a_busy_provider_gets_no_request_from_any_cell_until_its_time(start, gateway, origin):
    app = start()
    origin.next = [(429, {"Retry-After": "40"}, b"{}")]

    first = post(app, gateway.grant()).json()
    other = post(app, gateway.grant(cell=OTHER), cell=OTHER).json()

    assert (first["status"], first["wait_seconds"]) == (429, 40)
    assert (other["result"], other["scope"]) == ("limited", "provider") and 0 < other["wait_seconds"] <= 40
    assert len(origin.posts) == 1


def test_a_full_table_of_used_grants_sends_nothing(start, gateway, origin):
    app = start()
    app.providers.grants.capacity = 1
    post(app, gateway.grant())

    assert post(app, gateway.grant(cell=OTHER), cell=OTHER).json()["result"] == "limited" and len(origin.posts) == 1


# --- The answer -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("answer", "cause"), [
    ((302, {"Location": "https://localhost/elsewhere"}, b""), "redirects"),
    ((200, {}, b'{"shareUrl": "' + b"a" * 70_000 + b'"}'), "too_large"),
])
def test_a_redirect_or_a_large_answer_ends_the_request(start, gateway, origin, answer, cause):
    origin.next = [answer]

    reply = post(start(), gateway.grant()).json()

    assert (reply["result"], reply["cause"], reply["request_sent"]) == ("failed", cause, True)
    assert len(origin.posts) == 1 and origin.requests == []


def test_a_provider_at_a_private_address_gets_nothing(start, gateway, origin, monkeypatch):
    monkeypatch.setattr(client_artifacts, "resolve_public_addresses", RESOLVE)  # the origin's name is this machine

    reply = post(start(), gateway.grant()).json()

    assert (reply["result"], reply["cause"], reply["request_sent"]) == ("failed", "not_public", False)
    assert origin.posts == []


@pytest.mark.parametrize("link", ["https://elsewhere.example/import/abc", "http://localhost/import/abc", 7])
def test_only_the_named_fields_and_a_link_on_the_providers_host_come_back(start, gateway, origin, link):
    origin.next = [(200, {}, json.dumps({
        "shareUrl": link, "expiresAt": origin.expires_at, "account": "someone", "tracklist": TRACKS}).encode())]

    assert post(start(), gateway.grant()).json()["answer"] == {"expiresAt": origin.expires_at}


def test_no_answer_log_line_or_metric_holds_content(start, gateway, origin, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    app, grant = start(), gateway.grant()
    origin.next = [(400, {}, json.dumps({"message": "bad list", "tracklist": TRACKS}).encode())]

    refusal = post(app, grant)
    again = post(app, grant)
    delivered = post(app, gateway.grant())
    metrics = app.providers.metrics().decode()

    assert refusal.json() == {"result": "answered", "status": 400, "wait_seconds": None, "answer": {}}
    assert delivered.json()["result"] == "answered"
    assert 'provider_requests_total{provider="soundiiz",outcome="answered"} 2' in metrics
    assert 'provider_requests_total{provider="none",outcome="refused"} 1' in metrics
    written = metrics + caplog.text + "".join(capfd.readouterr())
    for content in ("Sea songs", "Neap", "The Tide Tables", "Almanac", "bad list", "import/abc", CELL, grant):
        assert content not in written and content not in refusal.text + again.text


def test_an_unexpected_error_does_not_carry_the_list_out(start, gateway, origin, caplog, capfd, monkeypatch):
    def broken(*_args, json_body, **_kwargs):
        raise RuntimeError(f"cannot send {json_body}")

    monkeypatch.setattr(provider_request, "send", broken)
    app = start()

    reply = post(app, gateway.grant())

    assert reply.json() == {"result": "failed", "cause": None, "status": None, "request_sent": True}
    assert "Neap" not in caplog.text + "".join(capfd.readouterr())


def test_the_provider_counters_are_served_on_the_metrics_app_only(start, gateway, origin):
    app = start()
    post(app, gateway.grant())

    async def get(served):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=served), base_url="http://broker") as client:
            return await client.get("/metrics")

    assert "provider_requests_total" in asyncio.run(get(artifact_broker.MetricsApp(app))).text
    assert asyncio.run(get(app)).status_code == 404


# --- A cell, through the wire ---------------------------------------------------------------------------------------


@pytest.fixture
def cloud(service, start, gateway, monkeypatch):
    """A Cloud cell. `cloud.deliver(...)` runs the command as the cell does; plain `deliver` is a personal server."""
    servers = []

    def serve(app) -> int:
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        servers.append((server, thread))
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "the broker did not start"
        return server.servers[0].sockets[0].getsockname()[1]

    direct = provider_request.send

    def broker_only(*args, **kwargs):
        assert threading.current_thread().name.startswith("provider-send"), "a cell has no way out of its own"
        return direct(*args, **kwargs)

    state = SimpleNamespace(port=None, app=None)

    class Local(cloud_artifact_transport._PrivateConnection):
        def connect(self) -> None:  # the cell's literal address is a cluster IP; the test broker listens here
            self.host, self.port = "127.0.0.1", state.port
            super().connect()

    def run(rows=TRACKS, *, signed: bool = True, setting: dict | None = None, **connection):
        if state.port is None:
            state.app = state.app or start()
            state.port = serve(state.app)
        fields = {"provider": "soundiiz", "title": "Sea songs", "destination": connection.get("destination"),
                  "description": connection.get("description"), "tracks": rows}
        headers = {}
        if signed:
            headers[cloud_artifact_transport.GRANT_HEADER] = gateway.grant(fields)
        with monkeypatch.context() as here:
            here.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps(setting or {"column": "hosted"}))
            here.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
            here.setenv("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "http://10.0.0.7:8767")
            here.setattr(cloud_artifact_transport, "_PrivateConnection", Local)
            here.setattr(provider_request, "send", broker_only)
            here.setattr(dependencies, "get_access_token",
                         lambda: SimpleNamespace(claims={"sub": CELL, "iss": "exomem-cloud-cell"}))
            here.setattr(dependencies, "get_http_headers", lambda **_kw: headers)
            return deliver(service.root, rows, **connection)

    try:
        yield SimpleNamespace(deliver=run, use=lambda app: setattr(state, "app", app),
                              at=lambda port: setattr(state, "port", port))
    finally:
        for server, thread in servers:
            server.should_exit = True
            thread.join(5)


def answers(link="https://localhost/import/abc", **fields) -> bytes:
    return json.dumps({"shareUrl": link, "expiresAt": int(time.time()) + 3600, **fields}).encode()


@pytest.mark.parametrize("answer", [
    None,
    (429, {"Retry-After": "12"}, b"{}"),
    (429, {}, b"{}"),
    (500, {}, b"{}"),
    (200, {}, b"not json"),
    (200, {}, answers(link="https://elsewhere.example/import/abc")),
    (200, {}, answers(expiresAt=1)),
    (200, {}, answers(expiresAt=True)),
    (200, {}, b'{"shareUrl": "' + b"a" * 70_000 + b'"}'),
    (302, {"Location": "https://localhost/elsewhere"}, b""),
], ids=["delivered", "busy", "busy with no time", "error", "no JSON", "another host", "lapsed", "no expiry", "too large",
        "redirect"])
def test_a_cloud_reply_equals_the_reply_of_a_personal_server(service, cloud, origin, answer):
    origin.next = [answer] if answer else []
    personal = deliver(service.root, destination="qobuz")
    origin.next = [answer] if answer else []

    reply = cloud.deliver(destination="qobuz")

    assert reply == personal
    assert len(origin.posts) == 2 and origin.posts[0] == origin.posts[1]


def test_a_list_that_the_provider_refuses_gets_the_same_refusal_without_the_providers_text(service, cloud, origin):
    refusal = (400, {}, b'{"message": "unknown destination in Sea songs"}')
    origin.next = [refusal]
    personal = refused(deliver, service.root, destination="nowhere")
    origin.next = [refusal]

    error = refused(cloud.deliver, destination="nowhere")

    # The whole refusal is the same, but for the provider's own text, which could hold a title from the list.
    assert json.loads(str(error)) == {**json.loads(str(personal)), "provider_message": None}
    assert (error.code, error.remediation) == (personal.code, personal.remediation)
    assert "Sea songs" in str(personal) and "Sea songs" not in str(error)


def test_a_cell_that_the_switch_does_not_name_refuses_as_off(cloud, start, origin):
    cloud.use(start({"soundiiz": {"cellIds": [OTHER], "allCells": False}}))

    error = refused(cloud.deliver)

    assert error.code == "CONNECTED_SOURCE_OFF" and "not available on this service" in str(error)
    assert origin.posts == []


def test_a_cell_without_a_broker_refuses_as_off_and_sends_nothing(service, origin, monkeypatch):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "hosted"}))
    monkeypatch.delenv("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", raising=False)

    assert refused(deliver, service.root).code == "CONNECTED_SOURCE_OFF" and origin.posts == []


def test_a_call_that_the_gateway_signed_nothing_for_refuses_as_off(cloud, origin):
    assert refused(cloud.deliver, signed=False).code == "CONNECTED_SOURCE_OFF" and origin.posts == []


def test_a_business_cell_refuses_by_itself(cloud, origin):
    assert refused(cloud.deliver, setting={"column": "business"}).code == "CONNECTED_SOURCE_OFF" and origin.posts == []


def test_a_cloud_cell_goes_through_the_broker_and_a_personal_server_does_not(monkeypatch):
    monkeypatch.delenv("EVERMATTER_LINK_ACQUISITION", raising=False)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    assert connected_sources.through_broker() is False

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    assert connected_sources.through_broker() is True


def test_a_cell_over_its_limit_hears_when_to_send_again(cloud, origin):
    cloud.deliver()
    cloud.deliver()

    reply = cloud.deliver()

    assert reply["outcome"] == "retry_later" and 0 < reply["retry_after_seconds"] <= 60
    assert "nothing was sent" in reply["message"] and len(origin.posts) == 2


def test_a_long_list_in_a_non_latin_script_is_delivered(cloud, origin):
    rows = [{"title": f"ზღვის ძველი სიმღერა ნომერი {n}", "artists": ["მოქცევის ცხრილები", "ნაპირის გუნდი"],
             "album": "ზამთრის ალმანახი და სხვა სიმღერები ნაპირიდან და მთებიდან"} for n in range(200)]
    assert 64 * 1024 < len(json.dumps(rows, ensure_ascii=False).encode()) < MAX_LIST_BYTES

    assert cloud.deliver(rows)["outcome"] == "delivered" and origin.posts[0]["tracklist"] == rows


def test_a_list_above_the_size_limit_is_refused_with_its_fix(cloud, origin):
    error = refused(cloud.deliver, [{"title": "a" * 1900} for _ in range(150)])

    assert error.code == "CONNECTED_SOURCE_TOO_LARGE" and "smaller lists" in error.remediation and origin.posts == []


def test_a_text_that_is_no_valid_unicode_is_named(cloud, origin):
    # The gateway signs nothing for such a text.
    error = refused(cloud.deliver, [{"title": "Neap \ud800"}], signed=False)

    assert error.code == "INVALID_ARGUMENT" and "Unicode" in str(error) and origin.posts == []


def test_a_broker_that_cannot_be_reached_says_that_nothing_went_out(cloud, origin):
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        cloud.at(closed.getsockname()[1])  # bound but not listening

        reply = cloud.deliver()

    assert reply["outcome"] == "failed" and "nothing was delivered" in reply["message"]
    assert "This service" in reply["message"] and "Soundiiz" not in reply["message"]
    assert "10.0.0.7" not in json.dumps(reply) and "8767" not in json.dumps(reply)


@pytest.fixture
def stub():
    """A broker that reads one request and then answers with `stub.reply`, or breaks the connection for b""."""
    listener = socket.create_server(("127.0.0.1", 0))
    state = SimpleNamespace(port=listener.getsockname()[1], reply=b"", requests=0, delay=0.0)

    def serve():
        while True:
            try:
                connection, _address = listener.accept()
            except OSError:
                return
            with connection:
                received = b""
                while b"\r\n\r\n" not in received or not received.endswith(b"}"):
                    received += connection.recv(65536)
                state.requests += 1
                time.sleep(state.delay)
                connection.sendall(state.reply)

    threading.Thread(target=serve, daemon=True).start()
    yield state
    listener.close()


def test_a_connection_that_breaks_during_a_delivery_is_not_sent_again(cloud, stub):
    cloud.at(stub.port)

    reply = cloud.deliver()

    assert reply["outcome"] == "failed" and "may have received" in reply["message"] and stub.requests == 1
    assert "10.0.0.7" not in json.dumps(reply)


@pytest.mark.parametrize(("status", "said"), [
    (b"403 Forbidden", "nothing was delivered"), (b"503 Service Unavailable", "nothing was delivered"),
    (b"500 Internal Server Error", "may have received"),
])
def test_a_broker_that_ends_the_request_says_whether_the_list_went_out(cloud, stub, status, said):
    cloud.at(stub.port)
    stub.reply = b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\n\r\n"

    reply = cloud.deliver()

    assert reply["outcome"] == "failed" and said in reply["message"]


def test_a_broker_from_before_this_route_leaves_the_provider_off(cloud, stub):
    cloud.at(stub.port)
    stub.reply = b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"

    assert refused(cloud.deliver).code == "CONNECTED_SOURCE_OFF"


# --- The row --------------------------------------------------------------------------------------------------------


def soundiiz(**changes) -> registry.Entry:
    (entry,) = [entry for entry in registry.pack_entries(connected_sources.PACK) if entry.key == "soundiiz"]
    return dataclasses.replace(entry, attributes={**entry.attributes, **changes})


def test_a_destination_that_is_on_for_cloud_loads():
    (row,) = connected_sources.parse([soundiiz()])

    assert row.state("hosted") == "on" and row.cloud_limits == connected_sources.CloudLimits(8, 2, 20)


def test_a_destination_that_is_on_for_cloud_names_its_limits():
    entry = soundiiz()
    attributes = {name: value for name, value in entry.attributes.items() if name != "cloud_limits"}

    with pytest.raises(registry.RegistryError, match="cloud_limits"):
        connected_sources.parse([dataclasses.replace(entry, attributes=attributes)])


@pytest.mark.parametrize("changes", [
    {"cloud_limits": {"per_minute": 8}}, {"cloud_limits": {"per_minute": 0, "cell_per_minute": 2, "cell_per_day": 20}},
    {"cloud_limits": {"per_minute": 1, "cell_per_minute": 2, "cell_per_day": 20}},
    {"item_keys": ["title", "note"]},  # a grant binds no such key
])
def test_a_destination_with_unusable_cloud_attributes_is_refused(changes):
    with pytest.raises(registry.RegistryError):
        connected_sources.parse([soundiiz(**changes)])


@pytest.mark.parametrize(("column", "told"), [("hosted", True), ("personal", False)])
def test_an_agent_on_cloud_hears_that_the_platform_switches_the_provider_on(monkeypatch, column, told):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": column}))
    monkeypatch.setenv("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "http://broker.invalid")

    (entry,) = [one for one in connected_sources.contract("destination")["providers"] if one["provider"] == "soundiiz"]

    assert entry["available_here"] and ("condition" in entry) is told


@pytest.fixture
def busy_fetches():
    """Every worker of the file and link fetches is taken."""
    pools = (client_artifacts._RETRIEVAL_WORKERS, client_artifacts._DNS_WORKERS)
    taken = [pool for pool in pools for _ in range(4) if pool.acquire(blocking=False)]
    assert len(taken) == 8
    yield
    for pool in taken:
        pool.release()


def test_lists_and_files_share_no_worker(busy_fetches, start, gateway, origin):
    assert post(start(), gateway.grant()).json()["result"] == "answered" and len(origin.posts) == 1


def test_an_address_lookup_for_a_provider_shares_no_worker_with_files(busy_fetches):
    found = RESOLVE("provider.example", 443, resolver=lambda *_: ["8.8.8.8"],
                    deadline=client_artifacts._monotonic() + 5, slots=provider_request.LOOKUPS)

    assert found == ("8.8.8.8",)


def test_a_cell_waits_longer_for_the_broker_than_a_fetch_waits_for_an_origin(cloud, stub, monkeypatch):
    monkeypatch.setattr(client_artifacts, "_TIMEOUT_SECONDS", 0.2)
    cloud.at(stub.port)
    stub.delay, stub.reply = 1.0, b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"

    # Only the broker's own answer says that nothing went out; a cell that gave up would say that it may have.
    assert "nothing was delivered" in cloud.deliver()["message"]
