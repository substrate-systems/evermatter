"""Persistent ASGI ingress for a replaceable managed service worker.

The caller owns upstream clients and closes the old one only after finite
requests drain and standalone GET streams detach.

The same ingress serves the public listener and, when configured, a
loopback-only local listener (`add-authenticated-local-ingress`). Every inbound
`x-exomem-internal-*` header is dropped whichever listener received it; only a
request the local listener admitted is forwarded with the local stamp and this
manager's proof.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import wire_headers
from .read_door_ingress import Copy, DoorReply, DoorUpstream, held_body

ASGIMessage = dict[str, Any]
Receive = Callable[[], Awaitable[ASGIMessage]]
Send = Callable[[ASGIMessage], Awaitable[None]]

logger = logging.getLogger(__name__)

#: Headers a client may never supply: the manager is their only author.
INTERNAL_HEADER_PREFIX = b"x-exomem-internal-"
#: The internal prefix under both spellings; a caller may supply neither, so
#: the listeners strip each before it reaches an author.
INTERNAL_HEADER_PREFIXES: tuple[bytes, ...] = tuple(
    spelling.encode("latin-1")
    for spelling in wire_headers.spellings(INTERNAL_HEADER_PREFIX.decode("latin-1"))
)
INGRESS_STAMP_HEADER = b"x-exomem-internal-ingress"
INGRESS_PROOF_HEADER = b"x-exomem-internal-ingress-proof"
#: How long a managed worker keeps an idle connection from its supervisor. The
#: supervisor's pool of every release keeps one for httpx's default 5 s. A worker
#: that also closes it after 5 s can close it while a reused request is in flight,
#: and the ingress answers 503 for a request the worker never read. At 30 s the pool
#: drops the connection first unless reading a response takes the supervisor 25 s.
WORKER_KEEP_ALIVE_SECONDS = 30
#: How a manager hands its per-process proof to the workers it spawns. A worker
#: without it honours no stamp, which keeps a new worker inert under a manager
#: that predates stripping.
INGRESS_KEY_ENV = "EVERMATTER_INTERNAL_INGRESS_KEY"
#: Set by the local listener or by the worker after verifying the manager's proof.
LOCAL_INGRESS_SCOPE_KEY = "evermatter.local_ingress"
READINESS_PATH = "/health/ready"

_TRANSIT_HEADERS = frozenset({b"cf-ray", b"cf-connecting-ip"})
#: Literal loopback only: `localhost` is a name /etc/hosts decides, and any
#: other name is how a rebinding page would arrive.
_LOOPBACK_HOST = re.compile(rb"(?:127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
#: The local listener's routes, fixed by the `local-client-ingress` spec.
_LOCAL_EXACT_PATHS = frozenset({b"/mcp", b"/upload", b"/upload/sessions", b"/health"})  # nosemgrep: ep-word-set -- spec-fixed routes.
#: Leading segments whose subpaths are routes: `/api/...`, `/health/...`, `/upload/sessions/...`.
_LOCAL_PREFIXES = frozenset({(b"api",), (b"health",), (b"upload", b"sessions")})  # nosemgrep: ep-word-set -- spec-fixed routes.


def _local_path_allowed(raw_path: bytes) -> bool:
    """Whether a raw request path is one of the local listener's routes.

    Judged on the raw bytes the ingress forwards, not the decoded path: any
    escape, backslash, empty or dot segment is refused rather than normalised,
    so what is checked here is exactly what the worker routes.
    """
    if not raw_path.startswith(b"/") or b"%" in raw_path or b"\\" in raw_path:
        return False
    if any(byte < 0x21 or byte > 0x7E for byte in raw_path):
        return False
    segments = raw_path[1:].split(b"/")
    if any(segment in (b"", b".", b"..") for segment in segments):
        return False
    if raw_path in _LOCAL_EXACT_PATHS:
        return True
    return any(
        len(segments) > len(prefix) and tuple(segments[: len(prefix)]) == prefix
        for prefix in _LOCAL_PREFIXES
    )


def local_refusal(scope: ASGIMessage) -> str | None:
    """Why a request may not use the local listener, or None when it may.

    `transit` (it came through Cloudflare), `origin` (a browser sent it),
    `host` (not literally loopback) or `path` (outside the allowlist). The
    worker applies the same predicate to a stamped request.
    """
    hosts: list[bytes] = []
    for name, value in scope.get("headers") or ():
        lowered = name.lower()
        if lowered in _TRANSIT_HEADERS:
            return "transit"
        if lowered == b"origin":
            return "origin"
        if lowered == b"host":
            hosts.append(value)
    if len(hosts) != 1 or _LOOPBACK_HOST.fullmatch(hosts[0]) is None:
        return "host"
    raw_path = scope.get("raw_path") or str(scope.get("path") or "").encode("latin-1")
    if not _local_path_allowed(raw_path):
        return "path"
    return None


def local_probe(scope: ASGIMessage) -> bool:
    """A direct loopback or proven managed probe can see readiness figures."""
    client = scope.get("client")
    loopback = client and client[0] in ("127.0.0.1", "::1")
    if not (loopback or scope.get(LOCAL_INGRESS_SCOPE_KEY) is True) or local_refusal(scope) is not None:
        return False
    # A proxy can reach a loopback listener. Forwarding headers only remove detail, never grant it.
    return not any(name.lower() in (b"forwarded", b"x-forwarded-for") for name, _ in scope.get("headers", ()))


_HOP_HEADERS = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    }
)
_MISSING = object()


@dataclass(frozen=True)
class IngressLimits:
    queue_requests: int = 64
    queue_bytes: int = 64 * 1024 * 1024
    body_bytes: int = 32 * 1024 * 1024
    body_timeout: float = 10.0
    queue_timeout: float = 45.0
    heartbeat_interval: float = 5.0
    stream_requests: int = 64
    #: How long a detached stream keeps retrying its upstream GET while the
    #: replacement is being promoted, and the first delay between attempts
    #: (`seamless-managed-worker-handoff` D11). The budget matches the
    #: supervisor's cutover budget: past it the stream is closed.
    reattach_budget: float = 40.0
    reattach_backoff: float = 0.25

    def __post_init__(self) -> None:
        for name in ("queue_requests", "queue_bytes", "body_bytes", "stream_requests"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        for name in ("body_timeout", "queue_timeout", "heartbeat_interval"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or not 0 < value < float("inf"):
                raise ValueError(f"{name} must be finite and positive")


@dataclass(eq=False, slots=True)
class _Admitted:
    """What a drain holder's label is derived from, kept by reference so no request pays for it."""

    started: float
    scope: ASGIMessage
    #: The queued body, or the bytes `_body_stream` already keeps for a `POST /mcp` call.
    body: bytes | bytearray | None = None
    complete: asyncio.Event | None = None


#: The MCP tool-name format. A client writes this string, so only a name of that shape is
#: echoed into a handoff record; anything else reads `unknown`.
_TOOL_NAME = re.compile(r"[A-Za-z0-9_.\-]{1,128}")
#: Labels are derived on the ingress's own loop between a failed drain and the resume, so a
#: larger body is not parsed and its tool reads `unknown`; so does a longer path, which no
#: worker route has.
_LABEL_BODY_BYTES = 1024 * 1024
_LABEL_PATH_CHARS = 200


def _holder_label(admitted: _Admitted) -> str:
    """`METHOD /path`, plus the tool for an MCP call; never the query, the arguments or a header."""
    scope = admitted.scope
    method = scope.get("method")
    raw_path = scope.get("raw_path") or str(scope.get("path") or "").encode("utf-8")
    try:
        path = raw_path.decode("ascii")
    except UnicodeDecodeError:
        return "unknown"
    if (
        not isinstance(method, str)
        or not method.isalpha()
        or not path.startswith("/")
        or len(path) > _LABEL_PATH_CHARS
        or not path.isprintable()
        or " " in path
    ):
        return "unknown"
    label = f"{method} {path}"
    if method != "POST" or scope.get("path") != "/mcp":
        return label
    body, complete = admitted.body, admitted.complete
    if not body or len(body) > _LABEL_BODY_BYTES or complete is None or not complete.is_set():
        return f"{label} unknown"
    try:
        message = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return f"{label} unknown"
    if not isinstance(message, dict):
        return f"{label} unknown"
    # `tools/call` is MCP's method token for a tool call; another method names no tool.
    if message.get("method") != "tools/call":
        return label
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if isinstance(name, str) and _TOOL_NAME.fullmatch(name):
        return f"{label} {name}"
    return f"{label} unknown"


@dataclass(eq=False)
class _Stream:
    detach: asyncio.Event = field(default_factory=asyncio.Event)
    detached: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


def _headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    connection_tokens = {
        part.strip().lower()
        for name, value in headers
        if name.lower() == b"connection"
        for part in value.split(b",")
    }
    removed = _HOP_HEADERS | connection_tokens
    return [(name, value) for name, value in headers if name.lower() not in removed]


def _request_headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    # The internal prefix is stripped under both spellings; writers flip in a
    # later release.
    return [
        (name, value)
        for name, value in _headers(headers)
        if not name.lower().startswith(INTERNAL_HEADER_PREFIXES)
    ]


def _request_id(body: bytes) -> object:
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return _MISSING
    if not isinstance(value, dict) or value.get("jsonrpc") != "2.0" or "id" not in value:
        return _MISSING
    request_id = value["id"]
    if isinstance(request_id, bool) or not isinstance(request_id, (str, int, float, type(None))):
        return _MISSING
    return request_id


async def _reply(send: Send, status: int, body: bytes, content_type: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _send_whole(send: Send, reply: DoorReply) -> None:
    try:
        await send({"type": "http.response.start", "status": reply.status, "headers": _headers(reply.headers)})
        await send({"type": "http.response.body", "body": reply.body})
    except Exception:  # noqa: BLE001 - downstream is gone
        pass


async def _to_nobody(_message: ASGIMessage) -> None:
    """The caller's end of a read that only the shadow asked for: its reply goes to the copy alone."""


def _jsonrpc_error(request_id: object, message: str, data: dict | None = None) -> bytes:
    error: dict[str, object] = {"code": -32000, "message": message}
    if data is not None:
        error["data"] = data
    return json.dumps(
        {"jsonrpc": "2.0", "id": request_id, "error": error}, separators=(",", ":")
    ).encode()


async def _undispatched(send: Send, status: int, reason: str, body: bytes | None = None) -> None:
    request_id = _request_id(body) if body is not None else _MISSING
    if request_id is not _MISSING:
        payload = _jsonrpc_error(request_id, f"Request not dispatched: {reason}")
        await _reply(send, 200, payload, b"application/json")
    else:
        await _reply(send, status, b"Request not dispatched", b"text/plain; charset=utf-8")


def _worker_stopped(request_id: object) -> bytes:
    """The JSON-RPC answer for a call whose worker died before it could answer."""
    return _jsonrpc_error(
        request_id,
        "The Evermatter worker stopped before this call finished. Retry the identical call now: "
        "a memory write retried this way returns its committed result, or says that its "
        "outcome needs checking, and is not applied twice.",
        {"status": "retryable"},
    )


async def _body_stream(
    receive: Receive, completed: asyncio.Event, seen: bytearray | None, keep_bytes: int
) -> AsyncIterator[bytes]:
    """Stream the request body, keeping up to `keep_bytes` of it in `seen` when one is given."""
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ConnectionError("downstream disconnected during request body")
        if message["type"] != "http.request":
            continue
        chunk = message.get("body", b"")
        if chunk:
            if seen is not None:
                seen.extend(chunk)
                if len(seen) > keep_bytes:
                    # Past the cap the prefix can never parse: hold nothing.
                    seen.clear()
                    seen = None
            yield chunk
        if not message.get("more_body", False):
            completed.set()
            return


async def _wait_disconnect(receive: Receive, body_complete: asyncio.Event) -> None:
    await body_complete.wait()
    while (await receive())["type"] != "http.disconnect":
        pass


class ServiceIngress:
    """ASGI proxy with bounded handoff admission and finite-operation ownership."""

    def __init__(
        self, limits: IngressLimits | None = None, *, ingress_key: str | None = None
    ) -> None:
        self.limits = limits or IngressLimits()
        #: The read door, when this service runs one. It is offered a request before the worker is.
        self.door: DoorUpstream | None = None
        # The stamp is written under both spellings; the worker-side guards
        # strip a caller's copies of either before it is applied.
        self._local_stamp: tuple[tuple[bytes, bytes], ...] = (
            tuple(
                wire_headers.write_pairs(
                    (
                        (INGRESS_STAMP_HEADER, b"local"),
                        (INGRESS_PROOF_HEADER, ingress_key.encode("ascii")),
                    )
                )
            )
            if ingress_key
            else ()
        )
        self._client: httpx.AsyncClient | None = None
        self._paused = True
        self._closed = False
        self._unavailable = False
        self._ready = asyncio.Event()
        #: Active finite requests and when each was forwarded (D9 of `unattended-managed-installs`).
        self._active: dict[asyncio.Task[None], _Admitted] = {}
        self._idle = asyncio.Event()
        self._idle.set()
        self._queued = 0
        self._queued_bytes = 0
        self._get_slots = 0
        self._streams: set[_Stream] = set()

    @property
    def stamps_local(self) -> bool:
        return bool(self._local_stamp)

    @property
    def stats(self) -> dict[str, int]:
        return {
            "active": len(self._active),
            "queued": self._queued,
            "queued_bytes": self._queued_bytes,
            "streams": len(self._streams),
        }

    def oldest_age(self) -> float | None:
        """Seconds the oldest active finite request has run, or None when none is active."""
        if not self._active:
            return None
        return time.monotonic() - min(admitted.started for admitted in self._active.values())

    def holders(self, limit: int = 5) -> list[dict[str, Any]]:
        """The oldest active finite requests as `{call, age_s}`, oldest first.

        A supervisor asks only when a drain fails, so each label is derived here, for
        these few requests, and never on the request path.
        """
        now = time.monotonic()
        oldest = heapq.nsmallest(limit, self._active.values(), key=lambda admitted: admitted.started)
        return [
            {"call": _holder_label(admitted), "age_s": round(now - admitted.started, 1)}
            for admitted in oldest
        ]

    def pause(self) -> None:
        self._paused = True
        self._ready.clear()

    def resume(self, client: httpx.AsyncClient | None = None) -> None:
        if self._closed:
            raise RuntimeError("ingress is closed")
        if client is not None:
            self._client = client
        if self._client is None:
            raise RuntimeError("no worker client installed")
        self._unavailable = False
        self._paused = False
        self._ready.set()

    def unavailable(self) -> None:
        self._client = None
        self.pause()
        self._unavailable = True
        self._ready.set()

    async def drain(self, timeout: float) -> bool:
        if timeout < 0:
            raise ValueError("timeout must be nonnegative")
        try:
            await asyncio.wait_for(self._idle.wait(), timeout)
        except TimeoutError:
            return False
        return True

    async def detach_streams(self) -> None:
        streams = tuple(self._streams)
        for stream in streams:
            stream.detach.set()
        if streams:
            await asyncio.gather(*(stream.detached.wait() for stream in streams))

    async def aclose(self) -> None:
        self._closed = True
        self.unavailable()
        streams = tuple(self._streams)
        for stream in streams:
            stream.detach.set()
        await asyncio.gather(
            *self._active, *(s.task for s in streams if s.task), return_exceptions=True
        )
        if self.door is not None:
            await self.door.aclose()

    async def __call__(self, scope: ASGIMessage, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["type"] != "http":
            return

        is_get_stream = scope.get("method") == "GET" and scope.get("path") == "/mcp"
        if is_get_stream:
            if self._get_slots >= self.limits.stream_requests:
                await _undispatched(send, 503, "stream capacity exhausted")
                return
            self._get_slots += 1

        if self._closed or self._unavailable:
            if is_get_stream:
                self._get_slots -= 1
            await _undispatched(send, 503, "worker unavailable")
            return
        if self._paused or self._client is None:
            try:
                client, body = await self._queue(receive, send)
            except BaseException:
                if is_get_stream:
                    self._get_slots -= 1
                raise
            if client is None:
                if is_get_stream:
                    self._get_slots -= 1
                return
        else:
            client, body = self._client, None

        admitted = _Admitted(time.monotonic(), scope)
        task = asyncio.create_task(
            self._forward(scope, receive, send, client, body, is_get_stream, admitted)
        )
        self._active[task] = admitted
        self._idle.clear()
        task.add_done_callback(lambda done: self._finished(done, is_get_stream))
        await asyncio.shield(task)

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await self.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return

    def _finished(self, task: asyncio.Task[None], is_get_stream: bool) -> None:
        self._active.pop(task, None)
        if is_get_stream:
            self._get_slots -= 1
        if not self._active:
            self._idle.set()

    async def _queue(self, receive: Receive, send: Send) -> tuple[httpx.AsyncClient | None, bytes]:
        if self._queued >= self.limits.queue_requests:
            await _undispatched(send, 503, "queue full")
            return None, b""
        self._queued += 1  # Reserve before the first body read.
        loop = asyncio.get_running_loop()
        started = loop.time()
        body = bytearray()
        try:
            body_deadline = min(
                started + self.limits.body_timeout, started + self.limits.queue_timeout
            )
            while True:
                remaining = body_deadline - loop.time()
                if remaining <= 0:
                    await _undispatched(send, 408, "body read timed out")
                    return None, b""
                try:
                    # Keep cancellation on this task: Python 3.11 wait_for can
                    # swallow it when the child finishes in the same turn.
                    async with asyncio.timeout(remaining):
                        message = await receive()
                except TimeoutError:
                    await _undispatched(send, 408, "body read timed out")
                    return None, b""
                if message["type"] == "http.disconnect":
                    return None, b""
                if message["type"] != "http.request":
                    continue
                chunk = message.get("body", b"")
                if (
                    len(body) + len(chunk) > self.limits.body_bytes
                    or self._queued_bytes + len(chunk) > self.limits.queue_bytes
                ):
                    await _undispatched(send, 413, "queued body limit exceeded")
                    return None, b""
                body.extend(chunk)
                self._queued_bytes += len(chunk)
                if not message.get("more_body", False):
                    break

            remaining = started + self.limits.queue_timeout - loop.time()
            if remaining <= 0:
                await _undispatched(send, 503, "queue wait timed out", bytes(body))
                return None, b""
            try:
                async with asyncio.timeout(remaining):
                    await self._ready.wait()
            except TimeoutError:
                await _undispatched(send, 503, "queue wait timed out", bytes(body))
                return None, b""
            if self._closed or self._unavailable or self._client is None or self._paused:
                await _undispatched(send, 503, "worker unavailable", bytes(body))
                return None, b""
            return self._client, bytes(body)
        finally:
            self._queued -= 1
            self._queued_bytes -= len(body)

    async def _forward(
        self,
        scope: ASGIMessage,
        receive: Receive,
        send: Send,
        client: httpx.AsyncClient,
        body: bytes | None,
        is_get_stream: bool,
        admitted: _Admitted,
    ) -> None:
        raw_path = scope.get("raw_path") or scope["path"].encode("utf-8")
        query = scope.get("query_string") or b""
        target = raw_path + (b"?" + query if query else b"")
        url = client.base_url.copy_with(raw_path=target)
        headers = _request_headers(scope.get("headers") or [])
        if scope.get("path") == READINESS_PATH:
            if local_probe(scope):
                # The worker's Unix socket has no peer IP, so use the manager's existing local proof.
                headers.extend(self._local_stamp)
            else:
                headers.append((b"forwarded", b"for=unknown"))
        elif scope.get(LOCAL_INGRESS_SCOPE_KEY) is True:
            headers.extend(self._local_stamp)
        copy = None
        if self.door is not None and self.door.may_want(scope):
            if body is None:
                body, receive = await held_body(receive)
            if body is not None:
                async def ask_worker(
                    again: Copy, asked: tuple[tuple[bytes, bytes], ...] = tuple(headers), body: bytes = body,
                ) -> None:
                    await self._ask_worker(
                        scope, receive, _to_nobody, client, url, [*asked, *again.headers], body, False,
                        _Admitted(time.monotonic(), scope), again)

                if not self.door.wants(scope, body):
                    copy = self.door.copy(scope, target, headers, body, ask_worker)
                else:
                    answer = await self.door.offer(scope, target, headers, body)
                    if isinstance(answer, DoorReply):
                        try:
                            await _send_whole(send, answer)
                        finally:  # also for a caller who is gone, or no later reply would be compared
                            if answer.sample is not None:
                                self.door.compare_served(answer.sample, scope, target, headers, ask_worker)
                        return
                    # The door passed, so the worker answers. It receives this request for the first time.
                    passed, copy = answer
                    headers.append(passed)
        if copy is not None:
            headers.extend(copy.headers)
        try:
            await self._ask_worker(scope, receive, send, client, url, headers, body, is_get_stream, admitted, copy)
        finally:
            if copy is not None:
                copy.end()

    async def _ask_worker(
        self,
        scope: ASGIMessage,
        receive: Receive,
        send: Send,
        client: httpx.AsyncClient,
        url: httpx.URL,
        headers: list[tuple[bytes, bytes]],
        body: bytes | None,
        is_get_stream: bool,
        admitted: _Admitted,
        copy: Copy | None,
    ) -> None:
        """Send the request to the worker and its reply to the caller, and to ``copy`` as it passes."""
        body_complete = asyncio.Event()
        if body is not None:
            body_complete.set()
        # Only an MCP call carries a JSON-RPC id to answer by; uploads are never kept.
        seen = bytearray() if scope.get("method") == "POST" and scope.get("path") == "/mcp" else None
        admitted.body, admitted.complete = (body if body is not None else seen), body_complete
        request = httpx.Request(
            scope["method"],
            url,
            headers=headers,
            content=body
            if body is not None
            else _body_stream(receive, body_complete, seen, self.limits.body_bytes),
        )

        def request_id() -> object:
            if not body_complete.is_set():
                return _MISSING
            if body is not None:
                return _request_id(body)
            return _request_id(bytes(seen)) if seen else _MISSING

        try:
            response = await client.send(request, stream=True, follow_redirects=False)
        except Exception as error:  # noqa: BLE001 - transport failure has ambiguous dispatch status
            if isinstance(error, httpx.ConnectError) and body is not None:
                # A queued call whose worker refused the connection was never sent.
                try:
                    await _undispatched(send, 503, "worker unavailable", body)
                except Exception:  # noqa: BLE001 - downstream is gone
                    pass
                return
            answered = request_id()
            try:
                if answered is _MISSING:
                    await _reply(send, 503, b"Worker unavailable", b"text/plain; charset=utf-8")
                else:
                    await _reply(send, 200, _worker_stopped(answered), b"application/json")
            except Exception:  # noqa: BLE001 - downstream is gone
                pass
            return

        stream: _Stream | None = None
        if is_get_stream and response.status_code == 200 and _is_sse(response):
            stream = _Stream(task=asyncio.current_task())
            self._streams.add(stream)
            self._active.pop(asyncio.current_task(), None)
            if not self._active:
                self._idle.set()

        if copy is not None:
            copy.status = response.status_code
        deliver = True
        try:
            try:
                await send(
                    {
                        "type": "http.response.start",
                        "status": response.status_code,
                        "headers": _headers(list(response.headers.raw)),
                    }
                )
            except Exception:  # noqa: BLE001 - keep consuming a forwarded finite response
                deliver = False
            if stream is not None:
                if deliver:
                    await self._relay_stream(
                        stream, response, scope, headers, receive, body_complete, send
                    )
            else:
                chunks = (
                    _consumed_body(response)
                    if response.is_stream_consumed
                    else response.aiter_raw()
                )
                try:
                    async for chunk in chunks:
                        if copy is not None:
                            copy.part(chunk)
                        if deliver:
                            try:
                                await send(
                                    {"type": "http.response.body", "body": chunk, "more_body": True}
                                )
                            except Exception:  # noqa: BLE001 - keep draining after disconnect
                                deliver = False
                except httpx.TransportError as error:
                    # The worker died mid-response. An event stream can still carry the
                    # call's answer; a partial JSON body cannot, so that one stays broken.
                    answered = request_id()
                    if not _is_sse(response) or answered is _MISSING:
                        raise
                    logger.warning(
                        "worker stopped before answering a streamed call: %s",
                        type(error).__name__,
                    )
                    if deliver:
                        try:
                            await send(
                                {
                                    "type": "http.response.body",
                                    # The blank line ends any event the worker left half-written.
                                    "body": b"\n\nevent: message\ndata: "
                                    + _worker_stopped(answered)
                                    + b"\n\n",
                                    "more_body": True,
                                }
                            )
                        except Exception:  # noqa: BLE001 - downstream is gone
                            deliver = False
                else:
                    if copy is not None:
                        copy.whole = True
            if deliver:
                try:
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
                except Exception:  # noqa: BLE001 - response is already consumed
                    pass
        finally:
            await response.aclose()
            if stream is not None:
                self._streams.discard(stream)
                stream.detached.set()

    async def _relay_stream(
        self,
        stream: _Stream,
        response: httpx.Response,
        scope: ASGIMessage,
        headers: list[tuple[bytes, bytes]],
        receive: Receive,
        body_complete: asyncio.Event,
        send: Send,
    ) -> None:
        disconnect = asyncio.create_task(_wait_disconnect(receive, body_complete))
        try:
            while True:
                iterator = response.aiter_raw().__aiter__()
                while True:
                    next_chunk = asyncio.create_task(anext(iterator))
                    detach = asyncio.create_task(stream.detach.wait())
                    done, _ = await asyncio.wait(
                        {next_chunk, detach, disconnect}, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in (next_chunk, detach):
                        if task not in done:
                            task.cancel()
                    # Gather also retrieves an exception if detach and next_chunk finish together.
                    await asyncio.gather(next_chunk, detach, return_exceptions=True)
                    if disconnect in done:
                        return
                    if detach in done:
                        await response.aclose()
                        stream.detached.set()
                        break
                    try:
                        chunk = next_chunk.result()
                    except StopAsyncIteration:
                        return
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})

                deadline: float | None = None
                backoff = self.limits.reattach_backoff
                while not self._closed and not self._unavailable:
                    ready = asyncio.create_task(self._ready.wait())
                    done, _ = await asyncio.wait(
                        {ready, disconnect},
                        timeout=self.limits.heartbeat_interval,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if ready not in done:
                        ready.cancel()
                    await asyncio.gather(ready, return_exceptions=True)
                    if disconnect in done:
                        return
                    if ready not in done:
                        await send(
                            {
                                "type": "http.response.body",
                                "body": b": keepalive\n\n",
                                "more_body": True,
                            }
                        )
                        continue
                    client = self._client
                    if client is None or self._paused:
                        continue
                    target = (scope.get("raw_path") or scope["path"].encode()) + (
                        b"?" + scope["query_string"] if scope.get("query_string") else b""
                    )
                    request = httpx.Request(
                        "GET", client.base_url.copy_with(raw_path=target), headers=headers
                    )
                    assert stream.task is not None
                    self._active[stream.task] = _Admitted(time.monotonic(), scope)
                    self._idle.clear()
                    if deadline is None:
                        deadline = time.monotonic() + self.limits.reattach_budget
                    retry = False
                    try:
                        try:
                            candidate = await client.send(
                                request, stream=True, follow_redirects=False
                            )
                        except Exception:  # noqa: BLE001 - the replacement may not answer yet
                            retry = True
                        else:
                            if candidate.status_code in _DEFINITIVE_DENIALS:
                                # A refused credential is an answer, not a
                                # transition; retrying cannot change it.
                                await candidate.aclose()
                                return
                            if candidate.status_code != 200 or not _is_sse(candidate):
                                await candidate.aclose()
                                retry = True
                            else:
                                response = candidate
                                stream.detach.clear()
                                stream.detached.clear()
                    finally:
                        self._active.pop(stream.task, None)
                        if not self._active:
                            self._idle.set()
                    if not retry:
                        break
                    # The replacement is being promoted. Keep the client's
                    # stream alive inside the cutover budget instead of closing
                    # it on the first non-success (D11).
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b": keepalive\n\n",
                            "more_body": True,
                        }
                    )
                    done, _ = await asyncio.wait(
                        {disconnect}, timeout=min(backoff, remaining)
                    )
                    if disconnect in done:
                        return
                    backoff = min(backoff * 2, self.limits.heartbeat_interval)
                else:
                    return
        finally:
            disconnect.cancel()
            await asyncio.gather(disconnect, return_exceptions=True)
            await response.aclose()


#: A credential the replacement refuses is a definitive answer; every other
#: non-success is treated as "not promoted yet" and retried.
_DEFINITIVE_DENIALS = frozenset({401, 403})


def _is_sse(response: httpx.Response) -> bool:
    return (
        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        == "text/event-stream"
    )


async def _consumed_body(response: httpx.Response) -> AsyncIterator[bytes]:
    if response.content:
        yield response.content


class LocalListener:
    """ASGI door for same-machine clients on the managed service's loopback port.

    Refused requests are answered here and never reach the worker; admitted
    ones are marked on the scope so the shared ingress stamps them. Lifespan
    is not delegated: closing this door must never close the shared ingress.
    """

    def __init__(self, ingress: ServiceIngress) -> None:
        if not ingress.stamps_local:
            raise ValueError("the local listener needs an ingress configured with a proof key")
        self.ingress = ingress

    async def __call__(self, scope: ASGIMessage, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        reason = local_refusal(scope)
        if reason is not None:
            # Content-free: the reason code only, never a header, path or body.
            logger.warning("event=local_ingress_refused where=listener reason=%s", reason)
            body = json.dumps(
                {"error": "local_ingress_refused", "reason": reason}, separators=(",", ":")
            ).encode()
            await _reply(send, 404 if reason == "path" else 403, body, b"application/json")
            return
        await self.ingress({**scope, LOCAL_INGRESS_SCOPE_KEY: True}, receive, send)
