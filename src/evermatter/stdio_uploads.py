"""The port of a stdio server, which is open only while one of its uploads is (`let-a-local-install-take-a-file` D3).

A stdio server has no address. So the first upload opens one on `127.0.0.1`, at a port that the system picks, and the
port closes when no upload of this process can use it any more. The listener runs on its own thread and event loop, so
it never waits for the loop that answers the tools.

It answers `POST /upload` for a ticket that this process issued, and nothing else: neither the tools, nor the REST
routes, nor the general upload key. Its thread starts from an empty context, because a request that inherited the tool
call's context would look like the proven stdio client.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import logging
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from uvicorn.protocols.http.h11_impl import H11Protocol

log = logging.getLogger(__name__)

#: The sends that are answered at the same time. One more is asked to come again.
SENDS = 8
#: The open connections, senders and others. A connection above it is closed unread.
CONNECTIONS = 2 * SENDS
#: A connection without a whole request, or a body that is not complete, ends after this long without a byte.
IDLE_SECONDS = 60.0
_START_SECONDS = 15.0
_STOP_SECONDS = 5
_CHECK_TICKS = 5  # uvicorn ticks every 0.1 s
_PATH = "/upload"
_NO_STORE = {"Cache-Control": "no-store"}


class PortUnavailable(Exception):
    """This computer gave the server no port to take a file at."""


@dataclass
class _Upload:
    """One ticket that this process issued. `sending` counts its requests that have no answer yet."""

    vault_root: Path
    expires: float
    sending: int = 0
    ended: bool = False


_lock = threading.Lock()
#: By the digest of the ticket's secret, which is also the name of its private record.
_uploads: dict[str, _Upload] = {}
_listener: _Listener | None = None


@contextlib.contextmanager
def reserved() -> Iterator[_Listener]:
    """The open listener, for a caller that is about to issue an upload. The port stays open only if it issues one."""
    global _listener
    with _lock:
        if _listener is None or _listener.stopping:
            _listener = _Listener()
        listener = _listener
        listener.reservations += 1
    try:
        yield listener
    finally:
        with _lock:
            listener.reservations -= 1
        _close_when_unused()


def issued(vault_root: Path, key: str, expires: float) -> None:
    """Admit the ticket whose record is named `key`. The caller holds a reservation."""
    with _lock:
        _uploads[key] = _Upload(Path(vault_root), expires)


def address() -> str | None:
    """Where this process listens now, or None while its port is closed."""
    with _lock:
        return None if _listener is None or _listener.stopping else _listener.address


def _close_when_unused() -> None:
    """Close the port when every upload has its answer or has ended.

    A ticket's record is removed when a send uses it, and comes back when that send kept nothing. So an upload is open
    while its record exists, its time runs, or a send of it has no answer yet.
    """
    from . import upload_handoff

    with _lock:
        if _listener is None or _listener.stopping:
            return
        now = time.time()
        for key, upload in list(_uploads.items()):
            if upload.sending:
                continue
            upload.ended = upload.ended or not upload_handoff.ticket_recorded(upload.vault_root, key)
            if upload.expires <= now:
                del _uploads[key]
        if _listener.reservations == 0 and all(upload.ended for upload in _uploads.values()):
            _listener.stop()


def _refused(status: int, code: str, reason: str) -> Response:
    """A refusal to a request that is no sender's. It tells nothing about the memory."""
    return JSONResponse({"outcome": f"Not sent: {reason}.", "code": code, "reason": reason}, status_code=status,
                        headers=_NO_STORE)


class _Listener:
    """One open port and the thread that serves it."""

    def __init__(self) -> None:
        self.reservations = 0
        self.stopping = False
        self._sending = 0
        try:
            # Listening from here on: a send that is quicker than the thread waits in the queue of the socket.
            self._socket = socket.create_server(("127.0.0.1", 0))
        except OSError as error:
            raise PortUnavailable(str(error)) from error
        self.address = f"http://127.0.0.1:{self._socket.getsockname()[1]}"
        self._server = _Server(uvicorn.Config(
            # uvicorn does not recognise a bound method as an ASGI 3 application by itself.
            self._answer, interface="asgi3", http=_Connection, ws="none", lifespan="off", proxy_headers=False, server_header=False,
            reset_contextvars=True, timeout_graceful_shutdown=_STOP_SECONDS,
            # Logging is process-wide: a log config here would rerun dictConfig, whose access log goes to standard output.
            log_config=None,
        ))
        threading.Thread(
            target=contextvars.Context().run, args=(self._run,), name="evermatter-stdio-uploads", daemon=True).start()
        if not self._server.ready.wait(_START_SECONDS) or not self._server.started:
            self.stop()
            raise PortUnavailable("the server could not start to listen")

    def stop(self) -> None:
        self.stopping = True
        self._server.should_exit = True

    def _run(self) -> None:
        try:
            asyncio.run(self._server.serve(sockets=[self._socket]))
        except BaseException:  # noqa: BLE001 - this thread has no caller, and a dead listener must not look open
            log.warning("the address for a file ended early", exc_info=True)
        finally:
            self.stopping = True
            self._server.ready.set()
            self._socket.close()

    async def _answer(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        response = await self._respond(scope, receive)
        await response(scope, receive, send)

    async def _respond(self, scope, receive) -> Response:
        headers = Headers(scope=scope)
        # A page that points its own name at this address sends that name, and a page on another site its own origin.
        if headers.getlist("host") != [self.address.removeprefix("http://")]:
            return _refused(403, "FOREIGN_HOST", "this address takes no request under another name")
        if headers.getlist("origin") not in ([], [self.address]):
            return _refused(403, "FOREIGN_ORIGIN", "this address takes no request from another page")
        if scope["path"] != _PATH or scope["method"] != "POST":
            return _refused(404, "NOT_FOUND", "nothing is served here")
        if self._sending >= SENDS:
            return _refused(503, "UPLOADS_BUSY", "several files are being sent at once, and this upload still works. "
                            "Send the file again in a moment")
        self._sending += 1
        try:
            return await self._send(Request(scope, receive=_patient(receive)), headers)
        finally:
            self._sending -= 1

    async def _send(self, request: Request, headers: Headers) -> Response:
        from . import server_transfer, upload_handoff

        presented = headers.get("authorization", "").removeprefix("Bearer ").strip()
        secret = upload_handoff.parse_ticket(presented)
        key = None if secret is None else hashlib.sha256(secret.encode("ascii")).hexdigest()
        with _lock:
            upload = None if key is None else _uploads.get(key)
            if upload is not None:
                upload.sending += 1
        if upload is None:
            return server_transfer.handoff_unavailable()
        try:
            return await server_transfer.receive_ticket(
                upload.vault_root, request, presented, at_stdio_port=True)
        finally:
            with _lock:
                upload.sending -= 1


def _patient(receive):
    """`receive`, which reads a body that stands still for `IDLE_SECONDS` as a sender that went away."""
    complete = False

    async def read():
        nonlocal complete
        if complete:
            return await receive()
        try:
            message = await asyncio.wait_for(receive(), IDLE_SECONDS)
        except TimeoutError:
            return {"type": "http.disconnect"}
        complete = not message.get("more_body", False)
        return message

    return read


class _Connection(H11Protocol):
    """One connection, closed unread above `CONNECTIONS`, or when it sends no whole request head in time."""

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        self._head = self.loop.call_later(IDLE_SECONDS, self._end_without_request)
        if len(self.connections) > CONNECTIONS:
            transport.abort()

    def _end_without_request(self) -> None:
        if self.cycle is None:
            self.transport.abort()

    def connection_lost(self, exc) -> None:
        self._head.cancel()
        super().connection_lost(exc)


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = threading.Event()

    # The stdio server owns the signals of the process.
    @contextlib.contextmanager
    def capture_signals(self):  # type: ignore[override]
        yield

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()

    async def on_tick(self, counter: int) -> bool:
        if counter % _CHECK_TICKS == 0 and not self.should_exit:
            await asyncio.to_thread(_close_when_unused)
        return await super().on_tick(counter)
