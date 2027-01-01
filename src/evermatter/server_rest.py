"""Personal REST facade generated from the command registry."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import secrets
import time
import typing
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from functools import partial
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from pydantic import TypeAdapter
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from . import (
    call_outcomes,
    capabilities,
    cf_access,
    cli_ops,
    edit_operations,
    hook_cadence_carrier,
    local_ingress,
    query_log,
    request_budget,
    runtime_resources,
    semantic_authoring,
    upload_tokens,
    wire_headers,
)
from . import commands as commands_module
from .access_log import ACCESS_REQUEST_ID_SCOPE_KEY
from .command_surface import (
    canonical_request_id,
    compact_input_schema,
    mcp_request_correlation,
    with_access_warning,
)
from .governance import authorization_request, authorization_transport, projection_timing
from .governance import principal as principal_module
from .governance.egress import ReceiptUnavailableError
from .server_transfer import TransferConfig
from .speech_tracks import MAX_TRACKS

_log = logging.getLogger(__name__)

#: The recall, the only REST call that the call ledger records: what the hook fetches comes this way alone.
_RECALL = "activate_context"


class _RecallRow:
    """One REST recall as the call ledger records it: the row that an MCP call gets, and which of the hook's
    fetches it was. It is written once the reply no longer waits for it, so no caller waits longer for a row."""

    def __init__(self, request: Request, rendering: str, params: Iterable[str]) -> None:
        from . import read_door

        self.token = secrets.token_hex(16)
        #: Set in the read door alone.
        self.attempt = read_door.ATTEMPT.get()
        self.unrecorded = _unrecorded()
        self.rendering = rendering
        self.params = frozenset(params)
        self.headers = request.headers
        self.hook_fetch: dict | None = None
        self.passed = read_door.PASSED.get()
        self.arguments: dict[str, Any] = {}
        self.principal_kind: str | None = None
        self.error_code: str | None = None
        #: What the count of calls holds of this one.
        self.counted: dict[str, str] | None = None

    def called_by(self, principal: principal_module.RequestPrincipal) -> None:
        """Note the kind of caller. Only the owner's hook decides about the mark, so no other caller's header is kept."""
        from .governance.raw_protection import is_owner

        self.principal_kind = principal.principal_kind
        self.hook_fetch = hook_cadence_carrier.fetch_note(self.headers) if is_owner(principal) else None

    def sent(self, body: dict[str, Any]) -> None:
        """Keep the arguments that the command has. A refused one carries text that no field of a row may hold."""
        self.arguments = {name: value for name, value in body.items() if name in self.params}

    @contextmanager
    def collecting(self) -> Iterator[None]:
        """Give the call a token, so that its spans and facts are kept for the row."""
        from . import call_spans

        reset = call_spans.MCP_CALL_TOKEN.set(self.token)
        try:
            with call_spans.in_flight(self.token):
                yield
        finally:
            call_spans.MCP_CALL_TOKEN.reset(reset)

    def submit(self, **end: Any) -> None:
        from . import call_ledger

        if not self.unrecorded:
            call_ledger.write_later(partial(self.write, **end))
            return
        row, facts = self.fields(**end)
        if self.attempt is not None and self.attempt.served:
            # The ledger is one hash chain, so only the worker appends to it, once this reply has left.
            self.attempt.leave(
                "call", counted=self.counted, request_id=end["request_id"], row=row, facts=facts,
                watch=_watched(_RECALL, **end))

    def write(self, **end: Any) -> None:
        from . import call_ledger

        row, facts = self.fields(**end)
        call_ledger.record_call(**row, facts=facts)

    def fields(self, *, outcome: str, duration_ms: float, request_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """What the ledger takes for this call, and the facts that the call noted. It asks for them once."""
        from . import call_ledger, call_spans, read_door

        spans, facts = call_spans.pop_call_spans(self.token), call_ledger.pop_call_facts(self.token)
        if self.passed is not None:
            spans = [*spans, self.passed]
            if self.passed["name"] != f"door.pass.{read_door.NOT_A_READ}":
                facts = {**facts, "implementation": "fallback"}
        return dict(
            request_id=request_id, tool=_RECALL, rendering=self.rendering, transport="rest", outcome=outcome,
            duration_ms=duration_ms, error_code=self.error_code, arguments=self.arguments,
            principal_kind=self.principal_kind, client_name=query_log.declared_client(self.arguments.get("client")),
            spans=spans, hook_fetch=self.hook_fetch,
        ), facts


def _watched(tool: str, *, outcome: str, duration_ms: float | None, request_id: str | None) -> dict[str, Any]:
    """What the latency watch takes for one REST call."""
    return dict(
        tool=tool, client=None, deep=False, surface="rest", outcome=outcome, total_ms=duration_ms,
        correlated=bool(request_id and request_id != "unknown"), excluded=duration_ms is None)


def _unrecorded() -> bool:
    """Whether this process counts and logs nothing of the request.

    In the read door the worker does it: when it answers a request that the door passed, or once a served reply has left
    (``read_door_control``). And a read that the door asks for only to compare the two is no request of a caller's, who
    has a row for it already."""
    from . import read_door

    return read_door.ATTEMPT.get() is not None or read_door.asked_again()


def _log_rest_failure(
    *, tool: str, request_id: str, code: str, duration_ms: float, message: str, scope: str
) -> None:
    if _unrecorded():
        return
    try:
        from . import metrics
        from .log_events import log_event

        log_event(
            _log,
            logging.WARNING,
            "rest_failure",
            fields={
                "tool": tool,
                "request_id": request_id,
                "code": code,
                "duration_ms": duration_ms,
                "scope": scope,
            },
            content={"message": message[:300]},
        )
        metrics.inc_counter("evermatter_tool_calls_total", {"tool": tool, "outcome": "failure"})
        metrics.inc_counter("evermatter_tool_failures_total", {"tool": tool, "code": code})
        metrics.observe_duration_ms("evermatter_tool_duration_ms", duration_ms, {"tool": tool})
    except Exception:  # noqa: BLE001 - observability must never break a REST call
        pass


def _log_rest_success(*, tool: str, duration_ms: float) -> None:
    if _unrecorded():
        return
    try:
        from . import metrics

        metrics.inc_counter("evermatter_tool_calls_total", {"tool": tool, "outcome": "success"})
        metrics.observe_duration_ms("evermatter_tool_duration_ms", duration_ms, {"tool": tool})
    except Exception:  # noqa: BLE001 - observability must never break a REST call
        pass


def _commands() -> tuple[bool, list[commands_module.Command]]:
    """Whether Tier 2 is exposed, and the commands that the facade then serves."""
    expose_tier2 = not os.environ.get("EVERMATTER_DISABLE_TIER2")
    return expose_tier2, commands_module.product_commands_for("rest", expose_tier2=expose_tier2)


def surface() -> capabilities.ActiveSurfaceDescriptor:
    """The surface under which the facade runs a command. The read door rehearses a recall under it too."""
    expose_tier2, rest_commands = _commands()
    return capabilities.ActiveSurfaceDescriptor(
        surface="rest",
        profile="openapi",
        tier2_enabled=expose_tier2,
        product_commands=tuple(command.public_name for command in rest_commands if command.agent_listed),
        compatibility_commands=tuple(command.name for command in rest_commands if command.preferred_name),
    )


class RestJSONResponse(JSONResponse):
    """JSONResponse that renders frontmatter dates as ISO-like strings."""

    def render(self, content) -> bytes:  # noqa: ANN001
        return json.dumps(content, ensure_ascii=False, allow_nan=False, default=str).encode("utf-8")


class _SignedRestResponse(Response):
    """Hold the issuer reservation through final response selection."""

    def __init__(self, finalize: Callable[[], Awaitable[JSONResponse]]) -> None:
        super().__init__()
        self.finalize = finalize
        self.receipt_scope = ExitStack()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with self.receipt_scope:
            response = await self.finalize()
        await response(scope, receive, send)


_OPENAPI_TYPES = {
    "str": {"type": "string"},
    "int": {"type": "integer"},
    "bool": {"type": "boolean"},
    "list[str]": {"type": "array", "items": {"type": "string"}},
    "str_or_list": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
    "dict": {"type": "object"},
    "json": {},
    "client_artifact_files": {
        "type": "array",
        "minItems": 1,
        "maxItems": 8,
        "items": {
            "type": "object",
            "properties": {
                "download_url": {"type": "string"},
                "file_id": {"type": "string", "minLength": 1, "maxLength": 256},
                "mime_type": {"type": "string", "maxLength": 255},
                "file_name": {"type": "string"},
                "diarize": {"type": "boolean"},
                "tracks": {"type": "array", "maxItems": MAX_TRACKS, "items": {"type": "object"}},
            },
            "required": ["download_url", "file_id"],
        },
    },
}

_OPENAPI_OUTCOME_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string"},
        "committed": {"type": "boolean"},
        "incomplete": {"type": "boolean"},
        "affected_count": {"type": "integer", "minimum": 0},
        "targets": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 16,
        },
        "omitted_target_count": {"type": "integer", "minimum": 0},
    },
    "required": [
        "kind",
        "committed",
        "incomplete",
        "affected_count",
        "targets",
        "omitted_target_count",
    ],
    "additionalProperties": False,
}
_OPENAPI_MUTATION_HOLDER_SCHEMA = {
    "type": "object",
    "properties": {
        "state": {"const": "held"},
        "request_id": {"type": "string"},
        "operation": {"type": "string"},
        "holder_kind": {"type": "string"},
        "age_seconds": {"type": "number", "minimum": 0},
        "overdue": {"type": "boolean"},
    },
    "required": [
        "state",
        "request_id",
        "operation",
        "holder_kind",
        "age_seconds",
        "overdue",
    ],
    "additionalProperties": False,
}
def _retrieval_warming_sites() -> tuple[str, ...]:
    """The refusal-site vocabulary, read from its single source of truth.

    The `find` import is deferred out of the module's top-level import block,
    but the schema below calls this while the module loads, so `find` is
    still imported at process start — deliberately: the schema must be
    correct at import time, and any process serving recall pays for `find`
    on its first request anyway. Deriving the enum here rather than
    transcribing the list is the point — a hand-copied enum goes stale
    silently, which is the drift the vocabulary exists to prevent.
    """
    from .find import RETRIEVAL_WARMING_SITES

    return RETRIEVAL_WARMING_SITES


_OPENAPI_ERROR_SCHEMA = {
    "type": "object",
    "properties": {
        "code": {"type": "string"},
        "message": {"type": "string"},
        "remediation": {"type": ["string", "null"]},
        "compact_remediation": {"type": "string"},
        "rich_remediation": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "object"}},
        "outcome": _OPENAPI_OUTCOME_SCHEMA,
        "ok": {"type": "boolean"},
        "error_code": {"type": "string"},
        "status": {"type": "string"},
        "complete": {"type": "boolean"},
        "committed": {"type": ["boolean", "null"]},
        "retry_after_ms": {"type": "integer", "minimum": 0},
        # Which gate declined a RETRIEVAL_INDEX_WARMING, and how long it waited
        # before giving up, so a client can attribute a refusal from the
        # response alone rather than from the server's logs. The enum is
        # DERIVED from the single source of truth, never transcribed.
        "site": {"type": "string", "enum": list(_retrieval_warming_sites())},
        "waited_ms": {"type": "integer", "minimum": 0},
        # One lock acquire's wait, on a MUTATION_BUSY the server did not wait out.
        "wait_ms": {"type": "number", "minimum": 0},
        # Why a write's server-side wait on a busy mutation boundary ended in
        # MUTATION_BUSY, and how many busy attempts it absorbed before that.
        "cause": {"type": "string"},
        "absorbed_attempts": {"type": "integer", "minimum": 0},
        # The process-local contention counters a MUTATION_BUSY carries
        # (`mutation_lock._contention_view`).
        "acquire_attempts": {"type": ["integer", "null"], "minimum": 0},
        "busy_refusals": {"type": ["integer", "null"], "minimum": 0},
        "busy_refusals_recent": {"type": ["integer", "null"], "minimum": 0},
        "contention_scope": {"type": ["string", "null"]},
        "last_holder": {"type": ["object", "null"]},
        "unresolved_sources": {
            "type": "array",
            "items": {"type": "string", "maxLength": 256},
            "maxItems": 8,
        },
        "unresolved_source_count": {"type": "integer", "minimum": 0},
        "unresolved_sources_truncated": {"type": "boolean"},
        "holder": _OPENAPI_MUTATION_HOLDER_SCHEMA,
        "request_id": {"type": "string", "format": "uuid"},
        "receipt_id": {"type": ["string", "null"]},
        "idempotency_key": {"type": "string"},
        # A refusal's sentence for the person, which `message` cannot be when it carries rules for an agent.
        "user_summary": {"type": "string"},
        # The vault that takes writes instead of a read-only one (`serving_vault.primary`).
        "primary": {
            "type": "object",
            "properties": {"label": {"type": "string"}, "address": {"type": "string"}, "vault_id": {"type": "string"}},
            "required": ["label", "address", "vault_id"],
            "additionalProperties": False,
        },
        # What the server kept of a refused save (`cli_ops._with_kept`).
        "fate": {"type": "string"},
        # The kept input's reference, or one word when nothing was kept (`write_intake_kept.mark`).
        "kept": {"type": ["object", "string"]},
        "kept_diagnostics": {"type": "object"},
        "kept_lead": {"type": "string"},
    },
    "required": ["code", "message", "remediation"],
    # Open: a refusal adds its own details, such as the values that it accepts (`OpError.details`).
}
#: The owner's reporting choice that an outcome reply carries: how the agent tells the person about it.
_OPENAPI_REPORTING_DETAIL = {"type": "string"}
_OPENAPI_ERROR_ENVELOPE_SCHEMA = {
    "type": "object",
    "properties": {
        "success": {"const": False},
        "error": {"$ref": "#/components/schemas/Error"},
        "validation_state": {"const": "rejected"},
        "mutated": {"const": False},
        "reporting_detail": _OPENAPI_REPORTING_DETAIL,
    },
    "required": ["success", "error"],
    "additionalProperties": False,
}
_OPENAPI_ERROR_RESPONSE = {
    "description": (
        "{success: false, error: {code, message, remediation, terminal-state fields?}}"
    ),
    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
}


def _openapi_success_schema(
    command: commands_module.Command,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Derive a REST success envelope from the command's public return type."""
    try:
        annotation = typing.get_type_hints(command.leaf).get("return", Any)
        result_schema = TypeAdapter(annotation).json_schema(
            ref_template=(f"#/components/schemas/{command.name}_" + "{model}")
        )
    except Exception:  # noqa: BLE001 - undocumented legacy returns stay generic
        result_schema = {}
    definitions = result_schema.pop("$defs", {})
    components = {f"{command.name}_{name}": schema for name, schema in definitions.items()}
    return (
        {
            "type": "object",
            "properties": {
                "success": {"const": True},
                "data": result_schema,
                "reporting_detail": _OPENAPI_REPORTING_DETAIL,
            },
            "required": ["success", "data"],
            "additionalProperties": False,
        },
        components,
    )


def register_rest_facade(
    mcp_app: FastMCP,
    *,
    vault_root: Path,
    source_schema: Any,
    transfer_config: TransferConfig,
) -> bool:
    """Register /api routes and return whether Tier 2 is exposed."""
    rest_api_key = os.environ.get("EVERMATTER_REST_API_KEY", "").strip() or None
    rest_enabled = rest_api_key is not None
    if rest_enabled:
        authorization_transport.start_exact_observation_worker()
    expose_tier2, rest_commands = _commands()
    surface_descriptor = surface()

    async def _rest_principal(request: Request) -> tuple[bool, str | None]:
        if rest_api_key is not None:
            header = request.headers.get("authorization", "")
            if header.startswith("Bearer "):
                presented = header[len("Bearer ") :].strip()
                # Bytes: `compare_digest` raises on a non-ASCII str.
                if secrets.compare_digest(presented.encode(), rest_api_key.encode()):
                    local_ingress.note_owner_credential("rest_api_key", request.headers)
                    return True, None
                if upload_tokens.verify(presented, rest_api_key, scope="rest"):
                    return True, None
        assertion = request.headers.get(cf_access.ASSERTION_HEADER)
        if transfer_config.cf_jwks is not None and assertion and not cf_access.from_another_site(request.headers):
            claims = await cf_access.in_thread(
                request.headers,
                cf_access.verified_claims,
                assertion,
                jwks_client=transfer_config.cf_jwks,
                team_domain=transfer_config.cf_team,
                audience=transfer_config.cf_aud,
            )
            if claims is not None:
                subject = str(claims.get("sub") or claims.get("email") or "").strip()
                issuer = str(claims.get("iss") or "").strip()
                if subject and issuer:
                    digest = hashlib.sha256(f"{issuer}\0{subject}".encode()).hexdigest()
                    return True, f"cf-access:{digest}"
        return False, None

    def _rest_err(
        code: str, message: str, status: int, remediation: str | None = None
    ) -> JSONResponse:
        return RestJSONResponse(
            cli_ops.envelope(
                False, error={"code": code, "message": message, "remediation": remediation}
            ),
            status_code=status,
        )

    async def _rest_gate(request: Request) -> tuple[JSONResponse | None, str | None]:
        if not rest_enabled:
            return (
                _rest_err(
                    "REST_DISABLED",
                    "REST API is off: set EVERMATTER_REST_API_KEY to enable the /api/* facade",
                    503,
                ),
                None,
            )
        authorized, principal_scope = await _rest_principal(request)
        if not authorized:
            # The access log shows only a 401; this line says a credential, a bearer key or an Access assertion, was
            # presented and refused, never its text.
            presented = (request.headers.get("authorization", "").startswith("Bearer ")
                         or bool(request.headers.get("cf-access-jwt-assertion")))
            if not _unrecorded():  # the door passes such a request, and the worker logs it
                _log.info("event=rest_key_presented outcome=%s", "rejected" if presented else "missing")
            return (
                _rest_err("UNAUTHORIZED", "missing or invalid REST API key", 401),
                None,
            )
        return None, principal_scope

    async def _rest_body(request: Request) -> dict | None:
        try:
            raw = await request.body()
        except Exception:  # noqa: BLE001
            return {}
        if not raw or not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
        return data if isinstance(data, dict) else None

    def _observe_rest(tool: str, *, outcome: str, duration_ms: float | None = None,
                      request_id: str | None = None) -> None:
        if _unrecorded():
            return
        try:
            from . import latency_watch

            latency_watch.observe(**_watched(tool, outcome=outcome, duration_ms=duration_ms, request_id=request_id))
        except Exception:  # noqa: BLE001 - observation must not change a REST response
            from . import latency_watch

            latency_watch.current().record_failure()

    def stopped_response(command: commands_module.Command, stopped: request_budget.ReadBudgetExhausted) -> JSONResponse:
        from .writer_lease import stopped_answer

        error = cli_ops.error_dict(stopped_answer(stopped, write=not command.read_only))
        return JSONResponse(cli_ops.envelope(False, error=error), status_code=cli_ops.http_status_for(error["code"]))

    def _register_rest(cmd: commands_module.Command, exposed_name: str) -> None:
        @mcp_app.custom_route(f"/api/{exposed_name}", methods=["POST"])
        async def _served(request: Request, _cmd: commands_module.Command = cmd) -> Response:
            entered = time.monotonic()
            row = _RecallRow(request, exposed_name, (param.name for param in _cmd.params)) if _cmd.name == _RECALL else None
            # Everything the handler does with a restricted refusal happens inside its floor.
            with (ExitStack() as receipt_scope, row.collecting() if row else nullcontext(),
                  call_outcomes.watching(vault_root, _cmd.name)):
                async with projection_timing.surface_refusal_floor():
                    try:
                        response = await _handler(request, _cmd, entered, receipt_scope, row)
                    except request_budget.ReadBudgetExhausted as stopped:
                        # The dispatcher answers its own; this one came from a check around it.
                        response = stopped_response(_cmd, stopped)
                if isinstance(response, _SignedRestResponse):
                    response.receipt_scope = receipt_scope.pop_all()
                return response

        async def _handler(
            request: Request, _cmd: commands_module.Command, entered: float, receipt_scope: ExitStack,
            row: _RecallRow | None,
        ) -> Response:
            # On local ingress the gate in front of this route already verified
            # a local client token; nothing else is accepted there.
            local_grant = local_ingress.current_grant()
            if local_grant is None:
                gate, principal_scope = await _rest_gate(request)
                if gate is not None:
                    await run_in_threadpool(_observe_rest, _cmd.name, outcome="refused")
                    return gate
            else:
                principal_scope = None

            async def unavailable() -> Response:
                call_outcomes.add(vault_root, call_outcomes.labels(
                    call_outcomes.current(), client=call_outcomes.OTHER, refusal="AUTHORIZATION_SESSION_UNAVAILABLE"))
                await run_in_threadpool(_observe_rest, _cmd.name, outcome="refused")
                return _rest_err("AUTHORIZATION_SESSION_UNAVAILABLE", "authorization session is unavailable", 400)

            log_scope = (
                "local"
                if local_grant is not None
                else "cf_access"
                if principal_scope
                else "api_key"
            )
            if (
                "authorization_session_credential" in request.query_params
                or "principal" in request.query_params
                or "principal_scope" in request.query_params
                or "issuer" in request.query_params
                or "cell_id" in request.query_params
                or "authorization_session_id" in request.query_params
            ):
                return await unavailable()
            request_carrier = authorization_transport.current_request_authorization_carrier()
            if request_carrier is None or request_carrier.is_invalid:
                return await unavailable()
            # Accepted under the `x-evermatter-` spelling too; writers flip in a
            # later release.
            request_id = (
                canonical_request_id(
                    wire_headers.read(request.headers.get, "x-exomem-request-id")
                )
                or "unknown"
            )
            t0 = time.perf_counter()
            from . import read_door

            in_door, unrecorded = read_door.ATTEMPT.get() is not None, _unrecorded()
            outcome, refused_with = "error", None
            seen = call_outcomes.current()

            def count_call() -> None:
                # A REST call names itself in one field alone, which the person's own hook sends.
                sent = seen.sent or (row.arguments if row is not None else {})
                client = call_outcomes.client_of(query_log.declared_client(sent.get("client")))
                found = call_outcomes.labels(
                    seen, client=client, refusal=refused_with, replied=outcome in ("ok", "abstained"))
                if row is not None:
                    row.counted = found
                if not unrecorded:
                    call_outcomes.add(vault_root, found)

            observation_deferred = False
            exact_receipt = False
            signed = False
            protected_delivery = False
            send_receipt = False
            reporting_wording = None
            response_errors = (
                authorization_request.AuthorizationContextUnavailable,
                authorization_request.AuthorizationRouteUnclassified,
                ReceiptUnavailableError,
                cli_ops.OpError,
                ValueError,
                TypeError,
            )

            def observe_after_send(response: JSONResponse, log: Callable[[float], None]) -> JSONResponse:
                nonlocal observation_deferred
                duration_ms = (time.perf_counter() - t0) * 1000
                count_call()

                def record() -> None:
                    log(round(duration_ms, 2))
                    if row is not None:
                        row.write(outcome=outcome, duration_ms=duration_ms, request_id=request_id)
                    _observe_rest(_cmd.name, outcome=outcome, duration_ms=duration_ms, request_id=request_id)

                async def submit() -> None:
                    if unrecorded:
                        if row is not None:
                            row.submit(outcome=outcome, duration_ms=duration_ms, request_id=request_id)
                        return
                    if row is None:
                        authorization_transport.submit_exact_observation(record)
                        return
                    from . import call_ledger

                    call_ledger.write_later(record)

                # Send the authorized result or content-free refusal before telemetry can block.
                response.background = BackgroundTask(submit)
                observation_deferred = True
                return response

            async def refuse(exc: Exception, fallback_code: str) -> JSONResponse:
                nonlocal outcome, refused_with
                outcome = "refused"
                error = cli_ops.error_dict(exc)
                refused_with = str(error.get("code") or fallback_code)
                if row is not None:
                    row.error_code = str(error.get("code") or fallback_code)
                defer = exact_receipt or protected_delivery or signed and isinstance(
                    exc, (write_intake._ReceiptUnavailable, write_intake._ScopedRetryUnavailable),
                )

                def log_failure(duration_ms: float) -> None:
                    _log_rest_failure(
                        tool=_cmd.name,
                        request_id=request_id,
                        code=str(error.get("code") or fallback_code),
                        duration_ms=duration_ms,
                        message=str(error.get("message") or ""),
                        scope=log_scope,
                    )

                if not defer:
                    await run_in_threadpool(log_failure, round((time.perf_counter() - t0) * 1000, 2))
                from . import reporting_detail

                response = RestJSONResponse(
                    reporting_detail.with_guidance(cli_ops.envelope(False, error=error), reporting_wording),
                    status_code=cli_ops.http_status_for(error["code"]),
                )
                return observe_after_send(response, log_failure) if defer else response

            def success_reply(data: Any) -> dict:
                from . import reporting_detail

                return reporting_detail.with_guidance(cli_ops.envelope(True, data=data), reporting_wording)

            try:
                try:
                    from . import auth_sessions, write_intake, write_intake_access

                    invoke_command = read_door.command_dispatcher()

                    principal = (
                        principal_module.local_owner_principal(surface="rest")
                        if local_grant is not None
                        else principal_module.resolve_rest_principal(principal_scope)
                    )
                    if in_door:
                        from . import read_door_serve
                        from .governance.raw_protection import is_owner

                        if not is_owner(principal):
                            # Before anything is read for this caller: what a slow request of another's costs the door
                            # would be the hook's loss, which one read that ran out of time leaves to the worker.
                            read_door_serve.hand_back("not_owner")
                        if not request_carrier.is_absent:
                            # Only the worker resolves an authorization session, and says why it cannot.
                            read_door_serve.hand_back("authorization_session")
                    if row is not None:
                        row.called_by(principal)
                    forbidden_identity_fields = {
                        "authorization_session_credential",
                        "principal",
                        "principal_scope",
                        "issuer",
                        "cell_id",
                        "logical_vault_id",
                        "authorization_session_id",
                    }
                    check = None
                    retained_identity = None
                    injected = (vault_root, source_schema) if _cmd.needs_schema else (vault_root,)

                    def boundary_view(bound, require_details: bool = False) -> tuple[tuple, bool]:
                        with request_budget.checking(check) if check is not None else nullcontext():
                            return authorization_transport.connector_release_view(
                                vault_root, bound, require_details=require_details,
                            )

                    def invoke_bound(bound, arguments) -> Any:
                        nonlocal reporting_wording
                        # A caller can supply a request ID even when HTTP access logging is off.
                        access_id = request.scope.get(ACCESS_REQUEST_ID_SCOPE_KEY) if _cmd.name == "activate_context" else None
                        # Canonical audience at the REST boundary (design D5): a
                        # `None` scope is the vault's own shared key (owner); a
                        # CF-Access scope folds into the shared OAuth id space.
                        with (
                            capabilities.active_surface(capabilities.for_hook(surface_descriptor, _cmd.name, arguments)),
                            principal_module.request_scope(bound),
                            mcp_request_correlation(access_id) if access_id else nullcontext(),
                            # A header, not a body field: the hook's own session fetch names itself here, and only on
                            # this door, so an agent's `recall_context` is never owed the hook cadence block.
                            hook_cadence_carrier.session_fetch(
                                _cmd.name == "activate_context"
                                and request.headers.get(hook_cadence_carrier.HEADER) == "1",
                                cadence_only=request.headers.get(hook_cadence_carrier.ONLY_HEADER) == "1",
                            ),
                            request_budget.checking(check) if check is not None else nullcontext(),
                            retained_report_admission(retained_identity) if retained_identity is not None else nullcontext(),
                        ):
                            if check is not None:
                                check()
                            try:
                                result = call_outcomes.run(
                                    invoke_command,
                                    _cmd,
                                    *injected,
                                    idempotency_key=request.headers.get("idempotency-key"),
                                    idempotency_principal_scope=principal_scope,
                                    # Accepted under the `x-evermatter-` spelling too;
                                    # writers flip in a later release.
                                    mutation_request_id=canonical_request_id(
                                        wire_headers.read(
                                            request.headers.get, "x-exomem-request-id"
                                        )
                                    ),
                                    **arguments,
                                )
                            except Exception:
                                # A refusal is an outcome the agent reports too (choose-memory-reporting-detail).
                                if not exact_receipt and check is None and not in_door:
                                    from . import reporting_detail

                                    reporting_wording = reporting_detail.guidance(vault_root)
                                raise
                            if not exact_receipt and check is None:
                                from . import reporting_detail

                                if reporting_detail.is_outcome(result):
                                    reporting_wording = reporting_detail.guidance(vault_root)
                            return result

                    def verify_entry():
                        return authorization_request.verify_authorization_context(
                            vault_root, principal=principal, credential=request_carrier.consume(), now=int(time.time()),
                        )

                    def coerce(body):
                        if _cmd.name == "edit_memory":
                            body = edit_operations.normalize_edit_surface_arguments(body)
                        return cli_ops.coerce(_cmd.params, body, guarded_fields=_cmd.guarded_fields, tool=_cmd.name)

                    # Read the bounded body first only for an already authenticated signed receipt reader.
                    review_body = (_cmd.name == "review_memory" and principal.origin_session is not None
                                   and request_carrier.is_absent)
                    body = await _rest_body(request) if review_body else None
                    exact_receipt = (body is not None and not forbidden_identity_fields.intersection(body)
                                     and write_intake.authoritative_reference_request(_cmd.name, body, principal))
                    if exact_receipt:
                        recognized = time.monotonic()
                        from .command_surface import run_exact_receipt_work

                        # The carrier gives its credential up once, and every round of the lookup verifies it again.
                        credential = request_carrier.consume()

                        async def verify_reference():
                            admission = await run_exact_receipt_work(
                                authorization_request.verify_authorization_context, vault_root,
                                principal=principal, credential=credential, now=int(time.time()),
                            )
                            rule = authorization_request.credential_rule(_cmd.name, body)
                            return authorization_request.enforce_credential_rule(admission, rule), coerce(body)

                        async def render_reference(candidate):
                            return await run_exact_receipt_work(RestJSONResponse, cli_ops.envelope(True, data=candidate))

                        async def prepare_reference():
                            return await authorization_transport.prepare_exact_receipt(
                                _cmd.name, verify_reference, boundary_view,
                                partial(run_exact_receipt_work, invoke_bound), started=t0, render=render_reference,
                            )

                        try:
                            result = await write_intake_access.bounded_reference_response(
                                principal, prepare_reference, entered=recognized,
                            )
                        except write_intake_access.StatusUnavailable:
                            raise write_intake.status_unavailable() from None
                        if result is None:
                            raise write_intake._receipt_unavailable()
                        outcome = "ok"
                        return observe_after_send(
                            result, lambda duration_ms: _log_rest_success(tool=_cmd.name, duration_ms=duration_ms),
                        )

                    admission = await run_in_threadpool(verify_entry)
                    if not review_body:
                        body = await _rest_body(request)
                    if body is None:
                        raise cli_ops.OpError("INVALID_BODY", "request body must be a JSON object")
                    if row is not None:
                        row.sent(body)
                    if forbidden_identity_fields.intersection(body):
                        raise authorization_request.AuthorizationContextUnavailable
                    rule = authorization_request.credential_rule(_cmd.name, body)
                    bound_principal = authorization_request.enforce_credential_rule(admission, rule)
                    signed = write_intake_access.needs_authoritative_release(bound_principal)
                    kwargs = coerce(body)
                    if not await auth_sessions.origin_session_active(bound_principal):
                        raise authorization_request.AuthorizationContextUnavailable
                    try:
                        if _cmd.name == "manage_memory_file":
                            from .reclassify_source import is_preview_call, managed_preview_stop

                            if is_preview_call(_cmd.name, kwargs):
                                check = request_budget.ReadCheckpoint(request_budget.RequestBudget(
                                    seconds=request_budget.budget_seconds(), entry=entered,
                                ), bound_disclosure=True)
                                with request_budget.checking(check):
                                    stop = await run_in_threadpool(
                                        managed_preview_stop, vault_root, bound_principal,
                                    )
                                if stop is None:
                                    check = None
                                elif kwargs.get("preview_run_id") is not None:
                                    from .reclassification_preview import (
                                        retained_report_admission,
                                        retained_report_identity,
                                        retained_report_still_current,
                                    )

                                    with request_budget.checking(check):
                                        retained_identity = await run_in_threadpool(
                                            retained_report_identity, vault_root, bound_principal,
                                        )
                                    if retained_identity is None:
                                        raise authorization_request.AuthorizationContextUnavailable
                        boundary_before = await run_in_threadpool(boundary_view, bound_principal)
                        boundary_revision, unrestricted = boundary_before
                        delivery = receipt_scope.enter_context(write_intake.receipt_delivery())
                        records_release = None
                        if _cmd.name == "record_memory" and kwargs.get("action") == "query":
                            records_release = authorization_request.RecordsRelease(
                                lambda: boundary_view(bound_principal), boundary_before,
                            )
                        origin = authorization_request.WireOrigin(
                            asyncio.get_running_loop(), lambda: auth_sessions.origin_session_active(bound_principal),
                        )
                        receipt_refusal = None
                        with (authorization_request.wire_origin_scope(origin),
                              authorization_request.records_release_scope(records_release)
                              if records_release else nullcontext()):
                            try:
                                result = await run_in_threadpool(invoke_bound, bound_principal, kwargs)
                            except cli_ops.OpError as exc:
                                if not signed or not delivery.receipt:
                                    raise
                                # A stored receipt's refusal needs the same wire checks as its successful reply.
                                receipt_refusal, result = exc, None
                        # The hook consumes only the preference. Save notices belong on replies the agent sees.
                        cadence_only = (
                            _cmd.name == "activate_context" and isinstance(result, dict)
                            and result.get(hook_cadence_carrier.ONLY_KEY) is True
                        )
                        if receipt_refusal is None and not cadence_only and write_intake.drainer_for(vault_root) is not None:
                            from . import write_intake_notice

                            notice = await run_in_threadpool(
                                write_intake_notice.save_notice, vault_root, bound_principal,
                                lambda: write_intake_notice.with_save_notice(result, "") is not result,
                            )
                            result = write_intake_notice.with_save_notice(result, notice)
                        if receipt_refusal is None and not cadence_only:
                            result = await run_in_threadpool(
                                with_access_warning, result, bound_principal, vault_root)
                        protected_delivery = signed and delivery.needs_release

                        def check_boundary() -> None:
                            final_revision, final_unrestricted = boundary_view(bound_principal, delivery.stored_details)
                            if final_revision != boundary_revision and (
                                delivery.needs_release or not unrestricted or not final_unrestricted
                            ):
                                raise authorization_request.AuthorizationContextUnavailable

                        async def check_origin() -> None:
                            if not delivery.uses_bounded_issuer and not await auth_sessions.origin_session_active(bound_principal):
                                raise authorization_request.AuthorizationContextUnavailable

                        # A committed Records release proved origin and boundary at its disclosure;
                        # every other result, receipt delivery included, is checked here.
                        records_committed = records_release is not None and records_release.committed
                        if not protected_delivery and (not records_committed or delivery.needs_release):
                            await check_origin()
                            if delivery.needs_release:
                                def finish_receipt():
                                    with (capabilities.active_surface(surface_descriptor),
                                          principal_module.request_scope(bound_principal)):
                                        return authorization_transport.release_receipt(
                                            delivery, bound_principal, result, check_boundary=check_boundary,
                                            rewrite=lambda change: change(result),
                                        )

                                result = await run_in_threadpool(finish_receipt)
                            else:
                                await run_in_threadpool(check_boundary)
                        preview_response = None
                        if check is not None and receipt_refusal is None:
                            with request_budget.checking(check):
                                if await run_in_threadpool(managed_preview_stop, vault_root, bound_principal) is None:
                                    raise authorization_request.AuthorizationContextUnavailable
                                if retained_identity is not None and not await run_in_threadpool(
                                    retained_report_still_current, vault_root, bound_principal, retained_identity,
                                ):
                                    raise authorization_request.AuthorizationContextUnavailable
                            check()
                            preview_response = RestJSONResponse(success_reply(result))
                            check()
                    except write_intake._ReceiptCountsUnavailable:
                        result = write_intake.withhold_receipt_counts(result, delivery)
                        preview_response = None
                        status_unavailable = True
                    except request_budget.ReadBudgetExhausted:
                        if check is None:
                            raise
                        from .reclassify_source import preview_warming

                        raise preview_warming() from None
                    else:
                        status_unavailable = False
                except runtime_resources.ModelBusyError as exc:
                    return await refuse(exc, "MODEL_BUSY")
                except response_errors as exc:
                    return await refuse(exc, "OP_ERROR")
                if protected_delivery or status_unavailable:
                    def log_success(duration_ms: float) -> None:
                        _log_rest_success(tool=_cmd.name, duration_ms=duration_ms)

                    outcome = "abstained" if isinstance(result, dict) and result.get("abstained") else "ok"
                    if status_unavailable:
                        return observe_after_send(RestJSONResponse(success_reply(result)), log_success)

                    async def finalize():
                        def release(response):
                            def rewrite(change):
                                if receipt_refusal is not None:
                                    return response
                                named = change(result)
                                return response if named is result else RestJSONResponse(
                                    success_reply(named),
                                )

                            with (capabilities.active_surface(surface_descriptor),
                                  principal_module.request_scope(bound_principal)):
                                return authorization_transport.release_receipt(
                                    delivery, bound_principal, response, check_boundary=check_boundary,
                                    rewrite=rewrite, check=check,
                                )

                        try:
                            response = preview_response
                            if response is None and receipt_refusal is None:
                                response = await run_in_threadpool(RestJSONResponse, success_reply(result))
                            await check_origin()
                            response = await run_in_threadpool(release, response)
                        except write_intake._ReceiptCountsUnavailable:
                            if receipt_refusal is not None:
                                return await refuse(authorization_request.AuthorizationContextUnavailable(), "OP_ERROR")
                            response = RestJSONResponse(success_reply(write_intake.withhold_receipt_counts(result, delivery)))
                            return observe_after_send(response, log_success)
                        except request_budget.ReadBudgetExhausted as stopped:
                            if check is None:
                                count_call()
                                return stopped_response(_cmd, stopped)
                            from .reclassify_source import preview_warming

                            return await refuse(preview_warming(), "OP_ERROR")
                        except response_errors as exc:
                            return await refuse(exc, "OP_ERROR")

                        if receipt_refusal is not None:
                            return await refuse(receipt_refusal, "OP_ERROR")
                        return observe_after_send(response, log_success)

                    send_receipt = observation_deferred = True
                    return _SignedRestResponse(finalize)
                await run_in_threadpool(
                    _log_rest_success, tool=_cmd.name, duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
                response = preview_response if preview_response is not None else RestJSONResponse(success_reply(result))
                outcome = "abstained" if isinstance(result, dict) and result.get("abstained") else "ok"
                return response

            finally:
                if not send_receipt:
                    receipt_scope.close()
                if not observation_deferred:
                    count_call()
                    ended = {
                        "outcome": outcome, "duration_ms": (time.perf_counter() - t0) * 1000, "request_id": request_id,
                    }
                    if row is not None:
                        # Before the wait below, which a caller who left can end: that call needs its row the most.
                        row.submit(**ended)
                    await run_in_threadpool(_observe_rest, _cmd.name, **ended)

        _served.__name__ = f"_api_{exposed_name}"

    for cmd in rest_commands:
        for exposed_name in cmd.callable_names:
            _register_rest(cmd, exposed_name)

    @mcp_app.custom_route("/api/openapi.json", methods=["GET"])
    async def _api_openapi(request: Request) -> JSONResponse:  # noqa: ARG001
        if not rest_enabled:
            return _rest_err("REST_DISABLED", "set EVERMATTER_REST_API_KEY to enable", 503)
        paths: dict = {}
        response_schemas: dict[str, Any] = {}
        for cmd in rest_commands:
            properties: dict = {}
            required: list[str] = []
            for prm in cmd.params:
                schema_obj = dict(prm.schema or _OPENAPI_TYPES.get(prm.type, {}))
                if prm.schema_description:
                    schema_obj["description"] = prm.schema_description
                elif prm.help:
                    schema_obj["description"] = prm.help
                if prm.schema_default is not inspect.Parameter.empty:
                    schema_obj["default"] = prm.schema_default
                if prm.choices:
                    schema_obj["enum"] = list(prm.choices)
                properties[prm.name] = schema_obj
                if prm.required:
                    required.append(prm.name)
            if cmd.name == "edit_memory":
                operation_schema = edit_operations.public_edit_operation_schema()
                operation_help = next(
                    (parameter.help for parameter in cmd.params if parameter.name == "operation"),
                    "",
                )
                if operation_help:
                    operation_schema = {
                        **operation_schema,
                        "description": operation_help,
                    }
                properties["operation"] = operation_schema
            request_schema: dict = {"type": "object", "properties": properties}
            if cmd.name == "edit_memory":
                request_schema["additionalProperties"] = False
            if required:
                request_schema["required"] = required
            # Same published shape as the MCP tool: no advertised optional null.
            request_schema = compact_input_schema(request_schema)
            summary = (cmd.description or cmd.name).strip().splitlines()[0]
            success_schema, command_schemas = _openapi_success_schema(cmd)
            response_schemas.update(command_schemas)
            paths[f"/api/{cmd.public_name}"] = {
                "post": {
                    "operationId": cmd.public_name,
                    "summary": summary,
                    **(
                        {"description": semantic_authoring.CLI_REST_POINTER}
                        if cmd.name in semantic_authoring.AUTHORING_TOOLS
                        else {}
                    ),
                    "security": [{"bearerAuth": []}],
                    "parameters": [
                        {
                            "name": (authorization_transport.AUTHORIZATION_SESSION_HEADER_NAME),
                            "in": "header",
                            "required": False,
                            "description": (
                                "Optional opaque authorization-session capability; "
                                "distinct from service Authorization."
                            ),
                            "schema": {
                                "type": "string",
                                "minLength": 70,
                                "maxLength": 70,
                            },
                        }
                    ],
                    "requestBody": {"content": {"application/json": {"schema": request_schema}}},
                    "responses": {
                        "200": {
                            "description": "{success: true, data: ...}",
                            "content": {"application/json": {"schema": success_schema}},
                        },
                        "400": _OPENAPI_ERROR_RESPONSE,
                        "404": _OPENAPI_ERROR_RESPONSE,
                        "409": _OPENAPI_ERROR_RESPONSE,
                        "401": {"description": "missing/invalid API key"},
                        "503": {
                            **_OPENAPI_ERROR_RESPONSE,
                            "description": (
                                "REST API disabled, or a retryable RETRIEVAL_INDEX_WARMING or "
                                "SEARCH_DEADLINE_REACHED outcome (see retry_after_ms)"
                            ),
                        },
                    },
                }
            }
        return JSONResponse(
            {
                "openapi": "3.1.0",
                "info": {"title": "Evermatter personal REST facade", "version": "1.0.0"},
                "components": {
                    "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
                    "schemas": {
                        "Error": _OPENAPI_ERROR_SCHEMA,
                        "ErrorEnvelope": _OPENAPI_ERROR_ENVELOPE_SCHEMA,
                        **response_schemas,
                    },
                },
                "paths": paths,
            }
        )

    return expose_tier2
