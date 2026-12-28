"""connected-sources: `record_memory` refreshes a collection from a source and delivers a list to a destination.

Every refresh runs through the served tool path (`writer_lease.invoke_command`) against a local TLS origin that selects
listens the way the provider's server does: `listened_at > min_ts` in ascending order, `count` at most, returned
newest first. Only DNS is stubbed, because a test origin has no public address. Every listen and track is invented.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import dataclasses
import datetime
import ipaddress
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from test_collection_store_s1_gate import _until
from test_collection_store_service import (  # noqa: F401 - the served vault fixture
    OWNER,
    call,
    published,
    service,
)

from evermatter import client_artifacts, connected_sources, envelope, preserve, prominence
from evermatter.cli_ops import OpError
from evermatter.collection_store import importer
from evermatter.governance.principal import request_scope
from evermatter.structured_collections import CollectionError
from evermatter.vocabulary import registry

ACCOUNT = "river-listener"
T0 = 1_765_000_000  # 2025-12-06T05:46:40Z


def listen(at: int, msid: str, artist: str = "The Tide Tables", track: str = "Neap") -> dict:
    return {
        "listened_at": at, "inserted_at": at + 5, "recording_msid": msid, "user_name": ACCOUNT,
        "track_metadata": {
            "artist_name": artist, "track_name": track, "release_name": "Almanac",
            "additional_info": {"submission_client": "test scrobbler"},
            "mbid_mapping": {"recording_mbid": f"rec-{msid}", "release_mbid": "rel-1", "artist_mbids": ["art-1"]},
        },
    }


class Origin:
    """The provider: a user's listens, and a list destination that records each body it receives."""

    def __init__(self) -> None:
        self.listens: list[dict] = []
        self.requests: list[str] = []
        self.posts: list[dict] = []
        #: The status and headers to answer for the next requests, in turn, before the normal answer resumes.
        self.next: list[tuple[int, dict[str, str], bytes]] = []
        self.port = 0
        self.expires_at = int(time.time()) + 86_400
        #: While set, each GET waits here before it answers, as a provider that keeps a request open does.
        self.stall: threading.Event | None = None
        #: The count requests, kept apart from the listens requests, and the answers to give them first.
        self.counts: list[str] = []
        self.count_next: list[tuple[int, dict[str, str], bytes]] = []
        #: The count the provider reports; None reports how many listens it holds.
        self.count: int | None = None
        #: The oldest listen time the provider names; None names its oldest held listen.
        self.oldest: int | None = None

    def page(self, query: dict[str, list[str]]) -> bytes:
        count = int(query.get("count", ["25"])[0])
        if "min_ts" in query:
            bound = int(query["min_ts"][0])
            chosen = sorted((item for item in self.listens if item["listened_at"] > bound),
                            key=lambda item: item["listened_at"])[:count]
        else:
            chosen = sorted(self.listens, key=lambda item: -item["listened_at"])[:count]
        chosen = sorted(chosen, key=lambda item: -item["listened_at"])
        # The provider names its oldest listen on every page, and 0 when the account has none.
        times = [item["listened_at"] for item in self.listens if isinstance(item.get("listened_at"), int)]
        oldest = min(times, default=0) if self.oldest is None else self.oldest
        return json.dumps({"payload": {"count": len(chosen), "user_id": ACCOUNT, "listens": chosen,
                                       "oldest_listen_ts": oldest}}).encode()

    def listen_count(self) -> bytes:
        count = len(self.listens) if self.count is None else self.count
        return json.dumps({"payload": {"count": count}, "user_id": ACCOUNT}).encode()


@pytest.fixture
def origin(tmp_path, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Disposable provider")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
        # A day, not an hour: the listening scale probe drives this origin for longer than an hour, and an expired
        # certificate fails every later refresh as an unreadable provider.
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(
            [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "origin.crt", tmp_path / "origin.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: ("127.0.0.1",))
    served = Origin()

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for header, value in (headers or {}).items():
                self.send_header(header, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - http.server's handler name
            if urlsplit(self.path).path.endswith("/listen-count"):
                served.counts.append(self.path)
                if served.count_next:
                    status, headers, payload = served.count_next.pop(0)
                    self._answer(status, payload, headers)
                else:
                    self._answer(200, served.listen_count())
                return
            served.requests.append(self.path)
            if served.stall is not None:
                served.stall.wait(60)
            if served.next:  # a queued answer replaces the provider's own for one request
                status, headers, payload = served.next.pop(0)
                self._answer(status, payload, headers)
                return
            parts = urlsplit(self.path)
            if unquote(parts.path.split("/")[3]) != ACCOUNT:
                self._answer(404, b'{"code": 404, "error": "Cannot find user"}')
                return
            self._answer(200, served.page(parse_qs(parts.query)))

        def do_POST(self):  # noqa: N802 - http.server's handler name
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            served.posts.append(body)
            if served.next:
                status, headers, payload = served.next.pop(0)
                self._answer(status, payload, headers)
                return
            # The link lasts a day from now, as the provider's does, so the delivered link is still usable.
            self._answer(200, json.dumps({"status": "success", "nbTracks": len(body["tracklist"]),
                                          "shareUrl": "https://localhost/import/abc",
                                          "expiresAt": served.expires_at}).encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    served.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    shipped = connected_sources.rows()
    local = tuple(
        dataclasses.replace(
            row, url=row.url.replace(f"https://{row.host}", f"https://localhost:{served.port}"), host="localhost",
            count_url=row.count_url.replace(f"https://{row.host}", f"https://localhost:{served.port}"),
            port=served.port, interval_ms=0, **({"page_size": 3, "max_pages": 2, "overlap_seconds": 25}
                                                if row.role == "source" else {}))
        for row in shipped)
    monkeypatch.setattr(connected_sources, "rows", lambda: local)
    try:
        yield served
    finally:
        if served.stall is not None:
            served.stall.set()
        server.shutdown()
        server.server_close()


@pytest.fixture
def silent(tmp_path, monkeypatch):
    """The owner's balanced setting, where proactive_capture is silent, so a first refresh may create its collection."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    prominence.write_prominence("balanced")
    assert envelope.active()["proactive_capture"] == "silent"


def refresh(root, **connection):
    return call(root, "record_memory", action="refresh_source", connection=connection)


def plays(root, collection):
    reply = call(root, "record_memory", action="query", collection=collection,
                 query={"version": 1, "select": ["listened_at", "recording_msid", "artist", "recording_mbid"],
                        "page": {"limit": 1000}})
    return sorted((row["listened_at"], row["recording_msid"], row["artist"], row["recording_mbid"])
                  for row in reply["rows"])


def evidence(root):
    return sorted((root / "Knowledge Base/Evidence/connected-sources/listenbrainz").glob("*.json"))


def refused(function, *args, **kwargs) -> OpError:
    with pytest.raises(OpError) as error:
        function(*args, **kwargs)
    return error.value


# --- Refreshing -----------------------------------------------------------------------------------------------------


def test_a_first_refresh_creates_the_collection_and_a_second_finds_nothing_new(service, origin, silent):
    origin.listens = [listen(T0 + 60 * n, f"m{n}") for n in range(2)]

    first = refresh(service.root, provider="listenbrainz", account=ACCOUNT)

    assert (first["outcome"], first["message"]) == (
        "refreshed", "The new ListenBrainz items are saved; their import added 2 rows."), first
    assert first["saved_to_vault"] is True
    rows = plays(service.root, first["collection"])
    assert [(at, msid, mbid) for at, msid, _artist, mbid in rows] == [
        ("2025-12-06T05:46:40Z", "m0", "rec-m0"), ("2025-12-06T05:47:40Z", "m1", "rec-m1")]
    (kept,) = evidence(service.root)
    # Oldest first: an import that stops part-way never leaves a stored item newer than one it missed.
    assert [item["recording_msid"] for item in json.loads(kept.read_bytes())["items"]] == ["m0", "m1"]

    again = refresh(service.root, provider="listenbrainz")

    assert again["outcome"] == "up_to_date" and len(evidence(service.root)) == 1
    assert again["saved_to_vault"] is False


def test_listens_that_share_a_second_across_pages_are_all_imported(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    # Page size is 3 here: the third and fourth new listens share one second across the page boundary.
    origin.listens += [listen(T0 + 10, "a"), listen(T0 + 20, "b"), listen(T0 + 30, "c"), listen(T0 + 30, "d")]

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", reply
    assert {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])} == {
        "seed", "a", "b", "c", "d"}


def test_a_refresh_cut_short_by_the_page_cap_continues_with_no_gap(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens += [listen(T0 + 10 * n, f"n{n}") for n in range(1, 10)]

    replies = [refresh(service.root, provider="listenbrainz")]
    while replies[-1]["more_available"] and len(replies) < 6:
        replies.append(refresh(service.root, provider="listenbrainz"))

    assert replies[0]["more_available"] is True and replies[-1]["more_available"] is False
    assert len(plays(service.root, created["collection"])) == 10


def test_a_late_listen_inside_the_overlap_is_imported(service, origin, silent):
    origin.listens = [listen(T0, "first"), listen(T0 + 60, "later")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens.append(listen(T0 + 50, "offline"))  # submitted late, with its own past time, inside the overlap

    refresh(service.root, provider="listenbrainz")

    assert "offline" in {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])}


def test_malformed_listens_on_a_page_do_not_stop_the_valid_ones(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    odd_id = listen(T0 + 10, "odd")
    odd_id["recording_msid"] = ["not", "an", "id"]
    odd_time = listen(T0 + 15, "late-string")
    odd_time["listened_at"] = "yesterday"
    origin.listens += [listen(T0 + 20, "good"), odd_id]

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", reply
    assert {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])} == {"seed", "good"}

    # A page that mixes a text time with numeric ones still sorts, and its valid listen is imported.
    page = {"payload": {"count": 2, "user_id": ACCOUNT, "listens": [listen(T0 + 30, "after"), odd_time]}}
    origin.next = [(200, {}, json.dumps(page).encode())]
    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", reply
    assert "after" in {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])}


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 1_765_000_000_000, 10**400, "lone \ud800 surrogate"])
def test_a_listen_whose_values_the_importer_refuses_leaves_the_rest_saved(service, origin, silent, bad):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    odd = listen(T0 + 10, "odd")
    if isinstance(bad, str):
        odd["track_metadata"]["track_name"] = bad
    else:
        odd["listened_at"] = bad  # not finite, or milliseconds sent as seconds: outside the calendar
    origin.listens += [odd, listen(T0 + 20, "good")]

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", json.dumps(reply["diagnostics"], default=str)[:1500]
    saved = {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])}
    assert {"seed", "good"} <= saved
    assert refresh(service.root, provider="listenbrainz")["outcome"] in {"up_to_date", "refreshed"}


# Saving 5,001 listens over many refreshes takes most of the 60-second default, so a loaded runner times out.
@pytest.mark.timeout(240)
def test_a_collection_of_thousands_of_listens_keeps_refreshing(service, origin, silent, monkeypatch):
    # Reads charged by the whole collection stop at a few thousand rows; reads on the cursor index do not.
    wide = tuple(dataclasses.replace(row, page_size=1000, max_pages=6) if row.role == "source" else row
                 for row in connected_sources.rows())
    monkeypatch.setattr(connected_sources, "rows", lambda: wide)
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens += [listen(T0 + 10 * n, f"n{n}") for n in range(1, 5001)]
    for _attempt in range(40):  # each refresh saves up to six pages and waits a bounded time for its import
        if refresh(service.root, provider="listenbrainz")["outcome"] == "up_to_date":
            break
    origin.listens.append(listen(T0 + 60_000, "latest"))

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", reply
    newest = call(service.root, "record_memory", action="query", collection=created["collection"],
                  query={"version": 1, "select": ["recording_msid"],
                         "order_by": [{"field": "listened_at", "direction": "desc"}], "page": {"limit": 1}})
    assert [row["recording_msid"] for row in newest["rows"]] == ["latest"]
    # For teardown only: the fixture's stop publishes the store within this budget, and 5 s is short for 5,001 rows.
    monkeypatch.setattr(service.manager, "_mutation_timeout_seconds", 60.0)


def test_a_listen_stamped_far_ahead_does_not_hide_later_listens(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens += [listen(int(time.time()) + 10 * 365 * 86_400, "wrong-clock"), listen(T0 + 10, "early")]
    refresh(service.root, provider="listenbrainz")
    origin.listens.append(listen(T0 + 20, "later"))

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", reply
    assert "later" in {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])}


def refuse_import_starts(monkeypatch, code):
    """Refuse every import start with `code`, after the steps before it ran; returns the undo."""
    from evermatter import writer_lease

    invoke = writer_lease.invoke_command

    def refusing(command, vault_root, **arguments):
        if arguments.get("action") == "import" and (arguments.get("import_request") or {}).get("mode") == "start":
            raise OpError(code, "the import was refused", "Try again shortly.")
        return invoke(command, vault_root, **arguments)

    monkeypatch.setattr(writer_lease, "invoke_command", refusing)
    return lambda: monkeypatch.setattr(writer_lease, "invoke_command", invoke)


def test_a_busy_store_mid_refresh_answers_retry_later_and_a_resend_finishes(service, origin, silent, monkeypatch):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens.append(listen(T0 + 10, "new"))
    undo = refuse_import_starts(monkeypatch, "COLLECTION_STORE_BUSY")

    reply = refresh(service.root, provider="listenbrainz")

    # The Evidence file was kept before the import start was refused, so something was saved.
    assert (reply["outcome"], reply["saved_to_vault"], reply["more_available"]) == ("retry_later", True, True), reply
    # Coverage is built after the run is recorded, so it shows this attempt, not the one before.
    assert reply["coverage"]["last_attempt"]["outcome"] == "retry_later"
    undo()
    assert refresh(service.root, provider="listenbrainz")["outcome"] == "refreshed"
    assert "new" in {msid for _at, msid, _artist, _mbid in plays(service.root, created["collection"])}


def kept_without_receipt(root, origin, monkeypatch):
    """Connect, then keep the Evidence file of a new listen whose import start was busy, and let its receipts lapse.

    Returns the collection; the kept file is the newest in `evidence`.
    """
    from evermatter import writer_lease

    origin.listens = [listen(T0, "seed")]
    created = refresh(root, provider="listenbrainz", account=ACCOUNT)
    origin.listens.append(listen(T0 + 10, "new"))
    undo = refuse_import_starts(monkeypatch, "COLLECTION_STORE_BUSY")
    assert refresh(root, provider="listenbrainz")["outcome"] == "retry_later"
    undo()
    # The kept file outlives the receipt of the call that kept it, as it does for a resend from another client.
    monkeypatch.setattr(writer_lease, "_EXPLICIT_RETRY_TTL_SECONDS", 0.5)
    time.sleep(1.0)
    return created["collection"]


def test_a_resend_after_its_receipts_lapsed_finishes_the_refresh(service, origin, silent, monkeypatch):
    collection = kept_without_receipt(service.root, origin, monkeypatch)

    assert refresh(service.root, provider="listenbrainz")["outcome"] == "refreshed"
    assert "new" in {msid for _at, msid, _artist, _mbid in plays(service.root, collection)}


def test_a_kept_evidence_file_changed_by_hand_names_itself_until_it_is_moved(service, origin, silent, monkeypatch):
    collection = kept_without_receipt(service.root, origin, monkeypatch)
    kept = evidence(service.root)[-1]
    kept.write_bytes(kept.read_bytes().replace(b'"new"', b'"edited"'))

    error = refused(refresh, service.root, provider="listenbrainz")

    # Before: a raw append-only refusal that told the caller to pick a filename it cannot set.
    where = kept.relative_to(service.root).as_posix()
    assert error.code == "ARTIFACT_EXISTS" and where in error.message and where in error.remediation, error
    rules = service.root / "Knowledge Base/_access.yaml"
    rules.write_text("readonly:\n  - Evidence/connected-sources\n", encoding="utf-8")
    with pytest.raises(preserve.PreserveError) as protected:
        refresh(service.root, provider="listenbrainz")
    assert protected.value.code == "READONLY_PROTECTED"
    rules.unlink()
    aside = service.root / "Knowledge Base/Evidence/set-aside"
    aside.mkdir()
    for path in (kept, kept.with_name(kept.name + ".md")):
        path.rename(aside / path.name)
    assert refresh(service.root, provider="listenbrainz")["outcome"] == "refreshed"
    assert "new" in {msid for _at, msid, _artist, _mbid in plays(service.root, collection)}


def test_a_refusal_after_earlier_steps_saved_says_what_stays_saved(service, origin, silent, monkeypatch):
    origin.listens = [listen(T0, "seed")]
    refuse_import_starts(monkeypatch, "INVALID_ARGUMENT")

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    # Before: the nested step's own `committed: false`, though the collection and the Evidence file were saved.
    (kept,) = evidence(service.root)
    title = connected_sources.provider("listenbrainz", "source").collection_title
    assert error.code == "INVALID_ARGUMENT" and error.details["committed"] is True, error
    assert error.message.startswith("the import was refused") and kept.name in error.message and title in error.message


@pytest.mark.parametrize("operation", ["refresh", "deliver"])
def test_a_caller_who_is_not_the_owner_sends_nothing(service, origin, silent, monkeypatch, operation):
    from evermatter import maintenance_jobs

    monkeypatch.setattr(maintenance_jobs, "is_owner", lambda _root: False)

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT) if operation == "refresh" \
        else refused(deliver, service.root)

    assert error.code == "CONNECTED_SOURCE_OWNER_ONLY"
    assert (origin.requests, origin.posts) == ([], [])


@pytest.mark.parametrize("account", ["\ud800", "river\rlistener", "river\x00listener", "river\u2028listener"])
def test_an_account_with_a_control_character_is_refused_before_any_request(service, origin, silent, account):
    error = refused(refresh, service.root, provider="listenbrainz", account=account)

    assert error.code == "INVALID_ARGUMENT" and origin.requests == []


def test_a_dot_segment_account_is_refused_before_any_request(service, origin, silent):
    for account in (".", ".."):
        error = refused(refresh, service.root, provider="listenbrainz", account=account)

        assert error.code == "INVALID_ARGUMENT"
    assert origin.requests == []


def test_a_refresh_holds_no_kept_save_on_a_read_only_vault():
    from evermatter import commands, write_intake

    command = write_intake.command_named("record_memory")
    assert commands.invocation_held_here(command, {"action": "refresh_source"}) is None


def test_a_refresh_with_no_fetch_time_left_sends_no_request(service, origin, silent, monkeypatch):
    from evermatter import source_refresh

    origin.listens = [listen(T0, "seed")]
    refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    sent = len(origin.requests)
    monkeypatch.setattr(source_refresh, "_budget_seconds", lambda: 0.0)

    reply = refresh(service.root, provider="listenbrainz")

    assert (reply["outcome"], reply["saved_to_vault"], reply["more_available"]) == ("retry_later", False, True)
    assert len(origin.requests) == sent


def test_a_provider_that_keeps_a_request_open_is_cut_off_at_the_deadline(service, origin, silent, monkeypatch):
    from evermatter import source_refresh

    origin.listens = [listen(T0, "seed")]
    refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    monkeypatch.setattr(source_refresh, "_budget_seconds", lambda: 1.0)
    origin.stall = threading.Event()  # the provider never answers while this call runs

    started = time.monotonic()
    reply = refresh(service.root, provider="listenbrainz")

    # The budget is 1 second. Without the call's deadline the request's own 20-second timeout ends it, so 12
    # seconds leaves room for a busy runner and still fails when the deadline does not reach the request.
    assert time.monotonic() - started < 12
    assert (reply["outcome"], reply["saved_to_vault"]) == ("retry_later", False), reply


def existing_plays(root, path, front):
    from evermatter import automatic_collection

    call(root, "record_memory", action="create", manifest_path=path,
         manifest_text=automatic_collection.manifest_text(front), why="the person's own plays")
    # A pending create is absent from discovery until the store publishes it.
    _until(lambda: published(root), seconds=60)


def test_an_existing_collection_with_the_template_title_is_adopted(service, origin, silent):
    row = connected_sources.provider("listenbrainz", "source")
    from evermatter import automatic_collection

    front = automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "sqlite",
        row.item_schema["natural_key"], dict(row.item_schema["fields"]))
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0, "m0")]

    reply = refresh(service.root, provider="listenbrainz", account=ACCOUNT)

    assert reply["collection"] == path  # the person's own collection, not a second one
    assert len(plays(service.root, path)) == 1
    # The adoption's one revise also indexes the cursor field, so a newest-first read is served, not refused.
    newest = call(service.root, "record_memory", action="query", collection=path,
                  query={"version": 1, "select": ["listened_at"],
                         "order_by": [{"field": "listened_at", "direction": "desc"}], "page": {"limit": 1}})
    assert [row["listened_at"] for row in newest["rows"]] == ["2025-12-06T05:46:40Z"]


def test_a_large_collection_without_an_index_is_connected_then_refreshed(service, origin, silent, monkeypatch):
    from evermatter import automatic_collection, source_refresh
    from evermatter.cli_ops import OpError

    row = connected_sources.provider("listenbrainz", "source")
    front = automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "sqlite",
        row.item_schema["natural_key"], dict(row.item_schema["fields"]))
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0, "m0")]
    read = source_refresh._query
    indexed = []

    def large(vault_root, collection_id, query):
        # A collection too large to scan in the interactive deadline: a read no ready index serves times out.
        if "aggregates" in query or not indexed:
            raise OpError("QUERY_TIMEOUT", "the query passed its wall-clock bound", "Lower page.limit.")
        return read(vault_root, collection_id, query)

    monkeypatch.setattr(source_refresh, "_query", large)

    first = refresh(service.root, provider="listenbrainz", account=ACCOUNT)

    assert (first["outcome"], first["collection"], first["saved_to_vault"]) == ("retry_later", path, True), first
    assert plays(service.root, path) == []
    indexed.append(True)  # the adoption declared the cursor index, and it is ready now
    second = refresh(service.root, provider="listenbrainz")
    assert second["outcome"] == "refreshed", second
    assert len(plays(service.root, path)) == 1


def test_a_saved_import_of_the_same_name_is_never_replaced(service, origin, silent):
    from evermatter import automatic_collection, source_refresh

    row = connected_sources.provider("listenbrainz", "source")
    own = {key: value for key, value in source_refresh._saved_import(row, ACCOUNT).items() if key != "connection"}
    front = automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "sqlite",
        row.item_schema["natural_key"], dict(row.item_schema["fields"]), imports={"listenbrainz": own})
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0, "m0")]

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_IMPORT_TAKEN" and "Rename" in error.remediation
    assert plays(service.root, path) == []


def test_an_adoption_drafted_before_another_change_is_refused_as_stale(service, origin, silent, monkeypatch):
    from evermatter import automatic_collection, source_refresh

    row = connected_sources.provider("listenbrainz", "source")
    front = automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "sqlite",
        row.item_schema["natural_key"], dict(row.item_schema["fields"]))
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0, "m0")]
    read = source_refresh._saved

    changed = []

    def read_then_change(vault_root, collection):
        drafted = read(vault_root, collection)
        if changed:
            return drafted
        changed.append(True)
        # Another call adds a field after this refresh read the manifest, before its revise.
        current = read(vault_root, collection)[1]
        inspected = call(vault_root, "record_memory", action="inspect", collection=collection)["lifecycle_guards"]
        call(vault_root, "record_memory", action="revise", collection=collection,
             manifest_text=automatic_collection.with_added_fields(current, {"mood": "string"}),
             why="the person adds a field", **inspected)
        return drafted

    monkeypatch.setattr(source_refresh, "_saved", read_then_change)

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_COLLECTION_CHANGED" and "Refresh again" in error.remediation
    kept = read(service.root, path)[0]
    assert "mood" in kept["item_schema"]["fields"]  # the newer change survives
    assert "listenbrainz" not in (kept.get("imports") or {})


def test_a_collection_that_lacks_a_mapped_field_is_not_adopted(service, origin, silent):
    from evermatter import automatic_collection

    path = automatic_collection.manifest_path("Music Plays")
    front = automatic_collection._minimal_front(
        "Music Plays", automatic_collection.memory_refs.new_id(), "sqlite", ["listened_at", "recording_msid"],
        {"listened_at": "datetime", "recording_msid": "string", "artist": "string", "track": "string"})
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0, "m0")]

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_FIELDS_MISSING" and "recording_mbid" in error.details["missing"]
    assert evidence(service.root) == []


def test_a_refresh_sent_again_after_its_import_failed_starts_it_again(service, origin, silent, monkeypatch):
    from evermatter.collection_store import importer

    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens.append(listen(T0 + 10, "new"))
    step, faults = importer._step, []

    def one_batch_fault(*args, **kwargs):
        if not faults:
            faults.append(1)
            raise RuntimeError("one batch fault")
        return step(*args, **kwargs)

    monkeypatch.setattr(importer, "_step", one_batch_fault)
    first = refresh(service.root, provider="listenbrainz")
    again = refresh(service.root, provider="listenbrainz")  # no new listen: the same fetch and the same file

    assert first["outcome"] in {"import_failed", "importing"}, first
    assert first["coverage"]["last_attempt"]["outcome"] == first["outcome"]
    assert again["outcome"] == "refreshed", again
    assert len(plays(service.root, created["collection"])) == 2 and len(evidence(service.root)) == 2


def test_a_collection_keyed_otherwise_is_not_adopted(service, origin, silent):
    from evermatter import automatic_collection

    row = connected_sources.provider("listenbrainz", "source")
    path = automatic_collection.manifest_path("Music Plays")
    front = automatic_collection._minimal_front(
        "Music Plays", automatic_collection.memory_refs.new_id(), "sqlite", ["recording_msid"],
        {name: {k: v for k, v in spec.items() if k != "required"} for name, spec in row.item_schema["fields"].items()})
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0 + n, "same-recording") for n in range(3)]

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    # One play per recording would keep 1 of these 3 plays.
    assert error.code == "CONNECTED_SOURCE_FIELDS_MISMATCH"
    assert error.details["natural_key"] == ["listened_at", "recording_msid"]


def test_a_file_collection_with_the_template_title_is_refused_with_its_fix(service, origin, silent):
    from evermatter import automatic_collection

    row = connected_sources.provider("listenbrainz", "source")
    front = automatic_collection._minimal_front(
        "Music Plays", automatic_collection.memory_refs.new_id(), "markdown-items", list(row.item_schema["natural_key"]),
        {name: {k: v for k, v in spec.items() if k != "required"} for name, spec in row.item_schema["fields"].items()})
    # A store vault refuses to create a file collection; one made before the store existed stays, so write it as such.
    manifest = service.root / automatic_collection.manifest_path("Music Plays")
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(automatic_collection.manifest_text(front), encoding="utf-8")
    origin.listens = [listen(T0, "m0")]

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_NEEDS_STORE" and "Retitle" in error.remediation


def test_a_store_collection_past_the_items_ceiling_keeps_saving_and_states_no_row_limit(
        service, origin, silent, monkeypatch):
    """Only an items-mode collection has a row limit; a connected collection lives in the store, in summary mode."""
    from evermatter.collection_store import writer

    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    monkeypatch.setattr(writer, "ITEMS_MODE_MAX_ROWS", 2)
    origin.listens += [listen(T0 + 10, "a"), listen(T0 + 20, "b")]

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed" and len(plays(service.root, created["collection"])) == 3, reply
    # Every row is counted, past the items ceiling, and the limit reads as none, never as a number.
    assert (reply["coverage"]["rows_used"], reply["coverage"]["row_limit"]) == (3, None)
    coverage = call(service.root, "record_memory", action="query", collection=created["collection"],
                    query={"version": 1, "select": ["listened_at"], "page": {"limit": 1}})["coverage"]
    assert (coverage["rows_used"], coverage["row_limit"]) == (3, None)


def test_only_the_first_page_of_a_query_read_computes_coverage(service, origin, silent):
    from evermatter import source_refresh

    origin.listens = [listen(T0, "p0"), listen(T0 + 60, "p1")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    query = {"version": 1, "select": ["listened_at"], "order_by": [{"field": "listened_at"}], "page": {"limit": 1}}

    first = call(service.root, "record_memory", action="query", collection=created["collection"], query=query)
    later = call(service.root, "record_memory", action="query", collection=created["collection"],
                 query={**query, "page": {"limit": 1, "after": first["next_cursor"]}})

    assert first["coverage"]["rows_used"] == 2
    # Each page of a long read would read the collection again for the same block; it says where the block is.
    assert later["coverage"] == source_refresh.ON_FIRST_PAGE and len(later["rows"]) == 1


def test_coverage_withholds_row_counts_from_a_reader_who_cannot_see_every_row(service, origin, silent):
    from test_governance_egress import write_rule, write_scope

    from evermatter.collection_store import connection

    origin.listens = [listen(T0 + 60 * n, f"w{n}") for n in range(3)]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    query = {"version": 1, "select": ["listened_at"], "page": {"limit": 100}}
    whole = call(service.root, "record_memory", action="query", collection=created["collection"], query=query)
    collection_id = whole["source"]["ref"]
    with connection.open_reader(connection.store_path(service.root)) as reader:
        key = reader.execute("SELECT item_key FROM items WHERE collection_id=? ORDER BY item_key LIMIT 1",
                             (collection_id,)).fetchone()[0]
    write_scope(service.root, paths="Unrelated/**")
    scope = service.root / "Knowledge Base" / "_Governance" / "scopes" / "patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [exomem://record/{collection_id}/{key}]\n")
    write_rule(service.root, ceiling=0, audience="owner")

    ruled = call(service.root, "record_memory", action="query", collection=created["collection"], query=query)

    assert whole["coverage"]["stored"] == 3
    # The count would tell the reader that a row it cannot see exists.
    assert len(ruled["rows"]) == 2
    assert ruled["coverage"]["stored"] == ruled["coverage"]["rows_used"] == "withheld"
    assert ruled["coverage"]["missing_at_least"] in ("withheld", "unknown") or "missing_at_least" not in ruled["coverage"]


def test_a_different_account_is_refused_and_nothing_is_fetched(service, origin, silent):
    # Even an empty account saves its connection, which the next refresh must respect.
    first = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    assert first["outcome"] == "up_to_date" and first["saved_to_vault"] is True
    asked = len(origin.requests)

    error = refused(refresh, service.root, provider="listenbrainz", account="someone-else")

    assert error.code == "CONNECTED_SOURCE_ACCOUNT_CHANGED" and len(origin.requests) == asked


def test_the_same_account_in_another_letter_case_refreshes_and_keeps_its_rows(service, origin, silent):
    origin.listens = [listen(T0, "m0")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens.append(listen(T0 + 60, "m1"))

    reply = refresh(service.root, provider="listenbrainz", account="River-Listener")

    assert reply["outcome"] == "refreshed" and reply["account"] == ACCOUNT, reply  # the saved spelling stays
    assert reply["collection"] == created["collection"]
    assert [play[1] for play in plays(service.root, created["collection"])] == ["m0", "m1"]


def test_a_source_that_does_not_ignore_case_compares_account_names_exactly(service, origin, silent, monkeypatch):
    refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    exact = tuple(dataclasses.replace(row, ignores_account_case=False) for row in connected_sources.rows())
    monkeypatch.setattr(connected_sources, "rows", lambda: exact)
    asked = len(origin.requests)

    error = refused(refresh, service.root, provider="listenbrainz", account="River-Listener")

    assert error.code == "CONNECTED_SOURCE_ACCOUNT_CHANGED" and len(origin.requests) == asked


def test_only_a_row_that_says_so_ignores_letter_case_in_account_names():
    (entry,) = [entry for entry in registry.pack_entries(connected_sources.PACK) if entry.key == "listenbrainz"]
    attributes = dict(entry.attributes)
    (ignoring,) = connected_sources.parse([entry])
    del attributes["account_case"]
    (exact,) = connected_sources.parse([dataclasses.replace(entry, attributes=attributes)])

    assert ignoring.same_account("River-Listener", ACCOUNT) and not exact.same_account("River-Listener", ACCOUNT)
    assert exact.same_account(ACCOUNT, ACCOUNT)
    assert not ignoring.same_account("lake-listener", ACCOUNT) and not ignoring.same_account(None, ACCOUNT)
    for value in ("exact", True, None):
        with pytest.raises(registry.RegistryError, match="account_case"):
            connected_sources.parse([dataclasses.replace(entry, attributes={**attributes, "account_case": value})])


def test_an_unknown_account_creates_no_collection(service, origin, silent):
    error = refused(refresh, service.root, provider="listenbrainz", account="no-such-person")

    assert error.code == "CONNECTED_SOURCE_ACCOUNT_NOT_FOUND"
    titles = {entry["title"] for entry in call(service.root, "record_memory", action="inspect")["collections"]}
    assert "Music Plays" not in titles


def test_an_account_cannot_change_the_request_path(service, origin, silent):
    refused(refresh, service.root, provider="listenbrainz", account="x/../river-listener?count=5")

    assert origin.requests[-1].startswith("/1/user/x%2F..%2Friver-listener%3Fcount%3D5/listens?count=3")


def test_a_rate_limit_keeps_the_pages_already_fetched(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens += [listen(T0 + 10 * n, f"n{n}") for n in range(1, 6)]
    origin.next = [(200, {}, origin.page({"min_ts": [str(T0 - 172800)], "count": ["3"]})),
                   (429, {"X-RateLimit-Reset-In": "7"}, b"{}")]

    reply = refresh(service.root, provider="listenbrainz")

    assert (reply["outcome"], reply["retry_after_seconds"], reply["more_available"]) == ("refreshed", 7, True)
    assert len(plays(service.root, created["collection"])) == 3


def test_a_rate_limit_before_any_page_saves_nothing_and_says_when_to_retry(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.next = [(429, {"X-RateLimit-Reset-In": "9"}, b"{}")]

    reply = refresh(service.root, provider="listenbrainz")

    assert (reply["outcome"], reply["retry_after_seconds"], reply["more_available"]) == ("retry_later", 9, True)
    assert reply["saved_to_vault"] is False
    assert len(evidence(service.root)) == 1


def test_a_refresh_sent_again_after_its_import_was_lost_finishes_it(service, origin, silent, monkeypatch):
    from evermatter import source_refresh

    origin.listens = [listen(T0, "seed")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    origin.listens.append(listen(T0 + 10, "new"))
    start = source_refresh._start_once
    calls = []

    def lost_once(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise OpError("WRITER_COORDINATOR_UNAVAILABLE", "the reply was lost")
        return start(*args, **kwargs)

    monkeypatch.setattr(source_refresh, "_start_once", lost_once)
    refused(refresh, service.root, provider="listenbrainz")

    again = refresh(service.root, provider="listenbrainz")  # the same fetch, so the same keyed steps

    assert again["outcome"] == "refreshed", again
    assert len(plays(service.root, created["collection"])) == 2 and len(evidence(service.root)) == 2


def test_a_redirect_is_not_followed(service, origin, silent):
    origin.next = [(302, {"Location": "https://elsewhere.example/listens"}, b"")]

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_UNREADABLE" and len(origin.requests) == 1


@pytest.mark.parametrize("column", ["hosted", "business"])
def test_a_provider_that_is_off_here_is_refused_before_any_request(service, origin, silent, monkeypatch, column):
    # The hosted column is on, but this cell has no broker; the business column is off whatever the cell has.
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": column}))
    monkeypatch.setenv("EVERMATTER_CLOUD_ARTIFACT_BROKER_URL", "" if column == "hosted" else "http://10.0.0.7:8767")

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_OFF" and origin.requests == []


def test_without_silent_capture_the_create_is_returned_for_the_person_to_confirm(service, origin, tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    prominence.write_prominence("balanced")
    envelope.set_disposition("proactive_capture", "advisory")
    origin.listens = [listen(T0, "m0")]

    error = refused(refresh, service.root, provider="listenbrainz", account=ACCOUNT)

    assert error.code == "AUTOMATIC_CREATION_REFUSED" and error.details["retry_call"]["action"] == "create"
    assert evidence(service.root) == []


def test_a_vault_without_a_collection_store_is_refused_before_any_request(tmp_path, origin, monkeypatch):
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.record_memory import record_memory

    root = tmp_path / "files-only"
    (root / "Knowledge Base/_Schema").mkdir(parents=True)
    (root / "Knowledge Base/_Schema/SKILL.md").write_text("# Schema\n")

    with request_scope(owner_principal(surface="library")):
        error = refused(record_memory, root, "refresh_source",
                        connection={"provider": "listenbrainz", "account": ACCOUNT})

    assert error.code == "CONNECTED_SOURCE_NEEDS_STORE" and origin.requests == []


# --- The query shape ------------------------------------------------------------------------------------------------


def declared(root, collection):
    """The collection's front matter and the hash of its manifest, read as a refresh reads them."""
    from evermatter import source_refresh

    with request_scope(OWNER):
        front, _text, version = source_refresh._saved(root, collection)
    return front, version


def test_a_new_connection_reads_last_played_from_its_index_and_top_albums_from_its_rollup(service, origin, silent):
    origin.listens = [listen(T0, "a1"), listen(T0 + 300, "a2"), listen(T0 + 600, "b1", artist="Second Harbour")]

    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)

    row = connected_sources.provider("listenbrainz", "source")
    front = declared(service.root, created["collection"])[0]
    assert set(front["indexes"]) == {"listenbrainz_newest", "listenbrainz_oldest", *row.indexes}
    assert set(front["rollups"]) == set(row.rollups)
    top = call(service.root, "record_memory", action="query", collection=created["collection"], query={
        "version": 1, "group_by": [{"field": "listened_at", "bucket": "day", "from": "2025-12-06", "to": "2025-12-06"},
                                   {"field": "artist"}, {"field": "release"}, {"field": "play_counted"}],
        "aggregates": {"plays": {"op": "count"}}})
    assert (top["plan"]["strategy"], top["plan"]["rollup"]) == ("rollup", "release_daily"), top
    assert sorted((group["artist"], group["release"], group["plays"]) for group in top["groups"]) == [
        ("Second Harbour", "Almanac", 1), ("The Tide Tables", "Almanac", 2)]
    newest = {"version": 1, "where": {"field": "artist", "op": "eq", "value": "The Tide Tables"},
              "select": ["recording_msid"], "order_by": [{"field": "listened_at", "direction": "desc"}],
              "page": {"limit": 1}}
    last = call(service.root, "record_memory", action="query", collection=created["collection"], query=newest)
    assert [item["recording_msid"] for item in last["rows"]] == ["a2"]
    # The artist's own index answers with one row; the cursor index would walk every play newest first.
    plan = call(service.root, "record_memory", action="query", collection=created["collection"],
                query={**newest, "mode": "explain"})["plan"]
    assert (plan["access"], plan["index"]) == ("index", "by_artist"), plan
    # Coverage reads the oldest stored play on every reply; without its own index that read walks every play.
    first = call(service.root, "record_memory", action="query", collection=created["collection"], query={
        "version": 1, "mode": "explain", "select": ["listened_at"], "order_by": [{"field": "listened_at"}],
        "page": {"limit": 1}})["plan"]
    assert (first["access"], first["index"]) == ("index", "listenbrainz_oldest"), first


def test_a_connection_made_before_the_query_shape_gains_it_once_and_keeps_its_rows(
        service, origin, silent, monkeypatch):
    shipped = connected_sources.rows()
    earlier = tuple(dataclasses.replace(row, indexes=None, rollups=None) for row in shipped)
    monkeypatch.setattr(connected_sources, "rows", lambda: earlier)
    origin.listens = [listen(T0, "m0"), listen(T0 + 60, "m1")]
    created = refresh(service.root, provider="listenbrainz", account=ACCOUNT)
    assert "rollups" not in declared(service.root, created["collection"])[0]
    monkeypatch.setattr(connected_sources, "rows", lambda: shipped)  # the release that declares them
    origin.listens.append(listen(T0 + 120, "m2"))

    reply = refresh(service.root, provider="listenbrainz")

    assert reply["outcome"] == "refreshed", reply
    row = connected_sources.provider("listenbrainz", "source")
    front, revised = declared(service.root, created["collection"])
    assert set(front["indexes"]) == {"listenbrainz_newest", "listenbrainz_oldest", *row.indexes}
    assert set(front["rollups"]) == set(row.rollups)
    assert [play[1] for play in plays(service.root, created["collection"])] == ["m0", "m1", "m2"]
    assert refresh(service.root, provider="listenbrainz")["outcome"] == "up_to_date"
    assert declared(service.root, created["collection"])[1] == revised  # no second revise


def test_a_collection_with_no_room_left_gains_what_fits_and_still_refreshes(service, origin, silent):
    from evermatter import automatic_collection

    row = connected_sources.provider("listenbrainz", "source")
    fields = dict(row.item_schema["fields"])
    front = automatic_collection._minimal_front(
        row.collection_title, automatic_collection.memory_refs.new_id(), "sqlite", row.item_schema["natural_key"], fields)
    grouped = [name for name, spec in fields.items() if spec["type"] in {"string", "boolean"}][:8]
    # The person's own: the most rollups a collection holds, and indexes that leave room for two beside the cursor's.
    front["rollups"] = {f"own_{name}": {"bucket": "day", "timestamp": "listened_at", "group_by": [name]}
                        for name in grouped}
    front["indexes"] = {f"own_{name}": {"keys": [{"field": name, "direction": "desc"}]} for name in grouped[:5]}
    path = automatic_collection.manifest_path("Music Plays")
    existing_plays(service.root, path, front)
    origin.listens = [listen(T0, "m0")]

    reply = refresh(service.root, provider="listenbrainz", account=ACCOUNT)

    assert reply["outcome"] == "refreshed" and len(plays(service.root, path)) == 1, reply
    kept = declared(service.root, path)[0]
    assert kept["rollups"] == front["rollups"]
    cursor = {"listenbrainz_newest", "listenbrainz_oldest"}
    assert set(kept["indexes"]) == {*front["indexes"], *cursor, next(iter(row.indexes))}


# --- The pack and the time basis ------------------------------------------------------------------------------------


@pytest.mark.parametrize("ownership", [{}, {"ownership": "a promise"}])
def test_a_source_that_is_on_for_cloud_names_an_ownership_that_the_service_implements(ownership):
    (entry,) = [entry for entry in registry.pack_entries(connected_sources.PACK) if entry.key == "listenbrainz"]
    attributes = {**entry.attributes, "deployments": {"personal": "on", "hosted": "on", "business": "off"}}
    connected_sources.parse([dataclasses.replace(entry, attributes=attributes)])  # the shipped ownership loads
    del attributes["ownership"]

    with pytest.raises(registry.RegistryError, match="ownership"):
        connected_sources.parse([dataclasses.replace(entry, attributes={**attributes, **ownership})])


@pytest.mark.parametrize("cadence", [
    None, 3600, {"default": 3600}, {"default": 1800, "least": 3600}, {"default": 3600, "least": 60},
    {"default": 3600.0, "least": 3600}, {"default": 3600, "least": 3600, "most": 7200},
])
def test_a_source_that_is_on_for_cloud_names_its_cadences_there(cadence):
    (entry,) = [entry for entry in registry.pack_entries(connected_sources.PACK) if entry.key == "listenbrainz"]
    attributes = dict(entry.attributes)
    shipped = connected_sources.parse([entry])[0].cloud_cadence
    assert (shipped.default, shipped.least) == (6 * 3600, 3600)
    if cadence is None:
        del attributes["cloud_cadence_seconds"]
    else:
        attributes["cloud_cadence_seconds"] = cadence

    with pytest.raises(registry.RegistryError, match="cloud_cadence_seconds|default|least"):
        connected_sources.parse([dataclasses.replace(entry, attributes=attributes)])


def test_a_unix_time_basis_takes_no_zone(tmp_path):
    from evermatter import structured_collections as collections

    manifest = collections.parse_manifest_bytes(
        tmp_path, tmp_path / "Knowledge Base/Records/T/_collection.md",
        b"---\ntype: collection\nexomem_id: 0b6f2f8e-55b1-4f8e-9a3c-6f1d2e3a4b5c\ntitle: T\nsemantic_profile: records\n"
        b"collection_version: 1\nschema_version: 1\nlifecycle: active\n"
        b"storage: {strategy: markdown-items, source: Items, format_version: 1}\n"
        b"item_schema:\n  natural_key: [at]\n  fields:\n    at: {type: datetime, required: true}\n"
        b"    n: {type: string}\n---\n")
    mapping = {"rows": "a[]", "fields": {"n": "n"}, "time": {"from": [{"instant": "t", "unix": "seconds"}], "instant": "at"}}
    importer.compile_mapping(mapping, manifest, "json-document")  # a unix basis needs no local day

    mapping["time"]["from"][0]["zone"] = "UTC"
    with pytest.raises(CollectionError) as error:
        importer.compile_mapping(mapping, manifest, "json-document")

    assert error.value.code == "IMPORT_MAPPING_INVALID" and "unix" in error.value.details["at"]


def test_a_unix_unit_that_is_not_text_is_refused_at_its_key(tmp_path):
    from evermatter import structured_collections as collections

    manifest = collections.parse_manifest_bytes(
        tmp_path, tmp_path / "Knowledge Base/Records/T/_collection.md",
        b"---\ntype: collection\nexomem_id: 0b6f2f8e-55b1-4f8e-9a3c-6f1d2e3a4b5c\ntitle: T\nsemantic_profile: records\n"
        b"collection_version: 1\nschema_version: 1\nlifecycle: active\n"
        b"storage: {strategy: markdown-items, source: Items, format_version: 1}\n"
        b"item_schema:\n  natural_key: [at]\n  fields:\n    at: {type: datetime, required: true}\n"
        b"    n: {type: string}\n---\n")
    for unit in ([], {}):
        mapping = {"rows": "a[]", "fields": {"n": "n"},
                   "time": {"from": [{"instant": "t", "unix": unit}], "instant": "at"}}
        with pytest.raises(CollectionError) as error:
            importer.compile_mapping(mapping, manifest, "json-document")

        assert error.value.code == "IMPORT_MAPPING_INVALID" and error.value.details["at"].endswith("unix")


# --- Delivering -----------------------------------------------------------------------------------------------------


TRACKS = [{"title": "Neap", "artists": ["The Tide Tables"]}, {"title": "Spring", "album": "Almanac"}]


def deliver(root, rows=TRACKS, **connection):
    return call(root, "record_memory", action="deliver_list", title="Sea songs", rows=rows,
                connection={"provider": "soundiiz", **connection})


def test_a_list_is_delivered_and_the_vault_is_unchanged(service, origin):
    before = sorted(path.relative_to(service.root) for path in service.root.rglob("*.md"))

    reply = deliver(service.root, destination="qobuz")

    assert (reply["outcome"], reply["link"], reply["expires_at"]) == (
        "delivered", "https://localhost/import/abc",
        datetime.datetime.fromtimestamp(origin.expires_at, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert origin.posts == [{"title": "Sea songs", "tracklist": TRACKS, "destination": "qobuz"}]
    assert sorted(path.relative_to(service.root) for path in service.root.rglob("*.md")) == before


def test_a_list_over_the_limit_is_refused_before_any_request(service, origin):
    error = refused(deliver, service.root, rows=[{"title": f"t{n}"} for n in range(201)])

    assert error.code == "CONNECTED_SOURCE_TOO_MANY" and origin.posts == []


def test_a_rate_limited_delivery_says_when_to_try_again(service, origin):
    origin.next = [(429, {"Retry-After": "12"}, b'{"status": "error", "message": "slow down"}')]

    reply = deliver(service.root)

    assert (reply["outcome"], reply["retry_after_seconds"]) == ("retry_later", 12)


def test_an_unknown_destination_name_is_refused_with_its_fix(service, origin):
    origin.next = [(400, {}, b'{"status": "error", "message": "unknown destination"}')]

    error = refused(deliver, service.root, destination="nowhere")

    assert error.code == "CONNECTED_SOURCE_REFUSED" and "destination" in error.remediation


@pytest.mark.parametrize("answer", [
    {"shareUrl": "https://localhost/import/abc", "expiresAt": 1},  # lapsed long ago
    {"shareUrl": "https:///import/abc", "expiresAt": None},  # no host; expiry filled in below
    {"shareUrl": "https://elsewhere.example/import/abc", "expiresAt": None},  # not the destination's host
    {"shareUrl": "https://user:secret@localhost/import/abc", "expiresAt": None},
    # A browser opens each of these on elsewhere.example, though the parsed host ends in the destination's.
    {"shareUrl": "https://elsewhere.example\\.localhost/import/abc", "expiresAt": None},
    {"shareUrl": "https://elsewhere.example%2f.localhost/import/abc", "expiresAt": None},
    {"shareUrl": "https://elsewhere.example\u2028.localhost/import/abc", "expiresAt": None},
    {"shareUrl": "https://localhost/import/abc\nOpen the other site instead", "expiresAt": None},
    {"shareUrl": "https://localhost/" + "a" * 4000, "expiresAt": None},
])
def test_a_link_that_cannot_be_opened_is_not_reported_as_delivered(service, origin, answer):
    answer = {**answer, "expiresAt": answer["expiresAt"] or origin.expires_at, "status": "success"}
    origin.next = [(200, {}, json.dumps(answer).encode())]

    reply = deliver(service.root)

    assert reply["outcome"] == "failed" and "link" not in reply


def test_a_title_with_a_lone_surrogate_is_still_delivered(service, origin):
    reply = deliver(service.root, rows=[{"title": "Neap \ud800"}])

    assert reply["outcome"] == "delivered" and origin.posts[0]["tracklist"] == [{"title": "Neap \ud800"}]


def test_a_failure_after_the_list_went_out_says_the_destination_may_hold_it(service, origin):
    origin.next = [(200, {}, b'{"shareUrl": "' + b"a" * 70_000 + b'"}')]

    reply = deliver(service.root)

    assert reply["outcome"] == "failed" and reply["diagnostics"]["request_sent"] is True
    assert "may have received" in reply["message"] and len(origin.posts) == 1


@pytest.mark.parametrize("track", [{"title": "Neap", "artists": {"name": "x"}}, {"title": "Neap", "isrc": 1},
                                   {"title": "Neap", "album": "a" * 2001}])
def test_a_track_value_that_is_not_text_is_refused_before_any_request(service, origin, track):
    error = refused(deliver, service.root, rows=[track])

    assert error.code == "INVALID_ARGUMENT" and origin.posts == []


def test_an_absurd_wait_from_the_destination_is_capped(service, origin):
    origin.next = [(429, {"Retry-After": "1e300"}, b'{"status": "error"}')]

    assert deliver(service.root)["retry_after_seconds"] == 3600
