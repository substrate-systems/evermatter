import http.client
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from _loopback_supplier import loopback_supplier, reply

from evermatter import client_artifacts
from evermatter.supplier_transport import SupplierTransport, SupplierTransportError

#: Long enough for a busy runner. A test that ends on time never waits for it.
HOLD = 20.0


def transport(io_slots=2):
    return SupplierTransport(
        "https://supplier.example", auth_header=("X-Key", "fixture-only"), io_slots=threading.BoundedSemaphore(io_slots))


def get(supplier, endpoint="/details", query=None, *, send_seconds=HOLD, reply_seconds=HOLD, max_bytes=1000):
    return supplier.get(
        endpoint, query or {}, send_by=time.monotonic() + send_seconds, reply_seconds=reply_seconds, max_bytes=max_bytes)


def failure(supplier, *args, **options):
    with pytest.raises(SupplierTransportError) as failed:
        get(supplier, *args, **options)
    return failed.value.dispatched, failed.value.cause


def test_a_request_goes_to_the_fixed_origin_with_its_options_and_the_key(monkeypatch):
    query = {"item": "v&other=1", "cursor": "opaque+value?part=a#tail"}
    with loopback_supplier(monkeypatch, lambda handler: reply(handler, b'{"ok":true}', 429)) as (requests, pinned):
        result = get(transport(), "/details", query)
    assert pinned == [("192.0.2.1", 443, "supplier.example")]
    [(target, headers)] = requests
    assert urlsplit(target).path == "/details"
    assert parse_qs(urlsplit(target).query) == {key: [value] for key, value in query.items()}
    assert headers == {"Host": "supplier.example", "Accept-Encoding": "identity", "X-Key": "fixture-only"}
    assert (result.status, result.body) == (429, b'{"ok":true}')


@pytest.mark.parametrize("declared_size", [True, False])
def test_a_reply_above_the_size_limit_is_lost_after_the_request_left(monkeypatch, declared_size):
    def respond(handler):
        handler.send_response(200)
        if declared_size:
            handler.send_header("Content-Length", "8")
        else:
            handler.send_header("Connection", "close")
            handler.close_connection = True
        handler.end_headers()
        handler.wfile.write(b"12345678")

    with loopback_supplier(monkeypatch, respond):
        assert failure(transport(), max_bytes=4) == (True, "too_large")


def test_the_reply_time_bounds_a_trickling_body(monkeypatch):
    stop = threading.Event()

    def respond(handler):
        handler.send_response(200)
        handler.send_header("Connection", "close")
        handler.close_connection = True
        handler.end_headers()
        try:
            while not stop.wait(0.03):
                handler.wfile.write(b"x")
        except (BrokenPipeError, ConnectionResetError):
            pass

    with loopback_supplier(monkeypatch, respond):
        try:
            assert failure(transport(), reply_seconds=1) == (True, "timeout")
        finally:
            stop.set()


def test_a_paid_reply_may_take_longer_than_a_page_fetch_and_than_the_start(monkeypatch):
    """Defect: the 20 seconds of a page fetch also cut the reply of a supplier that reads a page live."""
    monkeypatch.setattr(client_artifacts, "_TIMEOUT_SECONDS", 0.5)

    def respond(handler):
        time.sleep(1.5)
        reply(handler, b"{}")

    with loopback_supplier(monkeypatch, respond):
        assert get(transport(), send_seconds=1).body == b"{}"


def test_a_reply_never_waits_for_a_slot_that_another_read_wants(monkeypatch):
    """Defect: a slot for each step let a waiting read take it between the send and the reply of a paid one."""
    supplier = transport(io_slots=1)
    refused = []

    def respond(handler):
        if not refused:
            refused.append(failure(supplier, send_seconds=0.5))
        reply(handler, b"{}")

    with loopback_supplier(monkeypatch, respond) as (requests, _):
        assert get(supplier).body == b"{}"
        assert refused == [(False, "busy")]
        assert len(requests) == 1
        # The read gave its slot back.
        assert get(supplier).body == b"{}"


def test_a_redirect_is_returned_and_never_followed(monkeypatch):
    def respond(handler):
        handler.send_response(307)
        handler.send_header("Location", "https://other.example/collect")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    with loopback_supplier(monkeypatch, respond) as (requests, pinned):
        result = get(transport())
    assert (result.status, result.body) == (307, b"")
    assert [path for path, _ in requests] == ["/details"]
    assert len(pinned) == 1


def test_a_lost_reply_never_repeats_the_request(monkeypatch):
    def disconnect(handler):
        handler.close_connection = True

    with loopback_supplier(monkeypatch, disconnect) as (requests, pinned):
        assert failure(transport()) == (True, "reset")
    assert (len(requests), len(pinned)) == (1, 1)


def test_a_failed_connection_sends_nothing(monkeypatch):
    def fail(_connection):
        raise ConnectionResetError

    with loopback_supplier(monkeypatch, lambda _handler: None) as (requests, _):
        monkeypatch.setattr(http.client.HTTPConnection, "connect", fail)
        assert failure(transport()) == (False, "reset")
    assert requests == []


def test_a_start_that_takes_too_long_sends_nothing(monkeypatch):
    connect = http.client.HTTPConnection.connect

    def slow(connection):
        time.sleep(1)
        connect(connection)

    with loopback_supplier(monkeypatch, lambda _handler: None) as (requests, _):
        monkeypatch.setattr(http.client.HTTPConnection, "connect", slow)
        assert failure(transport(), send_seconds=0.3) == (False, "timeout")
        time.sleep(1.2)
    assert requests == []


@pytest.mark.parametrize("endpoint", ["https://other.example/", "//other.example/", "/details?injected=1"])
def test_the_destination_never_comes_from_the_endpoint(monkeypatch, endpoint):
    with loopback_supplier(monkeypatch, lambda _handler: None) as (requests, pinned):
        assert failure(transport(), endpoint) == (False, "invalid_request")
    assert requests == pinned == []


@pytest.mark.parametrize("origin", ["http://supplier.example", "https://supplier.example:8443", "https://supplier.example/v1"])
def test_only_a_plain_https_origin_is_taken(origin):
    with pytest.raises(ValueError, match="HTTPS origin"):
        SupplierTransport(origin, auth_header=("X-Key", "fixture-only"), io_slots=threading.BoundedSemaphore(1))


def test_an_unusable_key_is_refused_without_being_named():
    with pytest.raises(ValueError) as refused:
        SupplierTransport(
            "https://supplier.example", auth_header=("X-Key", "fixture\nonly"), io_slots=threading.BoundedSemaphore(1))
    assert "fixture" not in str(refused.value)
