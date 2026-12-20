"""One bounded HTTPS request to a configured supplier."""

from __future__ import annotations

import http.client
import math
import sys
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
    headers: Mapping[str, str]
    body: bytes


class SupplierTransportError(RuntimeError):
    """Whether a failed exchange may already have incurred a supplier charge."""

    def __init__(self, *, dispatched: bool, cause: str):
        super().__init__("supplier response unavailable" if dispatched else "supplier request was not sent")
        self.dispatched = dispatched
        self.cause = cause


class SupplierTransport:
    """A fixed HTTPS origin and its trusted adapter's authentication header.

    The broker owns job admission. The supplier-only I/O slots remain held by
    blocking socket workers until they exit, even if a broker job times out.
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
        name, value = auth_header
        # These HTTP fields control routing and framing, so adapter authentication cannot set them.
        # nosemgrep: ep-word-set -- closed HTTP transport and proxy fields.
        if name.lower() in {"host", "content-length", "transfer-encoding", "connection", "accept-encoding",
                           "proxy-authorization", "upgrade", "expect", "trailer", "te"}:
            raise ValueError("the supplier authentication header is invalid")
        if not value.isascii() or not value.isprintable():
            raise ValueError("the supplier authentication header is invalid")
        self._host = parts.hostname.encode("idna").decode("ascii")
        self._auth_header = auth_header
        self._io_slots = io_slots

    def _wait(self, operation: Callable, deadline: float):
        stop_at = min(deadline, time.monotonic() + artifacts.remaining_retrieval_timeout(deadline))
        return request_budget.bounded_blocking_call(
            operation, remaining=lambda: stop_at - time.monotonic(), slots=self._io_slots,
        )

    def get(
        self, endpoint: str, query: Mapping[str, str], *, deadline: float, max_bytes: int,
        before_dispatch: Callable[[], bool],
    ) -> SupplierResponse:
        """Send an adapter-selected path with a monotonic deadline.

        Admission must return True to send. Its exception propagates with no
        request sent. A network failure after the send starts is uncertain.
        """
        if (not endpoint.startswith("/") or endpoint.startswith("//") or "\\" in endpoint
                or urlsplit(endpoint).path != endpoint):
            raise ValueError("the supplier endpoint must be an origin path")
        if type(max_bytes) is not int or not 0 <= max_bytes < sys.maxsize or not math.isfinite(deadline):
            raise ValueError("the supplier requires a finite deadline and a nonnegative byte limit")
        target = endpoint + ("?" + urlencode(query) if query else "")
        try:
            # Resolve on the supplier's own slots: a deadline lookup would hold the resolver workers
            # that direct origin fetches share, so a stalled supplier lookup could stop them.
            addresses = self._wait(lambda: artifacts.resolve_public_addresses(self._host, 443), deadline)
            connection = artifacts._PinnedHTTPSConnection(
                addresses[0], 443, server_hostname=self._host, timeout=artifacts.remaining_retrieval_timeout(deadline),
            )
        except artifacts.SafeFetchError as error:
            raise SupplierTransportError(dispatched=False, cause=error.cause or "not_public") from None
        except OSError as error:
            raise SupplierTransportError(dispatched=False, cause=artifacts._cause_of(error) or "reset") from None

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
                host_header = f"[{self._host}]" if ":" in self._host else self._host
                connection.putheader("Host", host_header)
                connection.putheader("Accept-Encoding", "identity")
                connection.putheader(*self._auth_header)
            except (ValueError, http.client.HTTPException):
                raise SupplierTransportError(dispatched=False, cause="invalid_request") from None
            try:
                self._wait(connect, deadline)
                socket = connection.sock
                artifacts.remaining_retrieval_timeout(deadline)
            except (artifacts.SafeFetchError, OSError, http.client.HTTPException) as error:
                preflight_cancelled.set()
                artifacts._cancel_connection(connection)
                cause = error.cause if isinstance(error, artifacts.SafeFetchError) else artifacts._cause_of(error)
                raise SupplierTransportError(dispatched=False, cause=cause or "reset") from None

            if before_dispatch() is not True:
                raise SupplierTransportError(dispatched=False, cause="refused")
            try:
                socket.settimeout(artifacts.remaining_retrieval_timeout(deadline))
            except (artifacts.SafeFetchError, OSError) as error:
                cause = error.cause if isinstance(error, artifacts.SafeFetchError) else artifacts._cause_of(error)
                raise SupplierTransportError(dispatched=False, cause=cause or "reset") from None

            budget = artifacts.FetchBudget(max_file_bytes=max_bytes, max_total_bytes=max_bytes)

            def read_reply() -> SupplierResponse:
                # Keep the socket on the connection so cancellation also interrupts a close-delimited reply.
                with http.client.HTTPResponse(socket, method="GET") as response:
                    response.begin()
                    declared = response.length
                    if declared is not None:
                        budget.validate_content_length(declared)
                    socket.settimeout(artifacts.remaining_retrieval_timeout(deadline))
                    body = response.read(max_bytes + 1)
                    budget.consume(len(body))
                    if declared is not None and len(body) != declared:
                        raise http.client.IncompleteRead(body)
                    # nosemgrep: ep-word-set -- closed response header subset for the supplier adapter.
                    headers = {key: value for key, value in artifacts.signal_headers(response).items()
                               if key in {"content-type", "content-length", "retry-after"}}
                    return SupplierResponse(response.status, headers, body)

            try:
                # An explicit TLS preflight owns the only socket. endheaders writes the first request bytes.
                connection.auto_open = False
                connection.endheaders()
                return self._wait(read_reply, deadline)
            except (artifacts.SafeFetchError, OSError, http.client.HTTPException) as error:
                artifacts._cancel_connection(connection)
                cause = error.cause if isinstance(error, artifacts.SafeFetchError) else artifacts._cause_of(error)
                raise SupplierTransportError(dispatched=True, cause=cause or "reset") from None
