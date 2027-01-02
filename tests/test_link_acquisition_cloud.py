"""link-acquisition on Cloud: a cell fetches a link through the artifact broker under a gateway-signed `acquire` grant.

The broker cases drive the real ASGI app. The cell cases run the command that `save_source` runs, the real HTTP wire to
a broker served by uvicorn, and a local TLS origin. Only DNS is stubbed (see `test_link_acquisition.origin`) and the
cell's literal broker address, which a test cannot bind. A cell serves the 2026-07-28 protocol, which the in-memory MCP
client of the personal-path tests does not speak, so the cell cases call the command as the fixture's owner.
"""

# ruff: noqa: F811 - fixtures imported from the personal-path module are redefined as test arguments
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from types import SimpleNamespace

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from duplicate_fixtures import index
from fastmcp.server import dependencies
from test_link_acquisition import (  # noqa: F401 - fixtures
    ARTICLE,
    Page,
    _needs_trafilatura,
    _pages,
    origin,
    upload_env,
)

from evermatter import (
    acquisition_broker,
    acquisition_fetch,
    acquisition_policy,
    cloud_artifact_transport,
    link_acquisition,
)
from evermatter import artifact_broker as broker_module
from evermatter import client_artifacts as artifacts
from evermatter.cloud_artifact_transport import (
    ACQUIRE_MAX_BYTES,
    ACQUIRE_PATH,
    GRANT_HEADER,
    url_digest,
)
from evermatter.governance import principal

CELL = "cell-one"


class Gateway:
    """Stands in for the Cloud gateway: signs `acquire` grants with the key that the broker trusts."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()

    @property
    def public_pem(self) -> str:
        return self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def grant(self, url: str, *, window: int = 900, **changes) -> str:
        now = int(time.time() * 1000)
        claims = {
            "v": 1, "aud": "exomem-artifact-broker", "jti": str(uuid.uuid4()), "op": "acquire", "sub": CELL,
            "url_sha256": url_digest(url), "max_bytes": ACQUIRE_MAX_BYTES, "issued_ms": now,
            "exp": now // 1000 + window, **changes,
        }
        return jwt.encode(claims, self.key, algorithm="EdDSA")


@pytest.fixture
def gateway() -> Gateway:
    return Gateway()


@pytest.fixture
def broker(origin, gateway, monkeypatch):
    monkeypatch.setattr(acquisition_broker, "ORIGIN_PORTS", frozenset({origin.port}))
    app = broker_module.ArtifactBroker(gateway.public_pem)
    yield app
    app.acquisition.executor.shutdown(wait=False, cancel_futures=True)


def _acquire(app, grant: str, url: str, *, max_bytes: int = ACQUIRE_MAX_BYTES, setting: dict | None = None):
    body = {"url": url, "cell": CELL, "max_bytes": max_bytes, **({"setting": setting} if setting else {})}

    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://broker") as client:
            return await client.post(
                ACQUIRE_PATH, json=body,
                headers={"Authorization": f"Bearer {grant}"})

    return asyncio.run(call())


# --- the broker ----------------------------------------------------------------------------------------------


def test_the_fleet_counters_are_served_only_on_the_metrics_app(broker):
    """Failure caught: `/metrics` back on the port every cell reaches, handing each cell the fleet's saturation counters."""
    async def get(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://broker") as client:
            return await client.get("/metrics")

    assert asyncio.run(get(broker)).status_code == 404
    served = asyncio.run(get(broker_module.MetricsApp(broker)))
    assert served.status_code == 200 and "evermatter_artifact_broker_acquire_saturated" in served.text


def test_the_broker_refuses_a_grant_signed_for_another_address(broker, gateway, origin):
    origin.serve("/article", ARTICLE)

    response = _acquire(broker, gateway.grant(origin.url("/other")), origin.url("/article"))

    assert response.status_code == 403
    assert origin.requests == []


def test_the_broker_matches_the_digest_of_the_given_string_then_drops_the_fragment(broker, gateway, origin):
    origin.serve("/article", ARTICLE)
    given = origin.url("/article#part")

    response = _acquire(broker, gateway.grant(given), given)

    assert response.status_code == 200 and response.content == ARTICLE
    assert [path for path, _agent in origin.requests if path.startswith("/article")] == ["/article"]


def test_the_broker_refuses_a_grant_it_has_already_used(broker, gateway, origin):
    origin.serve("/article", ARTICLE)
    grant = gateway.grant(origin.url("/article"))

    first = _acquire(broker, grant, origin.url("/article"))
    again = _acquire(broker, grant, origin.url("/article"))

    assert (first.status_code, again.status_code) == (200, 403)
    assert [path for path, _agent in origin.requests].count("/article") == 1


def test_a_full_used_grant_table_ends_busy_and_leaves_file_grants_alone(
        broker, gateway, origin, monkeypatch):
    origin.serve("/article", ARTICLE)
    broker.acquisition.grants.capacity = 1
    assert _acquire(broker, gateway.grant(origin.url("/article")), origin.url("/article")).status_code == 200

    full = _acquire(broker, gateway.grant(origin.url("/article")), origin.url("/article"))
    metrics = broker.acquisition.metrics().decode()

    assert full.status_code == 503 and full.json()["cause"] == "busy"
    assert 'evermatter_artifact_broker_acquire_saturated{pool="grants"} 1' in metrics
    file_grant = jwt.encode({
        "v": 1, "aud": "exomem-artifact-broker", "sub": CELL, "op": "save_evidence", "jti": str(uuid.uuid4()),
        "issued_ms": int(time.time() * 1000), "exp": int(time.time()) + 60,
        "handles": [cloud_artifact_transport.descriptor_digest({"file_id": "f", "download_url": "https://files.example/a"})],
        "max_files": 8, "max_bytes": 104857600,
    }, gateway.key, algorithm="EdDSA")
    file = {"file_id": "f", "download_url": "https://files.example/a"}
    assert broker.claim(file_grant, {"file": file, "index": 0, "cell": CELL, "operation": "save_evidence"}) is not None


def test_the_broker_repeats_a_short_throttle_under_the_one_grant_use(broker, gateway, origin):
    origin.serve_in_turn("/article", Page(429, b"", {"Retry-After": "0"}), Page(200, ARTICLE))

    response = _acquire(broker, gateway.grant(origin.url("/article")), origin.url("/article"))

    assert response.status_code == 200
    assert [path for path, _agent in origin.requests].count("/article") == 2


def test_the_broker_aborts_a_body_over_the_cap_the_cell_sent(broker, gateway, origin):
    origin.serve("/article", ARTICLE)

    response = _acquire(broker, gateway.grant(origin.url("/article")), origin.url("/article"), max_bytes=len(ARTICLE) - 1)

    assert response.status_code == 502 and response.json()["cause"] == "too_large"


def test_a_job_ends_busy_when_no_slot_frees_before_the_grant_window_ends(broker, gateway, origin, monkeypatch):
    origin.serve("/article", ARTICLE)
    broker.acquisition.pools = acquisition_broker.Pools(small=1, large=1)

    async def call():
        assert await broker.acquisition.pools.take("small", timeout=1)  # the only small slot stays taken
        grant = gateway.grant(origin.url("/article"), window=2)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=broker), base_url="http://broker") as client:
            return await client.post(
                ACQUIRE_PATH, json={"url": origin.url("/article"), "cell": CELL, "max_bytes": ACQUIRE_MAX_BYTES},
                headers={"Authorization": f"Bearer {grant}"})

    response = asyncio.run(call())

    assert response.status_code == 503 and response.json()["cause"] == "busy"
    assert 'evermatter_artifact_broker_acquire_saturated{pool="small"} 1' in broker.acquisition.metrics().decode()
    assert origin.requests == []


def test_attachment_fetches_still_get_a_slot_while_every_acquisition_slot_is_taken(broker, gateway):
    async def hold_every_slot():
        pools = broker.acquisition.pools
        for name in ("small", "large"):
            for _ in range(pools.slots[name]):
                assert await pools.take(name, timeout=1)

    asyncio.run(hold_every_slot())
    file = {"file_id": "f", "download_url": "https://files.example/a"}
    grant = jwt.encode({
        "v": 1, "aud": "exomem-artifact-broker", "sub": CELL, "op": "save_source", "jti": str(uuid.uuid4()),
        "issued_ms": int(time.time() * 1000), "exp": int(time.time()) + 60,
        "handles": [cloud_artifact_transport.descriptor_digest(file)], "max_files": 8, "max_bytes": 104857600,
    }, gateway.key, algorithm="EdDSA")

    assert broker.claim(grant, {"file": file, "index": 0, "cell": CELL, "operation": "save_source"}) is not None


def test_a_redirect_to_another_origin_gets_that_origins_site_policy_read_first(broker, gateway, origin):
    origin.serve("/go", b"", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    response = _acquire(broker, gateway.grant(origin.url("/go")), origin.url("/go"))

    assert response.status_code == 200
    # The same local server answers for both origins: one robots.txt read for each of them.
    assert [path for path, _agent in origin.requests].count("/robots.txt") == 2


def test_a_redirect_to_an_origin_that_asks_not_to_be_fetched_is_refused_before_the_body(broker, gateway, origin):
    origin.serve("/robots.txt", b"User-agent: Evermatter\nDisallow: /article\n", content_type="text/plain")
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    response = _acquire(broker, gateway.grant(origin.url("/go")), origin.url("/go"))

    assert response.status_code == 502 and response.json()["cause"] == "robots"
    assert [path for path, _agent in origin.requests].count("/robots.txt") == 2


def test_the_broker_refuses_a_site_reservation_whatever_the_cells_column(broker, gateway, origin):
    """The broker's cost lands on the cloud, which never records a reservation."""
    origin.serve(
        "/.well-known/tdmrep.json", b'[{"location": "/", "tdm-reservation": 1}]', content_type="application/json")
    origin.serve("/article", ARTICLE)

    response = _acquire(broker, gateway.grant(origin.url("/article")), origin.url("/article"))

    assert response.status_code == 502 and response.json()["cause"] == "tdm_reserved"


def test_the_broker_refuses_a_cell_that_asks_for_a_column_that_records_reservations(broker, gateway, origin):
    origin.serve("/article", ARTICLE)

    response = _acquire(
        broker, gateway.grant(origin.url("/article")), origin.url("/article"), setting={"column": "personal"})

    assert response.status_code == 403
    assert origin.requests == []


def test_the_broker_aborts_a_feed_stream_at_the_rows_cap(broker, gateway, origin):
    """The request cap is the largest a candidate row allows; the broker still enforces the picked row's own cap."""
    origin.serve("/feed.xml", b"a" * (5 * 1024 * 1024), content_type="application/rss+xml")
    origin.serve("/over.xml", b"a" * (5 * 1024 * 1024 + 1), content_type="application/rss+xml")

    at = _acquire(broker, gateway.grant(origin.url("/feed.xml")), origin.url("/feed.xml"))
    over = _acquire(broker, gateway.grant(origin.url("/over.xml")), origin.url("/over.xml"))

    assert at.status_code == 200
    assert over.status_code == 502 and over.json()["cause"] == "too_large"
    # The origin's signals still reach the cell through the failure, so it can name the cap its row set.
    assert over.headers["x-exomem-origin-status"] == "200"
    assert over.headers["x-exomem-origin-content-type"] == "application/rss+xml"


def _save(upload_env, arguments: dict) -> dict:
    """The reply of `save_source(title, url)` for the fixture's owner."""
    vault, who, *_ = upload_env
    index(vault)  # the catalogue that answers "already saved?"
    with principal.request_scope(who):
        return link_acquisition.acquire(vault, title=arguments["title"], url=arguments["url"])


# --- a cell through the wire -------------------------------------------------------------------------------


@pytest.fixture
def cell(upload_env, broker, gateway, monkeypatch):
    """A Cloud cell whose broker is served over real HTTP. `cell.sign(url)` sets the grant the next call arrives with."""
    server = uvicorn.Server(uvicorn.Config(broker, host="127.0.0.1", port=0, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "the broker did not start"
    port = server.servers[0].sockets[0].getsockname()[1]

    class Local(cloud_artifact_transport._PrivateConnection):
        def connect(self) -> None:  # the cell's literal address is a cluster IP; the test broker listens here
            self.host, self.port = "127.0.0.1", port
            super().connect()

    def _no_egress(real):
        def guard(*args, **kw):
            # A cell has no public egress: every fetch — item or site policy — is the broker's. A
            # direct call on the job's thread marks a path a real Cloud deployment could not take.
            # The broker runs in this process and still fetches from its own worker threads.
            if threading.current_thread().name == "exomem-link-acquirer":
                raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the cell has no public egress", cause="dns")
            return real(*args, **kw)
        return guard

    monkeypatch.setattr(acquisition_fetch, "fetch_item", _no_egress(acquisition_fetch.fetch_item))
    monkeypatch.setattr(acquisition_fetch, "site_policy", _no_egress(acquisition_fetch.site_policy))
    monkeypatch.setattr(acquisition_fetch, "final_site_policy", _no_egress(acquisition_fetch.final_site_policy))

    grant = {"value": None}
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "cell-bearer-" + "x" * 40)
    monkeypatch.setenv("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "http://10.0.0.7:8767")
    monkeypatch.setattr(cloud_artifact_transport, "_PrivateConnection", Local)
    monkeypatch.setattr(dependencies, "get_access_token", lambda: SimpleNamespace(claims={"sub": CELL, "iss": "exomem-cloud-cell"}))
    monkeypatch.setattr(
        dependencies, "get_http_headers", lambda **_kw: {GRANT_HEADER: grant["value"]} if grant["value"] else {})
    try:
        yield SimpleNamespace(
            sign=lambda url, **changes: grant.update(value=gateway.grant(url, **changes)),
            withhold=lambda: grant.update(value=None))
    finally:
        server.should_exit = True
        thread.join(5)


@_needs_trafilatura
def test_a_cell_saves_an_article_through_the_broker(cell, broker, origin, upload_env):
    origin.serve("/article", ARTICLE)
    arguments = {"title": "Notes on tides", "url": origin.url("/article")}
    cell.sign(arguments["url"])

    reply = _save(upload_env, arguments)

    assert (reply["outcome"], reply["text"]) == ("saved", "ready")
    (page,) = _pages(upload_env[0])
    assert "neap tide" in page.read_text(encoding="utf-8")
    assert page.with_suffix("").read_bytes() == ARTICLE
    assert broker.acquisition.pools.in_use == {"small": 0, "large": 0}


@pytest.mark.parametrize(("declared", "ending"), [("image/png", "png"), ("image/jpeg", "png")])
def test_a_cell_keeps_a_picture_through_the_broker(cell, origin, upload_env, declared, ending):
    """The broker passes the type that the site names, and the cell takes the type from the bytes."""
    body = b"\x89PNG\r\n\x1a\n" + bytes(64)
    origin.serve("/media/chart.png", body, content_type=declared)
    arguments = {"title": "High water by month", "url": origin.url("/media/chart.png")}
    cell.sign(arguments["url"])

    reply = _save(upload_env, arguments)

    assert reply["outcome"] == "saved"
    (page,) = _pages(upload_env[0], f".{ending}.md")
    assert page.with_suffix("").read_bytes() == body


@_needs_trafilatura
def test_a_page_save_completes_while_the_vaults_podcast_download_is_in_progress(cell, broker, origin, upload_env):
    """The lane covers only the in-cluster copy: a large download in flight never blocks a page save in the same vault."""
    big = acquisition_policy.SMALL_LANE_BYTES + 1
    origin.serve("/episode", ARTICLE, content_type="audio/mpeg", declared_length=big)
    origin.serve("/article", ARTICLE)
    hold = threading.Event()
    origin.body_holds["/episode"] = hold
    episode_url = origin.url("/episode")
    cell.sign(episode_url)
    podcast = threading.Thread(
        target=_save, args=(upload_env, {"title": "Episode", "url": episode_url}), daemon=True)
    podcast.start()
    deadline = time.monotonic() + 20
    while broker.acquisition.pools.in_use["large"] < 1 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert broker.acquisition.pools.in_use["large"] == 1  # the podcast download is in progress mid-stream

    cell.sign(origin.url("/article"))
    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"
    hold.set()
    podcast.join(30)


def test_an_origin_throttle_reaches_the_cell_as_a_retry_hint(cell, origin, upload_env):
    origin.serve("/slow", b"", status=429, headers={"Retry-After": "120"})
    cell.sign(origin.url("/slow"))

    reply = _save(upload_env, {"title": "Slow", "url": origin.url("/slow")})

    assert (reply["outcome"], reply["retry_after_ms"]) == ("failed", 120_000)
    assert [path for path, _agent in origin.requests].count("/slow") == 1


def test_a_feed_over_its_rows_cap_is_refused_naming_the_cap(cell, origin, upload_env):
    origin.serve("/feed.xml", b"a" * (5 * 1024 * 1024 + 1), content_type="application/rss+xml")
    cell.sign(origin.url("/feed.xml"))

    reply = _save(upload_env, {"title": "Long feed", "url": origin.url("/feed.xml")})

    assert reply["outcome"] == "refused" and "5 MiB" in reply["reason"]


def test_a_job_whose_grant_predates_a_broker_restart_ends_failed_with_the_restart_failure(
        cell, broker, origin, upload_env):
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/article"))
    broker.started_ms = int(time.time() * 1000) + 60_000  # the broker restarted after the gateway signed the grant

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "failed" and reply["reason"] == "the service restarted; call again"
    assert reply["retry_after_ms"] > 0 and origin.requests == []


def test_a_hosted_cell_under_a_tdmrep_rule_keeps_only_the_link(cell, origin, upload_env):
    """The hosted column's own answer: the broker ends the fetch and the cell files the link alone."""
    origin.serve(
        "/.well-known/tdmrep.json", b'[{"location": "/", "tdm-reservation": 1}]', content_type="application/json")
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/article"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "this site reserves its pages")
    assert not _pages(upload_env[0])  # the citation record alone is filed; no HTML original


def test_a_cloud_cell_refuses_a_record_reservation_column_before_fetching(
        cell, origin, upload_env, monkeypatch):
    """A hand-set column whose pack reservation is `record` is refused before the broker or origin is called."""
    _set_setting(monkeypatch, {"column": "personal"})
    reserved = ARTICLE.replace(b"</head>", b'<meta name="tdm-reservation" content="1"></head>')
    origin.serve("/article", reserved)
    cell.sign(origin.url("/article"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["reason"]) == ("failed", "this service's link-acquisition setting is malformed")
    assert "EVERMATTER_LINK_ACQUISITION" in reply["diagnostics"]["setting"]
    assert origin.requests == []
    assert not _pages(upload_env[0])


@pytest.mark.parametrize("extra", [
    {"content": "  \n"},
    {"files": []},
    {"options": {}},
    {"content": None, "files": None, "options": None},
])
def test_the_cell_reads_the_fetch_trigger_the_way_the_gateway_signs_it(cell, origin, upload_env, extra):
    """Null, blank, empty-list and empty-object shapes still ask for a fetch: the grant is used for the URL alone."""
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/article"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article"), **extra})

    assert reply["outcome"] == "saved"


def test_a_cell_without_a_grant_refuses_and_fetches_nothing(cell, origin, upload_env):
    origin.serve("/article", ARTICLE)
    cell.withhold()

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "refused" and "save the text with content and keep url" in reply["next_step"]
    assert origin.requests == [] and not _pages(upload_env[0])


@_needs_trafilatura
@pytest.mark.parametrize("signed", [True, False])
def test_a_cell_refuses_a_call_for_all_comments_before_it_looks_at_the_grant(cell, origin, upload_env, signed):
    origin.serve("/article", ARTICLE)
    url = origin.url("/article")
    cell.sign(url) if signed else cell.withhold()

    def ask() -> dict:
        vault, who, *_ = upload_env
        with principal.request_scope(who):
            return link_acquisition.acquire(vault, title="Notes on tides", url=url, comments="all")

    reply = ask()

    assert reply["outcome"] == "refused" and "comments are not read on Evermatter Cloud" in reply["reason"]
    assert url in reply["next_step"] and "'all'" not in reply["next_step"]
    assert origin.requests == [] and not _pages(upload_env[0])

    cell.sign(url)
    assert _save(upload_env, {"title": "Notes on tides", "url": url})["outcome"] == "saved"
    assert ask() == reply  # a link that is saved already gets the same answer


def test_the_cell_checks_the_address_bound_before_it_looks_for_a_grant(cell, upload_env):
    cell.withhold()
    url = "https://site.example/a?" + "x" * link_acquisition.MAX_URL_CHARS

    with pytest.raises(ValueError, match="URL_TOO_LONG: shorten the address .remove tracking parameters. or save the text with content"):
        _save(upload_env, {"title": "Long address", "url": url})



# --- round 4: the row applies to every hop's host, and the cell picks the lane from the head ---------------


def _set_setting(monkeypatch, setting: dict) -> None:
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps(setting))


def test_a_cross_origin_redirect_saves_with_no_cell_egress(cell, upload_env, origin):
    """The broker reads the final origin's robots.txt and tdmrep.json; the cell's gate must not try again."""
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/go"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "saved"
    # The broker read the site policy of the first and the final origin.
    assert [path for path, _agent in origin.requests].count("/robots.txt") == 2


def test_a_redirect_onto_a_host_the_setting_keeps_link_only_files_only_the_link(
        cell, upload_env, origin, monkeypatch):
    """The broker applies the row at each hop: the link-only hop target is never asked for its page."""
    _set_setting(monkeypatch, {"hosts": {"127.0.0.1": "link-only"}})
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/go"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "saved_link_only"
    assert "/article" not in [path for path, _agent in origin.requests]


def test_a_link_only_row_on_cloud_reads_no_body(cell, upload_env, origin, monkeypatch):
    """A row the cell does not fetch gets a cap of 0: the broker stages no body and none is sent."""
    _set_setting(monkeypatch, {"routes": {"page-capture": "link-only"}})
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/article"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved_link_only"
    # The head still answered the row, but no fetched original was staged or filed —
    # only the `.md` citation record exists under Sources.
    originals = [p for p in (upload_env[0] / "Knowledge Base" / "Sources").rglob("*")
                 if p.is_file() and not p.name.endswith(".md")]
    assert originals == []


def test_a_large_item_waits_for_the_large_lane_and_saves(cell, upload_env, origin, monkeypatch):
    """The cell learns the size from the broker's head, then waits for the large lane instead of failing busy."""
    from evermatter import acquisition_policy

    monkeypatch.setattr(acquisition_policy, "SMALL_LANE_BYTES", 10)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.5)
    origin.serve("/article", ARTICLE, declared_length=len(ARTICLE))
    acquirer = link_acquisition.acquirer_for(upload_env[0])
    assert acquirer._large.acquire(timeout=1)
    cell.sign(origin.url("/article"))
    try:
        first = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})
        assert first["outcome"] == "still_working"
    finally:
        acquirer._large.release()

    reply = first
    for _ in range(200):
        if reply["outcome"] != "still_working":
            break
        time.sleep(0.05)
        reply = link_acquisition.read_reply(upload_env[0], first["ref"], upload_env[1])
    assert reply["outcome"] == "saved"


def test_a_cell_at_its_slot_cap_is_answered_busy_while_another_cell_gets_a_slot(broker, gateway, origin):
    """The broker's per-cell cap is the backstop to the cell's own bound: over it, busy with a retry hint."""
    origin.serve("/article", ARTICLE)

    async def call(cell: str):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=broker), base_url="http://broker") as client:
            return await client.post(
                ACQUIRE_PATH, json={"url": origin.url("/article"), "cell": cell, "max_bytes": ACQUIRE_MAX_BYTES},
                headers={"Authorization": f"Bearer {gateway.grant(origin.url('/article'), sub=cell)}"})

    async def scenario():
        pools = broker.acquisition.pools
        cap = broker.acquisition.per_cell
        for _ in range(cap):
            assert await pools.take("small", timeout=1, sub=CELL, per_cell=cap)
        # A slot moving to the large pool gives its small one first: the move is allowed at the cap.
        pools.give("small", CELL)
        assert await pools.take("large", timeout=1, sub=CELL, per_cell=cap)
        assert pools.cell_use[CELL] == cap
        at_cap = await call(CELL)
        other = await call("cell-two")
        return at_cap, other

    at_cap, other = asyncio.run(scenario())
    assert at_cap.status_code == 503 and at_cap.json()["cause"] == "busy"
    assert other.status_code == 200


def test_a_promoting_fetch_holds_no_small_slot_while_it_waits_for_a_large_one(broker, gateway, origin):
    """A promote releases its small slot before the large wait: waiting audio never blocks a page fetch."""
    origin.serve(
        "/episode", ARTICLE, content_type="audio/mpeg",
        declared_length=acquisition_policy.SMALL_LANE_BYTES + 1)
    origin.serve("/article", ARTICLE)
    pools = broker.acquisition.pools

    async def scenario():
        async def call(url: str):
            return await client.post(
                ACQUIRE_PATH, json={"url": url, "cell": CELL, "max_bytes": ACQUIRE_MAX_BYTES},
                headers={"Authorization": f"Bearer {gateway.grant(url)}"})

        for _ in range(pools.slots["large"]):
            assert await pools.take("large", timeout=1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=broker), base_url="http://broker") as client:
            big = asyncio.create_task(call(origin.url("/episode")))
            for _ in range(200):
                await asyncio.sleep(0.05)
                if pools.waiting["large"]:
                    break
            # The head is read and the large pool is full: the waiter has already freed its small slot.
            assert pools.waiting["large"] >= 1
            assert pools.in_use["small"] == 0
            page = await call(origin.url("/article"))
            big.cancel()
            return page

    page = asyncio.run(scenario())
    assert page.status_code == 200 and page.content == ARTICLE


def test_a_queue_of_large_waits_holds_no_worker(monkeypatch, origin, gateway):
    """More large waiters than the executor has workers, and a page fetch still runs: the wait holds no thread."""
    monkeypatch.setenv(acquisition_broker.SMALL_SLOTS_ENV, "2")
    monkeypatch.setenv(acquisition_broker.LARGE_SLOTS_ENV, "1")
    monkeypatch.setenv(acquisition_broker.PER_CELL_ENV, "20")
    monkeypatch.setattr(acquisition_broker, "ORIGIN_PORTS", frozenset({origin.port}))
    app = broker_module.ArtifactBroker(gateway.public_pem)
    big = acquisition_policy.SMALL_LANE_BYTES + 1
    origin.serve("/episode", ARTICLE, content_type="audio/mpeg", declared_length=big)
    origin.body_holds["/episode"] = threading.Event()  # the first download stays open mid-stream, holding the one large slot
    origin.serve("/article", ARTICLE)

    async def scenario():
        async def call(url: str):
            return await client.post(
                ACQUIRE_PATH, json={"url": url, "cell": CELL, "max_bytes": ACQUIRE_MAX_BYTES},
                headers={"Authorization": f"Bearer {gateway.grant(url)}"})

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://broker") as client:
            # The query strings only make each grant's address distinct; the handler serves `/episode` for all of them.
            urls = [origin.url(f"/episode?{number}") for number in range(5)]
            waiters = [asyncio.create_task(call(url)) for url in urls]
            for _ in range(400):
                await asyncio.sleep(0.05)
                if app.acquisition.pools.waiting["large"] >= 4:
                    break
            # One large slot streams, four waits park on the loop: the small pool is idle and the
            # executor's three workers are not parked in a wait, so the page fetch runs at once.
            assert app.acquisition.pools.waiting["large"] >= 4
            page = await asyncio.wait_for(call(origin.url("/article")), timeout=20)
            for waiter in waiters:
                waiter.cancel()
            return page

    try:
        page = asyncio.run(scenario())
    finally:
        app.acquisition.executor.shutdown(wait=False, cancel_futures=True)
    assert page.status_code == 200 and page.content == ARTICLE


def test_five_saves_from_one_vault_hold_at_most_the_lane_bound_at_the_broker(
        cell, upload_env, origin, monkeypatch, gateway):
    """One vault caps its in-flight broker calls at the old lane bound: jobs over it wait in their threads."""
    real = cloud_artifact_transport.stage_cloud_acquisition
    in_flight = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def counted(*args, **kw):
        with lock:
            in_flight["now"] += 1
            in_flight["peak"] = max(in_flight["peak"], in_flight["now"])
        time.sleep(0.05)  # stretches each call so jobs that could overlap do
        try:
            return real(*args, **kw)
        finally:
            with lock:
                in_flight["now"] -= 1

    monkeypatch.setattr(cloud_artifact_transport, "stage_cloud_acquisition", counted)
    monkeypatch.setattr(cloud_artifact_transport, "acquire_grant", gateway.grant)  # each job signs its own grant
    # The write boundary's parked-writer bounds and answer-budget wait are separate caps; raise them
    # so the lane bound is the one this test measures.
    monkeypatch.setenv("EVERMATTER_SAVE_ABSORB_PER_LOGIN", "8")
    monkeypatch.setenv("EVERMATTER_SYNC_WORKERS", "16")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_BUDGET_MS", "15000")
    monkeypatch.setenv("EVERMATTER_SAVE_ANSWER_CEILING_MS", "30000")
    origin.hold = threading.Event()
    urls = []
    for number in range(5):
        origin.serve(f"/article{number}", ARTICLE)
        urls.append(origin.url(f"/article{number}"))
    vault, who, *_ = upload_env
    index(vault)

    replies: list[dict] = []
    def save(url: str) -> None:
        with principal.request_scope(who):
            replies.append(link_acquisition.acquire(vault, title="Notes on tides", url=url))

    threads = [threading.Thread(target=save, args=(url,), daemon=True) for url in urls]
    for thread in threads:
        thread.start()
    time.sleep(2)  # every job has started; over-cap jobs are waiting on their lane in their own threads
    origin.hold.set()
    for thread in threads:
        thread.join(60)

    assert in_flight["peak"] <= 2
    assert [reply["outcome"] for reply in replies] == ["saved"] * 5, replies


def test_a_broker_that_emits_the_renamed_headers_still_saves(cell, upload_env, origin, monkeypatch):
    """Every reader goes through wire_headers: a head spelled `x-evermatter-*` parses exactly the same."""
    real_head = acquisition_broker.artifact_head_headers
    real_origin = acquisition_broker._origin_headers
    # The broker writes both spellings; drop the legacy ones so only the renamed spelling reaches the cell.
    monkeypatch.setattr(acquisition_broker, "artifact_head_headers", lambda staged: [
        (name, value) for name, value in real_head(staged) if not name.startswith(b"x-exomem-")])
    monkeypatch.setattr(acquisition_broker, "_origin_headers", lambda status, headers: [
        (name, value) for name, value in real_origin(status, headers) if not name.startswith(b"x-exomem-")])
    monkeypatch.setattr(acquisition_broker, "ORIGIN_URL_HEADER", "x-evermatter-origin-url")
    origin.serve("/article", ARTICLE)
    cell.sign(origin.url("/article"))

    reply = _save(upload_env, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"


def test_a_bad_pool_setting_refuses_the_broker_at_start(monkeypatch):
    monkeypatch.setenv(acquisition_broker.SMALL_SLOTS_ENV, "soon")

    with pytest.raises(ValueError, match=acquisition_broker.SMALL_SLOTS_ENV):
        acquisition_broker._setting(acquisition_broker.SMALL_SLOTS_ENV, 4)
