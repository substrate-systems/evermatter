import http.client
import http.server
import threading
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

import pytest

from evermatter import client_artifacts
from evermatter.supplier_transport import SupplierTransport, SupplierTransportError


@contextmanager
def _supplier(monkeypatch, respond):
    observed = []
    pinned = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            observed.append((self.path, dict(self.headers)))
            respond(self)

        def log_message(self, *_args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as listener:
        worker = threading.Thread(target=lambda: listener.serve_forever(poll_interval=0.01), daemon=True)
        worker.start()

        def connect(address, port, *, server_hostname, timeout):
            pinned.append((address, port, server_hostname))
            return http.client.HTTPConnection("127.0.0.1", listener.server_port, timeout=timeout)

        # Replace DNS and TLS only. The transport's HTTP writer and reader use a real loopback socket.
        monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: (
            "192.0.2.1", "192.0.2.2",
        ))
        monkeypatch.setattr(client_artifacts, "_PinnedHTTPSConnection", connect)
        try:
            yield observed, pinned
        finally:
            listener.shutdown()
            worker.join()


def _transport() -> SupplierTransport:
    return SupplierTransport(
        "https://supplier.example", auth_header=("Authorization", "Bearer fixture-only"),
        io_slots=threading.BoundedSemaphore(2),
    )


def test_refused_reservation_sends_no_request(monkeypatch):
    admissions = []
    with _supplier(monkeypatch, lambda _handler: pytest.fail("the server received a refused request")) as (
        requests, pinned,
    ):
        def refuse():
            admissions.append("refused")
            return False

        with pytest.raises(SupplierTransportError) as refusal:
            _transport().get("/details", {}, deadline=time.monotonic() + 2, max_bytes=8, before_dispatch=refuse)
    assert (refusal.value.dispatched, refusal.value.cause) == (False, "refused")
    assert admissions == ["refused"]
    assert pinned == [("192.0.2.1", 443, "supplier.example")]
    assert requests == []


def test_deadline_expiring_during_admission_sends_no_request(monkeypatch):
    now = time.monotonic()
    deadline = now + 2
    monkeypatch.setattr(client_artifacts, "_monotonic", lambda: now)

    def reserve():
        nonlocal now
        now = deadline
        return True

    with _supplier(monkeypatch, lambda _handler: None) as (requests, _):
        with pytest.raises(SupplierTransportError) as failed:
            _transport().get("/details", {}, deadline=deadline, max_bytes=8, before_dispatch=reserve)
    assert (failed.value.dispatched, failed.value.cause) == (False, "timeout")
    assert requests == []


def test_fixed_origin_queries_and_response_headers(monkeypatch):
    admissions = []
    body = b'{"ok":true}'

    def respond(handler):
        handler.send_response(429)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Retry-After", "3")
        handler.send_header("Set-Cookie", "fixture=discard")
        handler.end_headers()
        handler.wfile.write(body)

    query = {"item": "v&other=1", "cursor": "opaque+value?part=a#tail"}
    with _supplier(monkeypatch, respond) as (requests, pinned):
        def reserve():
            assert requests == []
            admissions.append("reserved")
            return True

        result = _transport().get(
            "/details", query, deadline=time.monotonic() + 2, max_bytes=len(body), before_dispatch=reserve,
        )
    assert admissions == ["reserved"]
    assert pinned == [("192.0.2.1", 443, "supplier.example")]
    [(target, headers)] = requests
    assert urlsplit(target).path == "/details"
    assert parse_qs(urlsplit(target).query) == {key: [value] for key, value in query.items()}
    assert headers["Host"] == "supplier.example"
    assert headers["Authorization"] == "Bearer fixture-only"
    assert (result.status, result.body) == (429, body)
    assert result.headers == {"content-type": "application/json", "content-length": str(len(body)), "retry-after": "3"}


@pytest.mark.parametrize("declared_size", [True, False])
def test_oversized_response_is_uncertain_with_or_without_length(monkeypatch, declared_size):
    def respond(handler):
        handler.send_response(200)
        if declared_size:
            handler.send_header("Content-Length", "8")
        else:
            handler.send_header("Connection", "close")
            handler.close_connection = True
        handler.end_headers()
        handler.wfile.write(b"12345678")

    with _supplier(monkeypatch, respond) as (requests, _):
        with pytest.raises(SupplierTransportError) as failed:
            _transport().get("/details", {}, deadline=time.monotonic() + 2, max_bytes=4, before_dispatch=lambda: True)
    assert (failed.value.dispatched, failed.value.cause) == (True, "too_large")
    assert len(requests) == 1


def test_deadline_bounds_a_trickling_close_delimited_body(monkeypatch):
    stop = threading.Event()
    streaming = threading.Event()

    def respond(handler):
        handler.send_response(200)
        handler.send_header("Connection", "close")
        handler.close_connection = True
        handler.end_headers()
        streaming.set()
        try:
            while not stop.wait(0.03):
                handler.wfile.write(b"x")
        except (BrokenPipeError, ConnectionResetError):
            pass

    with _supplier(monkeypatch, respond) as (requests, _):
        try:
            with pytest.raises(SupplierTransportError) as failed:
                _transport().get("/details", {}, deadline=time.monotonic() + 1, max_bytes=1000, before_dispatch=lambda: True)
        finally:
            stop.set()
        assert streaming.is_set()
    assert (failed.value.dispatched, failed.value.cause) == (True, "timeout")
    assert len(requests) == 1


def test_redirect_is_returned_without_following_location(monkeypatch):
    def respond(handler):
        handler.send_response(307)
        handler.send_header("Location", "https://other.example/collect")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    with _supplier(monkeypatch, respond) as (requests, pinned):
        result = _transport().get("/details", {}, deadline=time.monotonic() + 2, max_bytes=8, before_dispatch=lambda: True)
    assert (result.status, result.body, result.headers) == (307, b"", {"content-length": "0"})
    assert [path for path, _ in requests] == ["/details"]
    assert pinned == [("192.0.2.1", 443, "supplier.example")]


def test_lost_response_never_repeats_a_request(monkeypatch):
    admitted = []

    def disconnect(handler):
        handler.close_connection = True

    with _supplier(monkeypatch, disconnect) as (requests, pinned):
        def reserve():
            admitted.append("reserved")
            return True

        with pytest.raises(SupplierTransportError) as failed:
            _transport().get("/details", {}, deadline=time.monotonic() + 2, max_bytes=8, before_dispatch=reserve)
    assert (failed.value.dispatched, failed.value.cause) == (True, "reset")
    assert len(requests) == 1
    assert len(pinned) == 1
    assert admitted == ["reserved"]


def test_failed_preflight_never_reserves_a_credit(monkeypatch):
    with _supplier(monkeypatch, lambda _handler: None) as (requests, _):
        def fail(_connection):
            raise ConnectionResetError

        monkeypatch.setattr(http.client.HTTPConnection, "connect", fail)
        with pytest.raises(SupplierTransportError) as failed:
            _transport().get(
                "/details", {}, deadline=time.monotonic() + 2, max_bytes=8,
                before_dispatch=lambda: pytest.fail("admission ran before TLS completed"),
            )
    assert (failed.value.dispatched, failed.value.cause) == (False, "reset")
    assert requests == []


@pytest.mark.parametrize("endpoint", ["https://other.example/", "//other.example/", "/details?injected=1"])
def test_destination_never_comes_from_the_endpoint(monkeypatch, endpoint):
    with _supplier(monkeypatch, lambda _handler: None) as (requests, pinned):
        with pytest.raises(ValueError):
            _transport().get(endpoint, {}, deadline=time.monotonic() + 2, max_bytes=8, before_dispatch=lambda: True)
    assert requests == pinned == []
