"""Raw, bearer-redacting authorization-session carrier primitives."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from io import TextIOWrapper
from pathlib import Path
from queue import Full, Queue
from time import monotonic
from typing import Any, BinaryIO, Final
from urllib.parse import quote_plus, unquote_plus

import anyio
import mcp.types
from anyio.lowlevel import RunVar
from fastmcp.exceptions import PromptError, ResourceError, ToolError
from fastmcp.server.middleware.middleware import Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from mcp.os.win32.utilities import rebind_std_handle_to_fd
from mcp.shared.message import ServerMessageMetadata, SessionMessage
from mcp.types import jsonrpc_message_adapter

from .. import (
    auth_sessions,
    capabilities,
    request_budget,
    state_paths,
    wire_headers,
    write_intake,
    write_intake_access,
    write_intake_notice,
)
from ..cli_ops import error_dict
from ..command_surface import (
    agent_refusal_result,
    mcp_preview_warming,
    mcp_read_refusal,
    mcp_request_correlation,
)
from ..log_events import log_event
from . import authorization_sessions, connector_boundary, policy
from . import principal as principal_module
from .authorization_request import (
    INVALID_CREDENTIAL,
    AuthorizationCallerUnknown,
    AuthorizationContextUnavailable,
    AuthorizationContextUnverified,
    AuthorizationRouteUnclassified,
    RecordsRelease,
    WireOrigin,
    credential_rule,
    enforce_credential_rule,
    records_release_scope,
    verify_authorization_context,
    wire_origin_scope,
)
from .credential_carrier import CredentialCarrier

AUTHORIZATION_SESSION_HEADER_NAME: Final = "X-Evermatter-Authorization-Session"
# Clients installed before the rename still send this name; both carry the same credential, and
# stripping, counting and refusing must treat them as one header so neither path leaks a bearer.
LEGACY_AUTHORIZATION_SESSION_HEADER_NAME: Final = "X-Exomem-Authorization-Session"
AUTHORIZATION_SESSION_HEADER: Final = AUTHORIZATION_SESSION_HEADER_NAME.lower().encode()
_AUTHORIZATION_SESSION_HEADERS: Final = frozenset(
    {AUTHORIZATION_SESSION_HEADER, LEGACY_AUTHORIZATION_SESSION_HEADER_NAME.lower().encode()}
)
MCP_CREDENTIAL_PARAMETER: Final = "authorization_session_credential"
_REDACTED_CREDENTIAL_VALUE: Final = "authorization-session-credential-removed"
_MAX_MCP_JSON_BYTES: Final = 64 * 1024 * 1024
_REQUEST_CARRIER: ContextVar[CredentialCarrier | None] = ContextVar(
    "exomem_authorization_credential_carrier", default=None
)

ASGIMessage = dict[str, Any]
Receive = Callable[[], Awaitable[ASGIMessage]]
Send = Callable[[ASGIMessage], Awaitable[None]]
_call_log = logging.getLogger("exomem.calls")


class AtomicMcpBatchRefusal(RuntimeError):
    """A JSON-RPC batch containing a tool call cannot dispatch partially."""

    code = "AUTHORIZATION_BATCH_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__("authorization request is unavailable")


class AuthorizationEnvelopeUnavailable(RuntimeError):
    """The raw authorization envelope could not be safely classified."""

    code = "AUTHORIZATION_REQUEST_UNAVAILABLE"

    def __init__(self) -> None:
        super().__init__("authorization request is unavailable")


class _ObjectPairs(list[tuple[str, object]]):
    """JSON object retaining duplicate keys until credential extraction."""


class _StdioAuthorizationRequest:
    """FastMCP-compatible empty request carrying one protected stdio bearer."""

    __slots__ = ("authorization_carrier", "scope")

    def __init__(self, carrier: CredentialCarrier) -> None:
        self.authorization_carrier = carrier
        self.scope: dict[str, object] = {}

    @property
    def headers(self) -> dict[str, str]:
        return {}

    def __repr__(self) -> str:
        return "_StdioAuthorizationRequest(headers={})"


def is_stdio_request(request: object) -> bool:
    """Whether the bound request is this stdio transport's, not an HTTP one."""
    return isinstance(request, _StdioAuthorizationRequest)


@contextmanager
def authorization_carrier_scope(carrier: CredentialCarrier) -> Iterator[None]:
    token = _REQUEST_CARRIER.set(carrier)
    try:
        yield
    finally:
        _REQUEST_CARRIER.reset(token)


def consume_request_authorization_carrier() -> object:
    carrier = _REQUEST_CARRIER.get()
    if carrier is None:
        return INVALID_CREDENTIAL
    return carrier.consume()


def current_request_authorization_carrier() -> CredentialCarrier | None:
    return _REQUEST_CARRIER.get()


@dataclass(frozen=True, slots=True)
class SanitizedMcpRequest:
    body: bytes
    carrier: CredentialCarrier
    tool_name: str | None
    arguments: dict[str, object]


def _pairs_to_value(value: object) -> object:
    if isinstance(value, _ObjectPairs):
        return {key: _pairs_to_value(item) for key, item in value}
    if isinstance(value, list):
        return [_pairs_to_value(item) for item in value]
    return value


def _redact_canonical_bearer_text(value: str) -> tuple[str, bool]:
    spans = tuple(authorization_sessions.iter_credential_spans(value))
    if not spans:
        return value, False
    output: list[str] = []
    cursor = 0
    for start, end in spans:
        output.extend((value[cursor:start], _REDACTED_CREDENTIAL_VALUE))
        cursor = end
    output.append(value[cursor:])
    return "".join(output), True


def _redact_canonical_bearers(value: object) -> tuple[object, bool]:
    if isinstance(value, str):
        return _redact_canonical_bearer_text(value)
    if isinstance(value, dict):
        output: dict[object, object] = {}
        found = False
        for key, item in value.items():
            clean_key, key_found = _redact_canonical_bearers(key)
            clean_item, item_found = _redact_canonical_bearers(item)
            output[clean_key] = clean_item
            found = found or key_found or item_found
        return output, found
    if isinstance(value, list):
        output = []
        found = False
        for item in value:
            clean_item, item_found = _redact_canonical_bearers(item)
            output.append(clean_item)
            found = found or item_found
        return output, found
    return value, False


def _pair_value(pairs: _ObjectPairs, key: str) -> object:
    matches = [value for candidate, value in pairs if candidate == key]
    return matches[-1] if matches else None


def _pair_values(pairs: _ObjectPairs, key: str) -> list[object]:
    return [value for candidate, value in pairs if candidate == key]


def _sanitize_call(value: _ObjectPairs) -> tuple[object, CredentialCarrier, str | None, dict[str, object]]:
    method_values = _pair_values(value, "method")
    if "tools/call" not in method_values:
        return _pairs_to_value(value), CredentialCarrier.absent(), None, {}

    params_values = _pair_values(value, "params")
    params = params_values[-1] if params_values else None
    if not isinstance(params, _ObjectPairs):
        return _pairs_to_value(value), CredentialCarrier.invalid(), None, {}
    name = _pair_value(params, "name")
    tool_name = name if isinstance(name, str) else None
    arguments_values = _pair_values(params, "arguments")
    arguments = arguments_values[-1] if arguments_values else None
    carrier = CredentialCarrier.absent()
    sanitized_arguments: object = _pairs_to_value(arguments)
    all_argument_objects = [
        argument_object
        for params_object in params_values
        if isinstance(params_object, _ObjectPairs)
        for argument_object in _pair_values(params_object, "arguments")
        if isinstance(argument_object, _ObjectPairs)
    ]
    carrier_values = [
        item
        for argument_object in all_argument_objects
        for key, item in argument_object
        if key == MCP_CREDENTIAL_PARAMETER
    ]
    ambiguous_envelope = (
        len(method_values) != 1
        or len(params_values) != 1
        or len(arguments_values) != 1
    )
    if ambiguous_envelope or len(carrier_values) > 1:
        carrier = CredentialCarrier.invalid()
    elif len(carrier_values) == 1:
        carrier = CredentialCarrier.from_value(carrier_values[0])
    if isinstance(arguments, _ObjectPairs):
        sanitized_arguments = {
            key: _pairs_to_value(item)
            for key, item in arguments
            if key != MCP_CREDENTIAL_PARAMETER
        }
    sanitized_arguments, misplaced_bearer = _redact_canonical_bearers(
        sanitized_arguments
    )
    if misplaced_bearer:
        carrier.discard()
        carrier = CredentialCarrier.invalid()

    sanitized_params = {
        key: (
            sanitized_arguments
            if key == "arguments" and item is arguments
            else _pairs_to_value(item)
        )
        for key, item in params
    }
    sanitized = {
        key: sanitized_params if key == "params" and item is params else _pairs_to_value(item)
        for key, item in value
    }
    public_arguments = (
        dict(sanitized_arguments) if isinstance(sanitized_arguments, dict) else {}
    )
    return sanitized, carrier, tool_name, public_arguments


def sanitize_mcp_http_body(raw: bytes) -> SanitizedMcpRequest:
    """Remove the exact MCP bearer placeholder before FastMCP sees the body."""

    if not isinstance(raw, bytes) or len(raw) > _MAX_MCP_JSON_BYTES:
        raise AuthorizationEnvelopeUnavailable
    try:
        parsed = json.loads(raw, object_pairs_hook=_ObjectPairs)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise AuthorizationEnvelopeUnavailable from None

    if isinstance(parsed, list) and not isinstance(parsed, _ObjectPairs):
        has_tool_call = False
        sanitized_items: list[object] = []
        for item in parsed:
            if isinstance(item, _ObjectPairs):
                sanitized, _carrier, _tool_name, _arguments = _sanitize_call(item)
                sanitized_items.append(sanitized)
                has_tool_call = has_tool_call or "tools/call" in _pair_values(
                    item, "method"
                )
            else:
                sanitized_items.append(_pairs_to_value(item))
        if has_tool_call:
            raise AtomicMcpBatchRefusal
        body = json.dumps(sanitized_items, separators=(",", ":"), ensure_ascii=False).encode()
        return SanitizedMcpRequest(body, CredentialCarrier.absent(), None, {})

    if not isinstance(parsed, _ObjectPairs):
        raise AuthorizationEnvelopeUnavailable
    sanitized, carrier, tool_name, arguments = _sanitize_call(parsed)
    body = json.dumps(sanitized, separators=(",", ":"), ensure_ascii=False).encode()
    return SanitizedMcpRequest(body, carrier, tool_name, arguments)


def sanitize_mcp_stdio_line(line: str) -> SessionMessage:
    """Parse one stdio request only after removing its bearer placeholder."""

    if not isinstance(line, str):
        raise AuthorizationEnvelopeUnavailable
    try:
        raw = line.encode("utf-8")
    except UnicodeEncodeError:
        raise AuthorizationEnvelopeUnavailable from None
    sanitized = sanitize_mcp_http_body(raw)
    try:
        message = jsonrpc_message_adapter.validate_json(sanitized.body)
    except (ValueError, TypeError):
        sanitized.carrier.discard()
        raise AuthorizationEnvelopeUnavailable from None
    return SessionMessage(
        message=message,
        metadata=ServerMessageMetadata(
            request_context=_StdioAuthorizationRequest(sanitized.carrier)
        ),
    )


def _is_http_command_path(path: str) -> bool:
    parts = tuple(part for part in path.rstrip("/").split("/") if part)
    return (
        (len(parts) == 2 and parts[0] == "api")
        or (
            len(parts) == 5
            and parts[:4] == ("private", "exomem", "v1", "command")
        )
        or (
            len(parts) == 5
            and parts[:4] == ("private", "evermatter", "v1", "command")
        )
        or (
            len(parts) == 7
            and parts[:4] == ("private", "exomem", "v1", "agent")
            and parts[5] == "command"
        )
        or (
            len(parts) == 7
            and parts[:4] == ("private", "evermatter", "v1", "agent")
            and parts[5] == "command"
        )
    )


def _redact_forbidden_query_carrier(raw: object) -> bytes:
    if raw is None:
        return b""
    if not isinstance(raw, bytes) or not raw:
        return b""
    changed = False
    carrier_present = False
    output: list[str] = []
    try:
        text = raw.decode("ascii")
        for field in text.split("&"):
            name, separator, value = field.partition("=")
            decoded_name = unquote_plus(name)
            decoded_value = unquote_plus(value)
            cleaned_value, bearer_found = _redact_canonical_bearer_text(
                decoded_value
            )
            if decoded_name == MCP_CREDENTIAL_PARAMETER:
                cleaned_value = _REDACTED_CREDENTIAL_VALUE
                separator = "="
                carrier_present = True
            if bearer_found or decoded_name == MCP_CREDENTIAL_PARAMETER:
                value = quote_plus(cleaned_value)
                changed = True
            output.append(name + separator + value)
    except (UnicodeDecodeError, ValueError):
        scrubbed = _scrub_canonical_bearers_from_bytes(raw)
        if scrubbed == raw:
            return raw
        return (
            scrubbed
            + b"&"
            + MCP_CREDENTIAL_PARAMETER.encode()
            + b"="
            + _REDACTED_CREDENTIAL_VALUE.encode()
        )
    if changed and not carrier_present:
        output.append(
            MCP_CREDENTIAL_PARAMETER + "=" + quote_plus(_REDACTED_CREDENTIAL_VALUE)
        )
    return "&".join(output).encode("ascii") if changed else raw


def _scrub_canonical_bearers_from_bytes(raw: bytes) -> bytes:
    text = raw.decode("latin-1")
    cleaned, found = _redact_canonical_bearer_text(text)
    return cleaned.encode("latin-1") if found else raw


def _redact_forbidden_http_body_carrier(raw: bytes) -> bytes:
    try:
        parsed = json.loads(raw, object_pairs_hook=_ObjectPairs)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return _scrub_canonical_bearers_from_bytes(raw)
    if not isinstance(parsed, _ObjectPairs):
        return raw
    carrier_present = any(key == MCP_CREDENTIAL_PARAMETER for key, _value in parsed)
    sanitized, bearer_found = _redact_canonical_bearers(_pairs_to_value(parsed))
    if not carrier_present and not bearer_found:
        return raw
    assert isinstance(sanitized, dict)
    sanitized[MCP_CREDENTIAL_PARAMETER] = _REDACTED_CREDENTIAL_VALUE
    return json.dumps(sanitized, separators=(",", ":"), ensure_ascii=False).encode()


def _redacting_http_receive(original_receive: Receive) -> Receive:
    replay: Receive | None = None

    async def receive() -> ASGIMessage:
        nonlocal replay
        if replay is None:
            raw = await _read_asgi_body(original_receive)
            replay = _replay_body(
                _redact_forbidden_http_body_carrier(raw),
                original_receive,
            )
        return await replay()

    return receive


@contextmanager
def _private_stdin() -> Iterator[BinaryIO]:
    """The client's pipe on a descriptor of its own, while descriptor 0 reads the null device.

    The reader waits in a blocking read. On Windows, every other use of that pipe then waits for the next
    message too, such as the start of a child process that inherits it. A child could also read a message
    that belongs to the server. The SDK's own stdio transport does the same, but only for a stream it opens.
    """
    try:
        owned = sys.stdin.buffer.fileno() == 0
    except (AttributeError, OSError, ValueError):
        owned = False
    if not owned:
        yield sys.stdin.buffer
        return
    private = os.dup(0)
    os.set_inheritable(private, False)  # on Windows a copy of descriptor 0 is inheritable by default
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    with suppress(OSError):
        rebind_std_handle_to_fd(0)
    try:
        yield os.fdopen(private, "rb", closefd=False)
    finally:
        # The transport ends only after its reader has returned, so nothing reads the copy any more.
        os.dup2(private, 0)
        os.close(private)
        with suppress(OSError):
            rebind_std_handle_to_fd(0)


@asynccontextmanager
async def sanitized_stdio_server(
    stdin: anyio.AsyncFile[str] | None = None,
    stdout: anyio.AsyncFile[str] | None = None,
) -> AsyncIterator[tuple[Any, Any]]:
    """MCP stdio transport with bearer removal before SDK request logging."""

    if stdin is None:
        with _private_stdin() as pipe:
            wire = anyio.wrap_file(TextIOWrapper(pipe, encoding="utf-8", errors="surrogateescape"))
            async with sanitized_stdio_server(wire, stdout) as streams:
                yield streams
        return
    if stdout is None:
        stdout = anyio.wrap_file(TextIOWrapper(sys.stdout.buffer, encoding="utf-8"))

    read_send, read_receive = anyio.create_memory_object_stream(0)
    write_send, write_receive = anyio.create_memory_object_stream(0)

    async def stdin_reader() -> None:
        try:
            async with read_send:
                async for line in stdin:
                    try:
                        message: SessionMessage | Exception = sanitize_mcp_stdio_line(
                            line
                        )
                    except Exception as error:  # noqa: BLE001 - transport value
                        message = error
                    await read_send.send(message)
        except anyio.ClosedResourceError:  # pragma: no cover - transport shutdown
            await anyio.lowlevel.checkpoint()

    async def stdout_writer() -> None:
        try:
            async with write_receive:
                async for session_message in write_receive:
                    rendered = session_message.message.model_dump_json(
                        by_alias=True, exclude_none=True
                    )
                    await stdout.write(rendered + "\n")
                    await stdout.flush()
        except anyio.ClosedResourceError:  # pragma: no cover - transport shutdown
            await anyio.lowlevel.checkpoint()

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(stdin_reader)
        task_group.start_soon(stdout_writer)
        yield read_receive, write_send


def strip_sensitive_authorization_header(
    headers: list[tuple[bytes, bytes]],
) -> tuple[list[tuple[bytes, bytes]], CredentialCarrier]:
    """Remove the sensitive session header while preserving service auth."""

    values: list[bytes] = []
    sanitized: list[tuple[bytes, bytes]] = []
    for name, value in headers:
        if name.lower() in _AUTHORIZATION_SESSION_HEADERS:
            values.append(value)
        else:
            sanitized.append((name, value))
    if not values:
        carrier = CredentialCarrier.absent()
    elif len(values) != 1:
        carrier = CredentialCarrier.invalid()
    else:
        try:
            decoded: object = values[0].decode("ascii")
        except UnicodeDecodeError:
            decoded = INVALID_CREDENTIAL
        carrier = (
            CredentialCarrier.invalid()
            if decoded is INVALID_CREDENTIAL
            else CredentialCarrier.from_value(decoded)
        )
    return sanitized, carrier


async def _read_asgi_body(receive: Receive) -> bytes:
    body = bytearray()
    more = True
    while more:
        message = await receive()
        if message.get("type") != "http.request":
            raise AuthorizationEnvelopeUnavailable
        chunk = bytes(message.get("body") or b"")
        if len(body) + len(chunk) > _MAX_MCP_JSON_BYTES:
            raise AuthorizationEnvelopeUnavailable
        body.extend(chunk)
        more = bool(message.get("more_body"))
    return bytes(body)


def _replay_body(body: bytes, original_receive: Receive) -> Receive:
    sent = False

    async def receive() -> ASGIMessage:
        nonlocal sent
        if sent:
            return await original_receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


async def _send_refusal(send: Send, *, code: str) -> None:
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32000, "message": "authorization request is unavailable"},
        },
        separators=(",", ":"),
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 400,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                *wire_headers.write_pairs([(b"x-exomem-error-code", code.encode())]),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class AuthorizationCarrierMiddleware:
    """Strip protected carriers before access logs and framework validation."""

    def __init__(self, app: Any, *, mcp_path: str | None = "/mcp") -> None:
        self.app = app
        self.mcp_path = None if mcp_path is None else (mcp_path.rstrip("/") or "/")

    async def __call__(self, scope: ASGIMessage, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers, header_carrier = strip_sensitive_authorization_header(
            list(scope.get("headers") or [])
        )
        sanitized_scope = {**scope, "headers": headers}
        carrier = header_carrier
        request_receive = receive
        request_path = str(scope.get("path") or "").rstrip("/") or "/"
        if scope.get("method") == "POST" and _is_http_command_path(request_path):
            sanitized_scope = {
                **sanitized_scope,
                "query_string": _redact_forbidden_query_carrier(
                    scope.get("query_string")
                ),
            }
            request_receive = _redacting_http_receive(receive)
        if (
            self.mcp_path is not None
            and scope.get("method") == "POST"
            and request_path == self.mcp_path
        ):
            try:
                raw = await _read_asgi_body(receive)
                sanitized = sanitize_mcp_http_body(raw)
            except AtomicMcpBatchRefusal as error:
                await _send_refusal(send, code=error.code)
                return
            except AuthorizationEnvelopeUnavailable as error:
                await _send_refusal(send, code=error.code)
                return
            if not header_carrier.is_absent:
                header_carrier.discard()
                sanitized.carrier.discard()
                await _send_refusal(
                    send, code="AUTHORIZATION_SESSION_UNAVAILABLE"
                )
                return
            carrier = sanitized.carrier
            request_receive = _replay_body(sanitized.body, receive)
            headers = [
                (name, value)
                for name, value in headers
                if name.lower() != b"content-length"
            ]
            headers.append((b"content-length", str(len(sanitized.body)).encode()))
            sanitized_scope = {**sanitized_scope, "headers": headers}

        with authorization_carrier_scope(carrier):
            await self.app(sanitized_scope, request_receive, send)


def take_presented_carrier(context: Any, arguments: dict[str, object]) -> CredentialCarrier:
    """The bearer a tool call presents, popped off `arguments` (stdio) or read from the request (HTTP)."""
    if MCP_CREDENTIAL_PARAMETER in arguments:
        return CredentialCarrier.from_value(arguments.pop(MCP_CREDENTIAL_PARAMETER))
    request_context = context.fastmcp_context.request_context
    if request_context is not None:
        candidate = getattr(request_context.request, "authorization_carrier", None)
        if isinstance(candidate, CredentialCarrier):
            return candidate
    return current_request_authorization_carrier() or CredentialCarrier.absent()


async def refuse_unverified_credential(vault_root: Path, context: Any) -> None:
    """Raise the common credential refusal when a call presents a credential that does not verify.

    A call refused before authorization (an unlisted tool, or arguments that no operation owns)
    still answers an invalid credential with the credential refusal, never with a validation
    detail. A call that presents none passes: no route was classified, so none requires one.
    """
    carrier = take_presented_carrier(context, dict(context.message.arguments or {}))
    if carrier.is_absent:
        return
    started = time.perf_counter()
    with mcp_request_correlation() as request_id:
        try:
            await anyio.to_thread.run_sync(partial(
                verify_authorization_context, vault_root,
                principal=principal_module.resolve_mcp_principal(),
                credential=carrier.consume(), now=int(time.time()),
            ))
        except AuthorizationContextUnavailable as error:
            _observe_authorization(request_id, "entry", (time.perf_counter() - started) * 1000, None)
            raise ToolError(str(error)) from None


def _observe_authorization(request_id: str, phase: str, entry_ms: float, post_ms: float | None) -> None:
    try:
        log_event(_call_log, logging.INFO, "authorization_observation", fields={
            "request_id": request_id,
            "phase": phase,
            "entry_ms": round(entry_ms, 2),
            "post_ms": round(post_ms, 2) if post_ms is not None else None,
        })
    except Exception:  # noqa: BLE001 - observation must not change the call outcome
        pass


_EXACT_OBSERVATIONS: Queue[Callable[[], None]] = Queue(maxsize=64)
_EXACT_OBSERVATION_WORKER_LOCK = threading.Lock()
_exact_observation_worker: threading.Thread | None = None


def start_exact_observation_worker() -> None:
    global _exact_observation_worker

    def run() -> None:
        while True:
            observation = _EXACT_OBSERVATIONS.get()
            try:
                observation()
            except Exception:  # noqa: BLE001 - a diagnostic failure must not stop the worker
                pass
            finally:
                _EXACT_OBSERVATIONS.task_done()

    with _EXACT_OBSERVATION_WORKER_LOCK:
        if _exact_observation_worker is None or not _exact_observation_worker.is_alive():
            worker = threading.Thread(target=run, name="exomem-authorization-observation", daemon=True)
            try:
                worker.start()
            except RuntimeError:
                return
            _exact_observation_worker = worker


def submit_exact_observation(observation: Callable[[], None]) -> bool:
    """Queue diagnostics without keeping the transport or a request worker busy; whether there was room."""
    try:
        _EXACT_OBSERVATIONS.put_nowait(observation)
    except Full:
        # A stalled sink may lose samples, but must never hold a receipt or the event loop.
        return False
    return True


def connector_release_view(
    root: Path, principal: principal_module.RequestPrincipal, *, require_details: bool = False,
) -> tuple[tuple, bool]:
    """Read the connector revision and access decision from one live host snapshot.

    The transport's entry and final checks and a Records release proof all compare these views.
    """
    request_budget.checkpoint()
    with (
        state_paths.outside_resolution_scope(), state_paths.resolution_scope(),
        policy.outside_request_policy_snapshot(), policy.request_policy_snapshot(),
    ):
        view = connector_boundary.release_view(root, principal)
        if require_details and not write_intake.stored_receipt_details_admitted(root, principal):
            raise AuthorizationContextUnavailable
    request_budget.checkpoint()
    return view


async def prepare_exact_receipt(
    command: str,
    verify: Callable[[], Awaitable[tuple[principal_module.RequestPrincipal, dict[str, Any]]]],
    boundary: Callable[[principal_module.RequestPrincipal, bool], tuple[tuple, bool]],
    invoke: Callable[[principal_module.RequestPrincipal, dict[str, Any]], Awaitable[Any]],
    *,
    started: float,
    render: Callable[[Any], Awaitable[Any]] | None = None,
    reference_renderer: Callable[[Any], Any] | None = None,
) -> Any:
    """Run the release sequence of a signed exact receipt lookup for both transports.

    `verify()` returns the bound principal and its arguments, `boundary(bound, require_details)` reads the
    host view, `invoke(bound, arguments)` runs the lookup and `render(candidate)` builds the reply.
    Return None to refuse the receipt as missing: only a login that the store refused, or the receipt's own
    ownership refusal, says so. Raise `write_intake_access.StatusUnavailable` when the login or the store
    could not be checked in time. Any other error, a store or custody that could not be read included,
    leaves the lookup unverified, so the caller repeats it and never answers it as missing.
    """
    try:
        return await _release_exact_receipt(
            command, verify, boundary, invoke, started=started, render=render, reference_renderer=reference_renderer,
        )
    except (AuthorizationContextUnverified, write_intake._StatusUnavailable):
        raise
    except (AuthorizationContextUnavailable, write_intake._ReceiptUnavailable):
        return None


async def _release_exact_receipt(
    command: str,
    verify: Callable[[], Awaitable[tuple[principal_module.RequestPrincipal, dict[str, Any]]]],
    boundary: Callable[[principal_module.RequestPrincipal, bool], tuple[tuple, bool]],
    invoke: Callable[[principal_module.RequestPrincipal, dict[str, Any]], Awaitable[Any]],
    *,
    started: float,
    render: Callable[[Any], Awaitable[Any]] | None,
    reference_renderer: Callable[[Any], Any] | None,
) -> Any:
    from ..command_surface import run_exact_receipt_work

    bound, arguments = await verify()
    if not write_intake.authoritative_reference_request(command, arguments, bound):
        return None
    revision, _ = await run_exact_receipt_work(boundary, bound, False)
    login = await run_exact_receipt_work(write_intake_access.release_state, bound)
    if login is auth_sessions.OriginLogin.UNREADABLE:
        raise write_intake_access.StatusUnavailable
    if login is not auth_sessions.OriginLogin.VALID:
        return None
    if (await run_exact_receipt_work(boundary, bound, False))[0] != revision:
        return None
    with write_intake.receipt_delivery(
        verified_reference_started=started, reference_renderer=reference_renderer,
    ) as delivery:
        try:
            candidate = await invoke(bound, arguments)
        except write_intake._ReceiptUnavailable:
            candidate = None
    if delivery.unchecked:
        raise write_intake_access.StatusUnavailable
    response = None
    if delivery.reference_found:
        response = candidate if render is None else await render(candidate)
    if (await run_exact_receipt_work(boundary, bound, delivery.stored_details))[0] != revision:
        return None
    login = await run_exact_receipt_work(write_intake_access.release_state, bound)
    if login is auth_sessions.OriginLogin.UNREADABLE:
        # Own, foreign and missing references all reach this check: a retry answer reveals no row.
        raise write_intake_access.StatusUnavailable
    if login is not auth_sessions.OriginLogin.VALID:
        return None
    return response


def authority_changed(*, write: bool):
    """The refusal for a result withheld because its request's access could not be confirmed after it ran.

    The access may have changed, or the check could not run (an unreadable authorization context, a
    broken connector boundary), so the text names no one cause. A read changed nothing. A write already
    ran, so it cannot tell whether it saved. A resend meets the entry checks, which name a lasting cause.
    """
    from ..cli_ops import OpError

    return OpError(
        "AUTHORIZATION_CHANGED_BEFORE_RESULT",
        "the service could not confirm this request's access after it ran, so its result was not returned",
        "Check memory for the change before you send the request again." if write else "Send the request again.",
        details={"committed": None} if write else None,
    )


def release_receipt(
    delivery: write_intake.ReceiptDelivery,
    principal: principal_module.RequestPrincipal,
    result: Any,
    *,
    check_boundary: Callable[[], None],
    rewrite: Callable[[Callable[[Any], Any]], Any],
    check: Callable[[], None] | None = None,
) -> Any:
    """Run the final receipt release checks for both transports, then add any `unsettled_writes` block.

    Read the block, check the login and the host boundary, then check the login again before adding it.
    A failed check raises. A block that the login check cannot release is added as unknown, and a save
    notice that names failed saves goes without its names. `rewrite` applies a payload change to the reply
    in the transport's own form.
    """
    unsettled = delivery.pending_unsettled()
    fallback = delivery.notice_without_names
    may_name = delivery.check_release(principal, has_unsettled=unsettled is not None or fallback is not None)
    check_boundary()
    if may_name:
        may_name = delivery.check_release(principal, has_unsettled=unsettled is not None or fallback is not None)
    if check is not None:
        check()
    steps: list[Callable[[Any], Any]] = []
    if unsettled is not None:
        steps.append(partial(write_intake.render_unsettled_writes, unsettled if may_name else None))
    if fallback is not None and not may_name:
        # The names stay out of a reply whose login the issuer could not confirm. Say so in the log: the person
        # sees only the count, and nothing else would show why a named failure went unnamed.
        write_intake_notice.names_withheld(delivery, "final_login_check_not_confirmed")
        steps.append(lambda payload: write_intake_notice.without_names(payload, fallback))
    if not steps:
        return result

    def apply(payload: Any) -> Any:
        for step in steps:
            payload = step(payload)
        return payload

    return rewrite(apply)


_RECALL_CHECK_THREADS = RunVar[anyio.CapacityLimiter]("evermatter_recall_check_threads")


def _recall_check_threads() -> anyio.CapacityLimiter:
    """The threads of the check that follows a recall. A late reply passes that check while stuck recalls may hold
    every shared worker thread (`late_recall`), so it must not wait for one of those."""
    limiter = _RECALL_CHECK_THREADS.get(None)
    if limiter is None:
        limiter = anyio.CapacityLimiter(4)
        _RECALL_CHECK_THREADS.set(limiter)
    return limiter


class AuthorizationSessionMiddleware(Middleware):
    """Verify MCP capability context before tracing and FunctionTool validation."""

    def __init__(self, vault_root: Path, *, surface_descriptor=None, managed_receipts: bool = False,
                 source_mode: write_intake.SourceIntakeMode = "off") -> None:
        self.vault_root = Path(vault_root)
        self.surface_descriptor = surface_descriptor
        start_exact_observation_worker()
        self.managed_receipts = managed_receipts
        self.source_mode = source_mode

    async def on_call_tool(
        self,
        context: MiddlewareContext[mcp.types.CallToolRequestParams],
        call_next,
    ):
        entry_started = time.perf_counter()
        entry_ms = None
        post_started = None
        entered = monotonic()
        check = None
        retained_identity = None
        exact_receipt = False
        # These phases name fixed middleware stages, not authorization policy states.
        phase = "entry"
        with mcp_request_correlation() as request_id, ExitStack() as scopes:
            try:
                arguments = dict(context.message.arguments or {})
                carrier = take_presented_carrier(context, arguments)
                try:
                    principal = principal_module.resolve_mcp_principal()
                    exact_receipt = carrier.is_absent and write_intake.authoritative_reference_request(
                        context.message.name, arguments, principal,
                    )
                    if exact_receipt:
                        outcome, released = await self._exact_receipt(
                            context, call_next, principal, arguments, carrier, entry_started, entered,
                        )
                        phase = "complete" if released else "refused"
                        entry_ms = (time.perf_counter() - entry_started) * 1000
                        return outcome
                    admission = await anyio.to_thread.run_sync(
                        partial(
                            verify_authorization_context,
                            self.vault_root,
                            principal=principal,
                            credential=carrier.consume(),
                            now=int(time.time()),
                        )
                    )
                    rule = credential_rule(context.message.name, arguments)
                    bound = enforce_credential_rule(admission, rule)
                    if not await auth_sessions.origin_session_active(bound):
                        raise AuthorizationContextUnavailable
                    if context.message.name == "manage_memory_file":
                        from ..reclassify_source import is_preview_call, managed_preview_stop

                        if is_preview_call(context.message.name, arguments):
                            check = request_budget.ReadCheckpoint(request_budget.RequestBudget(
                                seconds=request_budget.budget_seconds(), entry=entered,
                            ), bound_disclosure=True)
                            with request_budget.checking(check):
                                stop = await anyio.to_thread.run_sync(managed_preview_stop, self.vault_root, bound)
                            if stop is None:
                                check = None
                    scopes.enter_context(request_budget.checking(check))
                    if check is not None and arguments.get("preview_run_id") is not None:
                        from ..reclassification_preview import (
                            retained_report_admission,
                            retained_report_identity,
                            retained_report_still_current,
                        )

                        retained_identity = await anyio.to_thread.run_sync(
                            retained_report_identity, self.vault_root, bound,
                        )
                        if retained_identity is None:
                            raise AuthorizationContextUnavailable
                        scopes.enter_context(retained_report_admission(retained_identity))

                    def boundary_view(*, require_details: bool = False) -> tuple[tuple, bool]:
                        return connector_release_view(self.vault_root, bound, require_details=require_details)

                    boundary_before = await anyio.to_thread.run_sync(boundary_view)
                    boundary_revision, unrestricted = boundary_before
                except AuthorizationContextUnavailable as error:
                    raise ToolError(str(error)) from None
                except AuthorizationRouteUnclassified as error:
                    raise ToolError(str(error)) from None
                except connector_boundary.BoundaryUnavailable:
                    raise ToolError("connector content boundary is unavailable") from None

                sanitized_message = context.message.model_copy(
                    update={"arguments": arguments}
                )
                entry_ms = (time.perf_counter() - entry_started) * 1000
                phase = "downstream"
                receipt_read = write_intake.authoritative_receipt_read_request(context.message.name, arguments, bound)
                delivery = scopes.enter_context(write_intake.receipt_delivery(
                    defer_diagnostics=receipt_read, managed_receipts=self.managed_receipts, source_mode=self.source_mode,
                ))
                records_release = None
                name = context.message.name
                if (name == "query_records" and arguments.get("collection") is not None
                        or name == "record_memory" and arguments.get("action") == "query"):
                    records_release = RecordsRelease(boundary_view, boundary_before)
                    scopes.enter_context(records_release_scope(records_release))
                origin = WireOrigin(asyncio.get_running_loop(), lambda: auth_sessions.origin_session_active(bound))
                with principal_module.request_scope(bound), wire_origin_scope(origin):
                    result = await call_next(context.copy(message=sanitized_message))
                post_started = time.perf_counter()
                phase = "post"
                try:
                    # A committed Records release proved origin and boundary at its disclosure;
                    # every other result, receipt delivery included, is checked here.
                    if records_release is None or not records_release.committed or delivery.needs_release:
                        if not delivery.uses_bounded_issuer and not await auth_sessions.origin_session_active(bound):
                            raise AuthorizationContextUnavailable
                        if delivery.needs_release:
                            def check_boundary() -> None:
                                if boundary_view(require_details=delivery.stored_details)[0] != boundary_revision:
                                    raise AuthorizationContextUnavailable

                            def finish_receipt():
                                surface = (capabilities.active_surface(self.surface_descriptor)
                                           if self.surface_descriptor is not None else nullcontext())
                                with surface, principal_module.request_scope(bound):
                                    return release_receipt(
                                        delivery, bound, result, check_boundary=check_boundary,
                                        rewrite=lambda change: _rewrite_payload(result, change),
                                    )

                            result = await anyio.to_thread.run_sync(finish_receipt)
                        else:
                            final_revision, final_unrestricted = await anyio.to_thread.run_sync(
                                boundary_view, limiter=_recall_check_threads() if name == "activate_context" else None,
                            )
                            if final_revision != boundary_revision and (not unrestricted or not final_unrestricted):
                                raise AuthorizationContextUnavailable
                    if check is not None and await anyio.to_thread.run_sync(
                        managed_preview_stop, self.vault_root, bound,
                    ) is None:
                        raise AuthorizationContextUnavailable
                    if retained_identity is not None and not await anyio.to_thread.run_sync(
                        retained_report_still_current, self.vault_root, bound, retained_identity,
                    ):
                        raise AuthorizationContextUnavailable
                    request_budget.checkpoint()
                except write_intake._ReceiptCountsUnavailable:
                    phase = "complete"
                    withheld = _rewrite_payload(
                        result, lambda payload: write_intake.withhold_receipt_counts(payload, delivery),
                    )
                    if withheld is result:
                        # Without a structured reply to rewrite, withhold the whole status.
                        tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
                        withheld = tool.convert_result(write_intake.withhold_receipt_counts(None))
                    return withheld
                except write_intake._StatusUnavailable as error:
                    phase = "refused"
                    tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
                    surface = (capabilities.active_surface(self.surface_descriptor)
                               if self.surface_descriptor is not None else nullcontext())
                    with surface:
                        return tool.convert_result(agent_refusal_result(
                            error_dict(error), error, context.message.name, arguments, arguments,
                            write=not delivery.lists_receipts,
                        ))
                except (AuthorizationContextUnavailable, connector_boundary.BoundaryUnavailable, write_intake._ReceiptUnavailable):
                    # The result stays withheld, so the reply names no receipt reference: the release
                    # check that failed is what guards it.
                    tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
                    writes = not (delivery.lists_receipts
                                  or tool.annotations is not None and tool.annotations.read_only_hint)
                    surface = (capabilities.active_surface(self.surface_descriptor)
                               if self.surface_descriptor is not None else nullcontext())
                    with surface:
                        return tool.convert_result(agent_refusal_result(
                            authority_changed(write=writes).as_public_dict(), None, context.message.name, arguments,
                            arguments, write=writes,
                        ))
                phase = "complete"
                return result
            except request_budget.ReadBudgetExhausted:
                if check is None:
                    raise
                return await mcp_preview_warming(context, arguments, self.surface_descriptor)
            finally:
                # CallTrace starts inside this middleware; exclude its entire downstream call.
                finished = time.perf_counter()
                if entry_ms is None:
                    entry_ms = (finished - entry_started) * 1000
                post_ms = (finished - post_started) * 1000 if post_started is not None else None
                if exact_receipt or write_intake.receipt_diagnostics_deferred():
                    submit_exact_observation(partial(_observe_authorization, request_id, phase, entry_ms, post_ms))
                else:
                    _observe_authorization(request_id, phase, entry_ms, post_ms)

    async def _exact_receipt(self, context, call_next, principal, arguments, carrier, started, entered):
        from ..command_surface import run_exact_receipt_work
        from ..server import exact_receipt_trace

        tool = await context.fastmcp_context.fastmcp.get_tool(context.message.name)
        sanitized_message = context.message.model_copy(update={"arguments": arguments})
        rule = credential_rule(context.message.name, arguments)
        credential = carrier.consume()

        def verify():
            admission = verify_authorization_context(self.vault_root, principal=principal, credential=credential,
                                                     now=int(time.time()))
            return enforce_credential_rule(admission, rule), arguments

        def boundary(bound, require_details):
            return connector_release_view(self.vault_root, bound, require_details=require_details)

        async def invoke(bound, _arguments):
            with principal_module.request_scope(bound):
                return await call_next(context.copy(message=sanitized_message))

        async def prepare_reference():
            return await prepare_exact_receipt(
                context.message.name, partial(run_exact_receipt_work, verify), boundary, invoke,
                started=started, reference_renderer=tool.convert_result,
            )

        # Render both refusals before the cutoff, so neither waits on rendering after it.
        refusals = {
            error.code: (error, await mcp_read_refusal(context, arguments, error, self.surface_descriptor))
            for error in (write_intake._receipt_unavailable(), write_intake.status_unavailable())
        }
        with exact_receipt_trace(arguments, started=started, vault_root=self.vault_root) as trace:
            try:
                result = await write_intake_access.bounded_reference_response(principal, prepare_reference, entered=entered)
            except write_intake_access.StatusUnavailable:
                result, refusal = None, refusals["QUEUED_WRITE_STATUS_UNAVAILABLE"]
            else:
                refusal = None if result is not None else refusals["QUEUED_WRITE_NOT_FOUND"]
            trace.finish(refusal=None if refusal is None else refusal[0])
        return (refusal[1], False) if refusal is not None else (result, True)

    async def _read_content(self, context, call_next, error_type):
        who = principal_module.resolve_mcp_principal()
        if not who.resolved:
            # As for a tool call: a resource or a prompt can hold stored content, whatever its own handler checks.
            unknown = AuthorizationCallerUnknown()
            raise error_type(f"{unknown.code}: {unknown}")
        try:
            from .. import artifact_recovery

            uri = str(getattr(context.message, "uri", ""))
            if (grant := artifact_recovery.grant_of(uri)) is not None:
                who = artifact_recovery.native_principal(self.vault_root, uri, who)
                # FastMCP traces the dispatch URI after middleware; retain the capability only in request-local custody.
                message = context.message.model_copy(update={"uri": artifact_recovery.RESOURCE_PREFIX + "authorized"})
                context = context.copy(message=message)
            if not await auth_sessions.origin_session_active(who):
                raise AuthorizationContextUnavailable
            revision = connector_boundary.cache_identity(self.vault_root, who)
            unrestricted = connector_boundary.unrestricted(self.vault_root, who)
            with principal_module.request_scope(who), artifact_recovery.native_grant_scope(grant) as native:
                result = await call_next(context)
            changed = connector_boundary.cache_identity(self.vault_root, who) != revision
            limited = not unrestricted or not connector_boundary.unrestricted(self.vault_root, who)
            if grant is not None:
                # The native leaf owns the last await and its synchronous version/release fence.
                if not native.completed:
                    raise AuthorizationContextUnavailable
            elif not await auth_sessions.origin_session_active(who):
                raise AuthorizationContextUnavailable
            if changed and limited:
                raise AuthorizationContextUnavailable
            return result
        except (AuthorizationContextUnavailable, connector_boundary.BoundaryUnavailable, artifact_recovery.RecoveryUnavailable):
            from ..agent_refusal import reply

            changed = authority_changed(write=False)
            text = reply(
                changed.as_public_dict(), changed, command="read_resource", called={}, parameters=(),
                write=False, full=False, envelope={},
            )["error"]["message"]
            raise error_type(f"{changed.code}: {text}") from None

    async def on_read_resource(self, context, call_next):
        return await self._read_content(context, call_next, ResourceError)

    async def on_get_prompt(self, context, call_next):
        return await self._read_content(context, call_next, PromptError)


def _rewrite_payload(result: ToolResult, rewrite: Callable[[Any], Any]) -> ToolResult:
    """Update both forms of a reply, or return it unchanged when its two forms differ."""
    structured = result.structured_content
    if structured is None or result.is_error or len(result.content) != 1:
        return result
    block = result.content[0]
    if not isinstance(block, mcp.types.TextContent):
        return result
    wrapped = bool((result.meta or {}).get("fastmcp", {}).get("wrap_result"))
    payload = structured.get("result") if wrapped else structured
    try:
        if json.loads(block.text) != payload:
            # Preserve any text projection that intentionally differs from structured content.
            return result
    except ValueError:
        return result
    updated = rewrite(payload)
    if updated is payload:
        return result
    return ToolResult(
        content=[block.model_copy(update={"text": json.dumps(updated, ensure_ascii=False, separators=(",", ":"))})],
        structured_content={**structured, "result": updated} if wrapped else updated,
        meta=result.meta,
    )
