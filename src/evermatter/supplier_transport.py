"""One bounded HTTPS request to a configured supplier."""

from __future__ import annotations

import http.client
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from . import client_artifacts as artifacts
from . import request_budget


@dataclass(frozen=True, slots=True)
class SupplierResponse:
    status: int
    body: bytes


class SupplierTransportError(RuntimeError):
    """Whether a failed exchange may already have incurred a supplier charge.

    `dispatched` is False only when no byte of the request can have left. The text never holds the query or the key.
    """

    def __init__(self, *, dispatched: bool, cause: str):
        super().__init__("supplier response unavailable" if dispatched else "supplier request was not sent")
        self.dispatched = dispatched
        self.cause = cause


def _failed(error: Exception, *, dispatched: bool) -> SupplierTransportError:
    cause = error.cause if isinstance(error, artifacts.SafeFetchError) else artifacts._cause_of(error)
    return SupplierTransportError(dispatched=dispatched, cause=cause or "reset")


class _ReadSlot:
    """One I/O slot for a whole read. It ends when the read and its last blocked worker have ended.

    With a slot for each step, other reads could take them all between the send and the reply, and a
    reply that waits for a slot can be lost after it was paid for.
    """

    def __init__(self, slots: threading.BoundedSemaphore) -> None:
        self._slots = slots
        self._lock = threading.Lock()
        self._holders = 0

    def acquire(self, *, timeout: float) -> bool:
        with self._lock:
            if self._holders == 0 and not self._slots.acquire(timeout=timeout):
                return False
            self._holders += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._holders -= 1
            if self._holders == 0:
                self._slots.release()


class SupplierTransport:
    """A fixed HTTPS origin and its authentication header.

    `io_slots` bounds the reads at once. A blocked socket worker keeps its slot until it exits, also when the
    caller stopped waiting.
    """

    def __init__(
        self, origin: str, *, auth_header: tuple[str, str], io_slots: threading.BoundedSemaphore,
    ):
        try:
            parts = artifacts.validate_download_url(origin)
        except artifacts.SafeFetchError:
            raise ValueError("the supplier requires a fixed HTTPS origin") from None
        if parts.port not in (443, None) or parts.path not in ("", "/") or parts.query:
            raise ValueError("the supplier requires a fixed HTTPS origin on port 443")
        if not auth_header[1].isascii() or not auth_header[1].isprintable() or not auth_header[1]:
            raise ValueError("the supplier authentication header is invalid")
        self._host = parts.hostname.encode("idna").decode("ascii")
        self._auth_header = auth_header
        self._io_slots = io_slots

    @staticmethod
    def _wait(operation: Callable, deadline: float, slot: _ReadSlot):
        return request_budget.bounded_blocking_call(
            operation, remaining=lambda: deadline - time.monotonic(), slots=slot,
        )

    def get(
        self, endpoint: str, query: Mapping[str, str], *, send_by: float, reply_seconds: float, max_bytes: int,
    ) -> SupplierResponse:
        """Send one GET for a path of the origin and return the reply. A redirect is returned, never followed.

        The request leaves by the monotonic time `send_by` or not at all. The reply then has `reply_seconds` of its
        own, so a slow start never shortens the wait for a reply that is paid for. A failure raises
        `SupplierTransportError`.
        """
        try:
            if (not endpoint.startswith("/") or endpoint.startswith("//") or "\\" in endpoint
                    or urlsplit(endpoint).path != endpoint):
                raise ValueError
            target = endpoint + ("?" + urlencode(query) if query else "")
        except ValueError:
            raise SupplierTransportError(dispatched=False, cause="invalid_request") from None
        slot = _ReadSlot(self._io_slots)
        if not slot.acquire(timeout=max(0.0, send_by - time.monotonic())):
            raise SupplierTransportError(dispatched=False, cause="busy")
        try:
            return self._exchange(target, slot, send_by, reply_seconds, max_bytes)
        finally:
            slot.release()

    def _exchange(
        self, target: str, slot: _ReadSlot, send_by: float, reply_seconds: float, max_bytes: int,
    ) -> SupplierResponse:
        try:
            # Resolve on the supplier's own slots: a deadline lookup would hold the resolver workers
            # that direct origin fetches share, so a stalled supplier lookup could stop them.
            addresses = self._wait(lambda: artifacts.resolve_public_addresses(self._host, 443), send_by, slot)
            connection = artifacts._PinnedHTTPSConnection(
                addresses[0], 443, server_hostname=self._host, timeout=artifacts.remaining_retrieval_timeout(send_by),
            )
        except Exception as error:  # noqa: BLE001 - nothing has left, whatever failed
            raise _failed(error, dispatched=False) from None

        with closing(connection):
            preflight_cancelled = threading.Event()

            def connect() -> None:
                try:
                    connection.connect()
                finally:
                    # A timed-out connect may publish its socket after the waiting caller has closed.
                    if preflight_cancelled.is_set():
                        artifacts._cancel_connection(connection)

            try:
                connection.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
                connection.putheader("Host", self._host)
                connection.putheader("Accept-Encoding", "identity")
                connection.putheader(*self._auth_header)
            except (ValueError, http.client.HTTPException):
                raise SupplierTransportError(dispatched=False, cause="invalid_request") from None
            try:
                self._wait(connect, send_by, slot)
                socket = connection.sock
                # A live read stays silent until its reply is ready, so the socket may wait for all of the reply's time.
                socket.settimeout(reply_seconds)
            except Exception as error:  # noqa: BLE001 - nothing has left, whatever failed
                preflight_cancelled.set()
                artifacts._cancel_connection(connection)
                raise _failed(error, dispatched=False) from None

            budget = artifacts.FetchBudget(max_file_bytes=max_bytes, max_total_bytes=max_bytes)

            def read_reply() -> SupplierResponse:
                # Keep the socket on the connection so cancellation also interrupts a close-delimited reply.
                with http.client.HTTPResponse(socket, method="GET") as response:
                    response.begin()
                    declared = response.length
                    if declared is not None:
                        budget.validate_content_length(declared)
                    body = response.read(max_bytes + 1)
                    budget.consume(len(body))
                    if declared is not None and len(body) != declared:
                        raise http.client.IncompleteRead(body)
                    return SupplierResponse(response.status, body)

            reply_by = time.monotonic() + reply_seconds
            try:
                # An explicit TLS preflight owns the only socket. endheaders writes the first request bytes.
                connection.auto_open = False
                connection.endheaders()
                return self._wait(read_reply, reply_by, slot)
            except Exception as error:  # noqa: BLE001 - the request may have left, so every failure is a lost reply
                artifacts._cancel_connection(connection)
                raise _failed(error, dispatched=True) from None
